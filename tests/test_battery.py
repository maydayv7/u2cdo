import ctypes
import io
import json
import sys
import unittest
from concurrent.futures import Future
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import Mock, patch

from u2cdo import linux, windows
from u2cdo.battery import BatterySampler, BatteryWatch, Reading
from u2cdo.cli import main
from u2cdo.devices import Device


def bluez_device(
    percent: object, *, connected: bool = True, name: str = "Ultimate 2C"
) -> dict[str, linux.BluezProperties]:
    row: dict[str, linux.BluezProperties] = {
        "org.bluez.Device1": {
            "Name": {"data": name},
            "Address": {"data": "AA:BB:CC:DD:EE:FF"},
            "Connected": {"data": connected},
        }
    }
    if percent is not None:
        row["org.bluez.Battery1"] = {"Percentage": {"data": percent}}
    return row


class LinuxBatteryTests(unittest.TestCase):
    def test_use_only_the_connected_controller(self):
        with TemporaryDirectory() as tmp:
            objects = {
                "other": bluez_device(90, name="headphones"),
                "old": bluez_device(11, connected=False),
                "private": bluez_device(0),
            }
            sample = linux.battery_reading(objects, Path(tmp))
            self.assertEqual(sample.percent, 0)
            self.assertEqual(sample.status, "available")
            self.assertNotIn("private", repr(sample))
            objects["second"] = bluez_device(62)
            self.assertEqual(linux.battery_reading(objects, Path(tmp)).status, "ambiguous")
            del objects["second"], objects["private"]
            self.assertEqual(linux.battery_reading(objects, Path(tmp)).status, "disconnected")

    def test_pending_and_invalid_values(self):
        with TemporaryDirectory() as tmp:
            for value in (None, -1, 101, True, 1.5, "30", 255):
                sample = linux.battery_reading({"pad": bluez_device(value)}, Path(tmp))
                self.assertIsNone(sample.percent)
                self.assertEqual(sample.status, "pending" if value is None else "unavailable")
        for result in (b"broken", b'{"data":[null]}', b'{"data":[[42]]}'):
            with patch("u2cdo.linux.subprocess.run", return_value=Mock(stdout=result)):
                self.assertEqual(linux.read_battery().status, "unavailable")
        with patch("u2cdo.linux.subprocess.run", side_effect=OSError):
            self.assertEqual(linux.read_battery().status, "unavailable")

    def test_power_supply_must_match_the_bluetooth_address(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pad = root / "supply"
            (pad / "device").mkdir(parents=True)
            props = pad / "device/uevent"
            _ = (pad / "status").write_text("Charging\n")
            _ = (pad / "capacity").write_text("38\n")
            devices = {"pad": bluez_device(None)}
            for header in ("0005:1234", "0003:1234"):
                address = "other" if header.startswith("0005") else "aa:bb:cc:dd:ee:ff"
                _ = props.write_text(f"HID_ID={header}\nHID_UNIQ={address}\n")
                self.assertEqual(linux.battery_reading(devices, root).status, "pending")
            _ = props.write_text("HID_ID=0005:1234\nHID_UNIQ=aa:bb:cc:dd:ee:ff\n")
            sample = linux.battery_reading(devices, root)
            self.assertEqual(sample.source, "linux-power-supply")
            self.assertEqual(sample.percent, 38)
            self.assertTrue(sample.charging)
            _ = (pad / "capacity_level").write_text("Low")
            coarse = linux.battery_reading(devices, root)
            self.assertEqual(coarse.level, "low")
            self.assertIsNone(coarse.percent)
            sample = linux.battery_reading({"pad": bluez_device(40)}, root)
            self.assertEqual(sample.percent, 40)
            self.assertTrue(sample.charging)
            _ = (pad / "present").write_text("0")
            self.assertEqual(linux.battery_reading(devices, root).status, "pending")


def endpoint(
    percent: object = None, charge: object = None, name: str = "8BitDo Ultimate 2C"
) -> Mock:
    device = Mock()
    device.name = name
    device.id = "private-windows-id"
    device.properties = {
        "System.Devices.BatteryLife": percent,
        "System.Devices.ChargingState": charge,
    }
    return device


def windows_read(devices: list[Mock]) -> Reading:
    async def find_all(selector: str, props: list[str], _kind: object) -> list[Mock]:
        if selector != "connected" or "System.Devices.BatteryLife" not in props:
            raise AssertionError("Unexpected query")
        return devices

    enumeration = Mock(DeviceInformation=Mock(find_all_async=find_all))
    with (
        patch.dict(sys.modules, {"winrt.windows.devices.enumeration": enumeration}),
        patch("u2cdo.windows._connected_selector", return_value="connected"),
    ):
        return windows.read_battery()


class WindowsBatteryTests(unittest.TestCase):
    def test_windows_prefers_bluetooth_percentage_and_requires_unique_device(self):
        with patch("u2cdo.windows.hid_module") as hid:
            sample = windows_read([endpoint(98, 1), endpoint(16, name="other")])
            self.assertEqual(sample.percent, 98)
            self.assertTrue(sample.charging)
            self.assertEqual(sample.source, "windows-bluetooth")
            self.assertFalse(windows_read([endpoint(0, 0)]).charging)
            self.assertIsNone(windows_read([endpoint(100, 2)]).charging)
            self.assertEqual(windows_read([]).status, "disconnected")
            self.assertEqual(windows_read([endpoint(), endpoint()]).status, "ambiguous")
            hid.assert_not_called()

    def test_windows_unboxes_properties_and_handles_enumeration_failure(self):
        with patch.dict(sys.modules, {"winrt.system": Mock(unbox_uint8=Mock(return_value=52))}):
            self.assertEqual(windows_read([endpoint(object())]).percent, 52)
        with patch("u2cdo.windows._battery", side_effect=OSError):
            self.assertEqual(windows.read_battery().status, "unavailable")

    def test_fallback_requires_one_candidate_and_one_slot(self):
        candidate = Device("bluetooth-xbox-candidate", b"controller", gamepad=True)
        for found, slots, expected in (
            ([], [], "pending"),
            ([candidate, candidate], [], "ambiguous"),
            ([candidate, Device("usb-vendor", b"usb")], [], "ambiguous"),
            ([candidate], [1167] * 4, "pending"),
            ([candidate], [0, 1167, 0, 1167], "ambiguous"),
            ([candidate], [0, 1], "unavailable"),
        ):
            with (
                patch("u2cdo.windows.hid_module"),
                patch("u2cdo.windows.windows_devices", return_value=found),
                patch("u2cdo.windows._state_reader", return_value=Mock(side_effect=slots)),
                patch("ctypes.WinDLL", create=True) as dll,
            ):
                self.assertEqual(windows_read([endpoint(255)]).status, expected)
                dll.assert_not_called()

    def test_xinput_levels_are_never_percentages(self):
        for kind in (2, 3):
            for index, level in enumerate(("empty", "low", "medium", "full")):
                self.assertEqual(windows.xinput_level(kind, index), level)
        for kind, index in ((0, 0), (1, 0), (255, 1), (2, 4), (2, -1)):
            self.assertIsNone(windows.xinput_level(kind, index))

        def respond(slot: int, device: int, info: ctypes.Array[ctypes.c_ubyte]) -> int:
            self.assertEqual((slot, device), (2, 0))
            info[0], info[1] = 3, 1
            return 0

        candidate = Device("bluetooth-xbox-candidate", b"controller", gamepad=True)
        api = Mock(XInputGetBatteryInformation=Mock(side_effect=respond))
        with (
            patch("u2cdo.windows.hid_module"),
            patch("u2cdo.windows.windows_devices", return_value=[candidate]),
            patch(
                "u2cdo.windows._state_reader", return_value=Mock(side_effect=[1167, 1167, 0, 1167])
            ),
            patch("ctypes.WinDLL", return_value=api, create=True),
        ):
            sample = windows_read([endpoint()])
        self.assertEqual((sample.source, sample.level), ("xinput", "low"))
        self.assertIsNone(sample.percent)


class AlertTests(unittest.TestCase):
    def test_background_samples_never_wait_or_accumulate(self):
        first = Future[Reading]()
        second = Future[Reading]()
        submit = Mock(side_effect=[first, second])
        sampler = BatterySampler(Mock(submit=submit), Mock())
        self.assertIsNone(sampler.poll(1))
        self.assertIsNone(sampler.poll(2))
        self.assertEqual(submit.call_count, 1)
        first.set_result(Reading("available", "xinput", "private", level="low"))
        sample = sampler.poll(3)
        if sample is None:
            self.fail("Missing battery sample")
        self.assertEqual(sample["alerts"], ["low-battery"])
        self.assertNotIn("private", json.dumps(sample))
        self.assertIsNone(sampler.poll(30))
        self.assertEqual(submit.call_count, 1)
        self.assertIsNone(sampler.poll(31))
        self.assertIsNone(sampler.poll(65))
        self.assertEqual(submit.call_count, 2)
        second.set_exception(OSError("private"))
        missing = sampler.poll(66)
        if missing is None:
            self.fail("Missing status after query failure")
        self.assertEqual(missing["status"], "stale")
        self.assertIsNone(missing["level"])

    def test_disconnect_discards_in_flight_read(self):
        old = Future[Reading]()
        self.assertTrue(old.set_running_or_notify_cancel())
        fresh = Future[Reading]()
        sampler = BatterySampler(Mock(submit=Mock(side_effect=[old, fresh])), Mock())
        self.assertIsNone(sampler.poll(1))
        sampler.reset()
        old.set_result(Reading("available", "bluez", "old", percent=2))
        self.assertIsNone(sampler.poll(2))
        fresh.set_result(Reading("available", "bluez", "new", percent=80))
        sample = sampler.poll(3)
        if sample is None:
            self.fail("Missing fresh sample")
        self.assertEqual(sample["percent"], 80)
        self.assertEqual(sample["alerts"], [])

    def test_monitor_battery_is_opt_in_and_only_for_bluetooth(self):
        for platform in ("linux", "win32"):
            with (
                patch("sys.platform", platform),
                patch("u2cdo.cli.monitor", return_value=None) as monitor,
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(main(["monitor"]), 0)
                monitor.assert_called_once_with(None, "baseline", None)
                self.assertEqual(main(["monitor", "--battery"]), 0)
                read = linux.read_battery if platform == "linux" else windows.read_battery
                monitor.assert_called_with(None, "baseline", read)
                self.assertEqual(main(["monitor", "--scenario", "usb", "--battery"]), 1)
                self.assertEqual(monitor.call_count, 2)

    def test_exact_threshold_rebound_and_rearm(self):
        tracker = BatteryWatch(20)
        values = [21, 20, 19, 23, 20, 25, 18, 0]
        alerts = [
            tracker.update(Reading("available", "bluez", "pad", percent=value), i)["alerts"]
            for i, value in enumerate(values)
        ]
        self.assertEqual(alerts, [[], ["low-battery"], [], [], [], [], ["low-battery"], []])

    def test_charging_transitions_suppress_repeated_warnings(self):
        tracker = BatteryWatch(15)
        samples = [
            Reading("available", "bluez", "pad", percent=10, charging=charging)
            for charging in (False, True, True, False)
        ]
        alerts = [tracker.update(sample, i)["alerts"] for i, sample in enumerate(samples)]
        self.assertEqual(
            alerts, [["low-battery"], ["charging-started"], [], ["charging-stopped", "low-battery"]]
        )

    def test_no_cached_values_or_identifiers_after_loss(self):
        tracker = BatteryWatch(10)
        low = Reading("available", "xinput", "private", level="low")
        self.assertEqual(tracker.update(low, 0)["alerts"], ["low-battery"])
        stale = tracker.update(Reading("pending", "windows-bluetooth", "private"), 35)
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["last_seen_s"], 35)
        self.assertIsNone(stale["level"])
        self.assertIsNone(stale["percent"])
        self.assertFalse(stale["alerts"])
        self.assertNotIn("private", json.dumps(stale))
        self.assertFalse(tracker.update(low, 36)["alerts"])
        different = tracker.update(Reading("available", "xinput", "other", level="low"), 50)
        self.assertEqual(different["alerts"], ["low-battery"])
        gone = tracker.update(Reading("disconnected", "windows-bluetooth"), 70)
        self.assertIsNone(gone["last_seen_s"])
        self.assertEqual(gone["status"], "disconnected")
        self.assertEqual(tracker.update(low, 80)["alerts"], ["low-battery"])

    def test_cli_one_shot_never_opens_usb_or_starts_monitor(self):
        for platform, backend in (("linux", "linux"), ("win32", "windows")):
            output = io.StringIO()
            with (
                patch("sys.platform", platform),
                patch(
                    f"u2cdo.{backend}.read_battery",
                    return_value=Reading("available", "test", "private", percent=22),
                ) as read,
                patch("u2cdo.usb.interface") as usb,
                patch("u2cdo.monitor.backend") as monitor,
                redirect_stdout(output),
            ):
                self.assertEqual(main(["battery", "--low", "25"]), 0)
                read.assert_called_once()
                monitor.assert_not_called()
                usb.assert_not_called()
            result = cast(dict[str, object], json.loads(output.getvalue()))
            self.assertEqual(result["alerts"], ["low-battery"])
            self.assertNotIn("private", output.getvalue())

    def test_watch_alerts_go_to_stderr_and_ctrl_c_stops_cleanly(self):
        low = Reading("available", "bluez", "private", percent=20)
        output = io.StringIO()
        errors = io.StringIO()
        with (
            patch("sys.platform", "linux"),
            patch("u2cdo.linux.read_battery", return_value=low),
            patch("u2cdo.battery.time.sleep", side_effect=[None, KeyboardInterrupt]) as sleep,
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            self.assertEqual(main(["battery", "--watch", "--interval", "10"]), 0)
            self.assertEqual(sleep.call_count, 2)
            sleep.assert_called_with(10)
        rows = [
            cast(dict[str, object], json.loads(line)) for line in output.getvalue().splitlines()
        ]
        self.assertEqual([row["alerts"] for row in rows], [["low-battery"], []])
        self.assertEqual(errors.getvalue().count("low battery"), 1)
        self.assertNotIn("private", errors.getvalue())

    def test_invalid_controls_fail_before_reading(self):
        with (
            patch("sys.platform", "linux"),
            patch("u2cdo.linux.read_battery") as read,
            redirect_stderr(io.StringIO()),
        ):
            for option in (["--interval", "0"], ["--low", "0"], ["--low", "101"]):
                self.assertEqual(main(["battery", *option]), 1)
            read.assert_not_called()
