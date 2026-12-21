import ctypes
import io
import json
import queue
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import cast
from unittest.mock import Mock, patch

from u2cdo import linux, windows
from u2cdo.cli import main
from u2cdo.devices import Device
from u2cdo.monitor import Timeline, diagnosis, doctor


class LinuxTests(unittest.TestCase):
    def test_bluez_matches_only_the_controller(self):
        def row(name: str, connected: bool) -> dict[str, linux.BluezProperties]:
            return {"org.bluez.Device1": {"Name": {"data": name}, "Connected": {"data": connected}}}

        objects = {"unrelated": row("Headphones", True)}
        self.assertEqual(linux.link_status(objects), "unobserved")
        objects["controller"] = row("8BitDo Ultimate 2C (X/S)", False)
        self.assertEqual(linux.link_status(objects), "disconnected")
        objects["controller"] = row("8BitDo Ultimate 2C (X/S)", True)
        self.assertEqual(linux.link_status(objects), "connected")
        objects["another"] = objects["controller"]
        self.assertEqual(linux.link_status(objects), "ambiguous")

    def test_missing_busctl(self):
        with patch("u2cdo.linux.subprocess.run", side_effect=OSError):
            self.assertEqual(linux.bluez(), "unavailable")

    def test_event_counts_without_values(self):
        source = linux.LinuxMonitor()
        source.fd = 123
        packet = linux.EVENT.pack(0, 0, 3, 0, -32000) + linux.EVENT.pack(0, 0, 0, 0, 0)
        with patch("u2cdo.linux.os.read", side_effect=[packet, BlockingIOError]):
            self.assertEqual(source.sample(), ({}, {"evdev": 1}))
        with patch("u2cdo.linux.os.read", side_effect=OSError), patch("u2cdo.linux.os.close"):
            self.assertEqual(source.sample(), ({"input": "lost"}, {}))
            self.assertIsNone(source.fd)

    def test_permission_denied_is_not_disconnect(self):
        with (
            patch("u2cdo.linux.bluez", return_value="connected"),
            patch(
                "u2cdo.linux.gamepads", return_value=[("event1", "fake", "bluetooth", "xpadneo")]
            ),
            patch("u2cdo.linux.os.open", side_effect=PermissionError),
        ):
            source = linux.LinuxMonitor()
            self.assertEqual(source.refresh()["input"], "permission-denied")
            self.assertEqual(source.link, "connected")


class WindowsTests(unittest.TestCase):
    def test_hid_monitor_never_polls_a_blocking_handle(self):
        close, read = Mock(), Mock()
        device = Mock(set_nonblocking=Mock(side_effect=[-1, 0]), close=close, read=read)
        with (
            patch("u2cdo.windows.hid_module", return_value=Mock(device=Mock(return_value=device))),
            patch("u2cdo.windows.LinkWatcher", side_effect=ImportError),
            patch("ctypes.WinDLL", create=True),
            patch(
                "u2cdo.windows.windows_devices",
                return_value=[Device("bluetooth", b"gamepad", gamepad=True)],
            ),
        ):
            source = windows.WindowsMonitor()
            source.get_state = Mock(return_value=1167)
            self.assertEqual(source.refresh()["generic"], "unavailable")
            close.assert_called_once()
            self.assertIsNone(source.raw)
            _ = source.sample()
            read.assert_not_called()
            self.assertEqual(source.refresh()["generic"], "present")
            source.close()
            self.assertEqual(close.call_count, 2)

    def test_link_events_survive_between_samples(self):
        watcher = windows.LinkWatcher.__new__(windows.LinkWatcher)
        watcher.connected = set()
        watcher.events = queue.SimpleQueue()
        watcher.added(None, "unnamed")
        watcher.added("Other", "other")
        watcher.added("8BitDo Ultimate 2C (X/S)", "private-id")
        watcher.events.put(("removed", "other"))
        watcher.events.put(("removed", "private-id"))
        watcher.added("8BitDo Ultimate 2C (X/S)", "private-id")
        self.assertEqual(watcher.poll(), ["connected", "disconnected", "connected"])

    def test_xinput_no_change_slot_loss_and_reconnect(self):
        slots = {0: 10}

        def state(slot: int, pointer: ctypes.Array[ctypes.c_uint32]) -> int:
            if slot not in slots:
                return 1167
            pointer[0] = slots[slot]
            return 0

        with (
            patch("u2cdo.windows.hid_module"),
            patch("u2cdo.windows.LinkWatcher", side_effect=ImportError),
            patch("ctypes.WinDLL", create=True),
        ):
            monitor = windows.WindowsMonitor()
        monitor.get_state = state
        self.assertEqual(monitor.link, "unavailable")
        self.assertEqual(monitor.sample()[0]["xinput_slots"], [0])
        self.assertEqual(monitor.sample()[1], {})
        slots[0] += 1
        self.assertEqual(monitor.sample()[1], {"xinput": 1})
        slots.clear()
        self.assertEqual(monitor.sample()[0]["xinput_slots"], [])
        slots[1] = 5
        _ = monitor.refresh()
        self.assertEqual(monitor.sample()[0]["xinput_slots"], [1])
        slots[2] = 9
        _ = monitor.refresh()
        slots[1] += 1
        self.assertEqual(monitor.sample()[1], {})
        monitor.close()

    def test_hid_and_xinput_activity_do_not_hide_each_other(self):
        with (
            patch("u2cdo.windows.hid_module"),
            patch("u2cdo.windows.LinkWatcher", side_effect=ImportError),
            patch("ctypes.WinDLL", create=True),
        ):
            source = windows.WindowsMonitor()
        source.scan_slots = False
        source.packets = {0: 1}
        source.get_state = Mock(return_value=0)
        source.raw = Mock(read=Mock(side_effect=[[1], [2], []]))
        self.assertEqual(source.sample()[1], {"hid": 1, "xinput": 1})
        source.close()

    def test_marker_counts_only_once_until_release(self):
        monitor = windows.WindowsMonitor.__new__(windows.WindowsMonitor)
        monitor.marked = False
        monitor.key_state = Mock(side_effect=[-32768, -32768, 0, -32768])
        self.assertEqual([monitor.mark() for _ in range(4)], [True, False, False, True])


