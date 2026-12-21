import io
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from functools import cached_property
from typing import final, override
from unittest.mock import Mock, call, patch

from tests.test_plan import STOCK, PlanFixture, snapshot
from u2cdo import DeviceError, plan, settings
from u2cdo import firmware as fw
from u2cdo.cli import main


def record(**values: int) -> bytes:
    body = b"U2CS\x02" + bytes(values.get(k, d) for k, (_, _, d) in settings.FIELDS.items())
    return body + settings.checksum(body)


def packet(command: bytes) -> bytes:
    return (b"\x81\x05\x00" + command).ljust(64, b"\0")


@final
class SettingsTests(PlanFixture):
    @cached_property
    def image(self) -> bytearray:
        data = bytearray(snapshot("stock"))
        data[fw.BASE : fw.END] = plan.build(STOCK, "custom")
        data[settings.SECTOR : settings.SECTOR + 4096] = b"\xff" * 4096
        return data

    @cached_property
    def send(self) -> Mock:
        return Mock(return_value=64)

    @cached_property
    def controller(self) -> Mock:
        reader = Mock(
            inspect=Mock(side_effect=lambda: fw.snapshot_info(bytes(self.image))),
            read=Mock(side_effect=self.read),
            channel=Mock(write=self.send),
        )
        return Mock(return_value=nullcontext(reader))

    @override
    def setUp(self) -> None:
        super().setUp()
        _ = self.enterContext(patch("u2cdo.settings.usb.controller", new=self.controller))
        _ = self.enterContext(patch("u2cdo.settings.time.sleep"))

    def read(self, address: int, length: int) -> bytes:
        return bytes(self.image[address : address + length])

    def test_fields_and_duration_units(self):
        self.assertEqual(settings.checksum(b"123456789"), b"\x6f\x91")
        self.assertEqual(settings.command("ring", "0.1"), b"\x52\x04")
        self.assertEqual(settings.command("curve-left", "fast"), b"\x54\x04\x02")
        self.assertEqual(settings.command("remap-a", "none"), b"\x54\x1b\xff")
        self.assertEqual(settings.command("remap-menu", "r3"), b"\x54\x0e\x02")
        for ticks in range(1, 256):
            self.assertEqual(
                settings.command("rumble-ms", str(ticks * 10)), bytes((0x54, 28, ticks))
            )
            values = settings.decode(record(**{"rumble-ms": ticks}), bytes(26))["values"]
            self.assertEqual(values["rumble-ms"], ticks * 10)
        self.assertEqual(
            settings.decode(bytes(settings.SIZE), bytes(26))["values"]["rumble-ms"], 2550
        )
        for key, value in (
            ("idle-minutes", "0"),
            ("vibration", "101"),
            ("ring", "3"),
            ("l4", "a"),
            ("rumble-ms", "0"),
            ("rumble-ms", "2551"),
            ("rumble-ms", "25"),
            ("rumble-ms", "2560"),
            ("remap-lb", "rt"),
            ("curve-left", "3"),
            ("deadzone-off", "yes"),
            ("invert", "-1"),
            ("outer-left", "69"),
        ):
            with self.subTest(field=key), self.assertRaises(DeviceError):
                _ = settings.run("set", key, value, True, None)
        self.controller.assert_not_called()

    def test_corrupt_or_invalid_record_uses_defaults(self):
        for raw in (
            record(buzz=2),
            record()[:-1] + b"!",
            record(**{"remap-x": 14}),
            bytes(settings.SIZE),
        ):
            saved = settings.decode(raw, b"\xff" * 26)
            self.assertEqual(saved["record"], "defaults")
            self.assertEqual(saved["values"]["remap-x"], "x")
            self.assertEqual(saved["values"]["ring"], "normal")
        with self.assertRaises(DeviceError):
            _ = settings.decode(bytes(settings.SIZE - 1), bytes(26))

    def test_offline_show_checks_backup_and_preserves_distinct_maps(self):
        self.image[settings.SECTOR : settings.SECTOR + settings.SIZE] = record(
            **{"curve-right": 1, "remap-b": 255}
        )
        stock = settings.STOCK_SETTINGS
        self.image[stock + 9 : stock + 13] = (1 << 13).to_bytes(4, "little")
        self.image[stock + 17 : stock + 21] = (1 << 14).to_bytes(4, "little")
        self.image[stock + 25] = 3
        file = self.save(bytes(self.image))
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["settings", "show", "--file", str(file)]), 0)
        for value in (
            '"curve-right": "soft"',
            '"remap-b": "none"',
            '"cable-r4": "a"',
            '"r4": "lt"',
            '"ring": "1"',
        ):
            self.assertIn(value, output.getvalue())
        _ = file.write_bytes(snapshot())
        with self.assertRaises(DeviceError):
            _ = settings.run("show", "", "", False, file)
        self.controller.assert_not_called()

    def test_live_change_only_sends_one_command(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["settings", "set", "vibration", "75"]), 0)
        self.send.assert_called_once_with(packet(b"\x54\x0b\x4b"))
        self.send.return_value = 63
        with self.assertRaisesRegex(DeviceError, "Short settings write"):
            _ = settings.run("set", "buzz", "0", True, None)
        self.assertEqual(self.send.call_count, 2)

    def test_save_and_reset_read_back_pending_values(self):
        def write(data: bytes) -> int:
            if data[3] == 0x55:
                self.image[settings.SECTOR : settings.SECTOR + settings.SIZE] = record(vibration=75)
            if data[3] == 0x56:
                self.image[settings.SECTOR : settings.SECTOR + settings.SIZE] = record()
            return len(data)

        self.send.side_effect = write
        result = settings.run("set", "vibration", "75", True, None)
        self.assertEqual(result["record"], "saved")
        self.assertEqual(
            self.send.call_args_list, [call(packet(c)) for c in (b"\x54\x0b\x4b", b"\x55", b"\x53")]
        )
        self.send.reset_mock()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            _ = main(["settings", "reset"])
        self.send.assert_not_called()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["settings", "reset", "--confirm"]), 0)
        self.assertEqual(
            self.send.call_args_list, [call(packet(c)) for c in (b"\x52\x00", b"\x56", b"\x53")]
        )

    def test_old_record_does_not_confirm_new_value(self):
        self.image[settings.SECTOR : settings.SECTOR + settings.SIZE] = record()
        with (
            patch("u2cdo.settings.time.monotonic", side_effect=[0, 2]),
            self.assertRaisesRegex(DeviceError, "readback"),
        ):
            _ = settings.run("set", "ring", "off", True, None)

    def test_unknown_sector_data_blocks_all_persistent_commands(self):
        self.image[settings.SECTOR + 4095] = 0
        for operation in ("save", "set", "reset"):
            with self.assertRaisesRegex(DeviceError, "settings sector"):
                _ = settings.run(operation, "buzz", "1", True, None)
        self.send.assert_not_called()

    def test_reject_stock_pending_and_paddle_conflict(self):
        self.image[fw.RECORD + 24] = 1
        with self.assertRaisesRegex(DeviceError, "custom"):
            _ = settings.run("save", "", "", False, None)
        with self.assertRaisesRegex(DeviceError, "reserved"):
            _ = settings.run("set", "l4", "a", False, None)
        self.image[:] = snapshot("stock")
        with self.assertRaisesRegex(DeviceError, "custom"):
            _ = settings.run("set", "buzz", "0", False, None)
        self.send.assert_not_called()