class DoctorTests(unittest.TestCase):
    def test_linux_check_samples_without_opening_a_log_or_usb(self):
        source = linux.LinuxMonitor()
        source.link = "connected"
        output = io.StringIO()
        with (
            patch.object(
                source, "refresh", return_value={"input": "present", "transport": "bluetooth"}
            ),
            patch.object(source, "sample", return_value=({}, {"evdev": 3})),
            patch.object(source, "close") as close,
            patch("u2cdo.monitor.backend", return_value=source),
            patch("u2cdo.monitor.time.monotonic", side_effect=[0, 0, 0.02, 1]),
            patch("u2cdo.monitor.time.sleep"),
            patch("u2cdo.monitor.data_dir") as directory,
            patch("u2cdo.usb.interface") as usb,
            redirect_stderr(io.StringIO()),
            redirect_stdout(output),
        ):
            self.assertEqual(main(["doctor", "--duration", "1"]), 0)
            close.assert_called_once()
            directory.assert_not_called()
            usb.assert_not_called()
        result = cast(dict[str, object], json.loads(output.getvalue()))
        self.assertTrue(result["ready"])
        self.assertEqual(result["activity"], {"evdev": 3})

    def test_doctor_returns_nonzero_when_input_is_missing(self):
        with (
            patch("u2cdo.cli.doctor", return_value={"ready": False}),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["doctor"]), 1)

    def test_doctor_closes_on_error_and_rejects_bad_duration(self):
        source = linux.LinuxMonitor()
        with (
            patch.object(source, "refresh", side_effect=OSError),
            patch.object(source, "close") as close,
            patch("u2cdo.monitor.backend", return_value=source),
            redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(OSError):
                _ = doctor(1, "usb")
            close.assert_called_once()
            self.assertEqual(main(["doctor", "--duration", "0"]), 1)

    def test_readiness_requires_input_and_matching_transport(self):
        timeline = Timeline(None, 0)
        timeline.update(
            0, {"ble": "unobserved", "transport": "usb-or-receiver", "input": "present"}
        )
        self.assertFalse(diagnosis(timeline, "usb")["ready"])
        timeline.update(1, {}, {"evdev": 1})
        self.assertTrue(diagnosis(timeline, "usb")["ready"])
        self.assertFalse(diagnosis(timeline, "bluetooth")["ready"])
        timeline.update(2, {"input": "permission-denied"})
        self.assertIn("access", str(diagnosis(timeline, "usb")["issues"]))

    def test_windows_ambiguous_slot_or_link_loss_blocks_readiness(self):
        timeline = Timeline(None, 0)
        timeline.update(0, {"ble": "connected", "xinput_slots": [1]}, {"xinput": 3})
        self.assertTrue(diagnosis(timeline, "bluetooth")["ready"])
        timeline.update(1, {"xinput_slots": [0, 1]})
        self.assertFalse(diagnosis(timeline, "bluetooth")["ready"])
        timeline.update(2, {"xinput_slots": [1], "ble": "disconnected"})
        timeline.update(3, {"ble": "connected"})
        self.assertFalse(diagnosis(timeline, "bluetooth")["ready"])


class TimelineTests(unittest.TestCase):
    def test_input_silence_and_missing_telemetry_do_not_imply_radio_loss(self):
        stream = io.StringIO()
        with redirect_stdout(io.StringIO()):
            timeline = Timeline(stream, 100)
            timeline.update(100, {"ble": "connected", "input": "present"}, {"evdev": 1})
            timeline.update(120, {"input": "absent"})
            timeline.report(130, "marker")
            timeline.update(132, {"ble": "unavailable"})
            timeline.update(134, {"ble": "disconnected"})
            self.assertEqual(timeline.losses, 0)
            timeline.update(140, {"ble": "connected"})
            timeline.update(141, {"ble": "disconnected"})
            timeline.update(142, {"ble": "disconnected"})
            timeline.report(150, "stop")
        events = [
            cast(dict[str, object], json.loads(line)) for line in stream.getvalue().splitlines()
        ]
        self.assertEqual(events[-1]["observed_ble_losses"], 1)
        self.assertEqual(events[-1]["markers"], 1)
        self.assertEqual(events[-1]["last_change_s"], 0)
        self.assertEqual(events[-1]["seconds"], 50)
