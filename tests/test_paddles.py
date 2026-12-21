import io
from contextlib import redirect_stderr
from typing import cast
from unittest.mock import patch

from tests.test_plan import STOCK, PlanFixture, snapshot
from u2cdo import DeviceError, _tc32, patches, plan
from u2cdo import firmware as fw
from u2cdo.cli import main


class PaddleTests(PlanFixture):
    def test_custom_layout(self):
        app = plan.build(STOCK, "custom")
        pos = patches.OUTPUT - fw.BASE
        self.assertEqual(app[pos : pos + 112], _tc32.RUMBLE.ljust(112, b"\0"))

        def read(addr: int, size: int) -> bytes:
            return app[addr - fw.BASE : addr - fw.BASE + size]

        name = b"8BitDo Ultimate 2C (L4/R4)"
        self.assertEqual(read(0x17254, 29), (bytes([len(name) + 1, 9]) + name).ljust(29, b"\0"))
        self.assertEqual(read(0x172DC, 27), name.ljust(27, b"\0"))
        self.assertEqual(read(0xA214, 2), bytes([len(name) + 2, 0xA1]))
        self.assertEqual(int.from_bytes(read(0x17488, 4), "little"), len(name))
        self.assertEqual(read(0x173C0, 7), bytes.fromhex("02 5e04 220b 2305"))
        self.assertEqual(read(0x17764, 4), bytes.fromhex("91830100"))
        self.assertEqual(read(0x18098, 2), bytes.fromhex("03 02"))
        self.assertEqual(read(0xB908, 460), _tc32.INPUT.ljust(460, b"\0"))
        length = int.from_bytes(read(0x177A0, 4), "little")
        pointer = int.from_bytes(read(0x177A8, 4), "little")
        self.assertEqual((pointer, length), (0x18274, 242))
        self.assertEqual(read(pointer, length), _tc32.REPORT_MAP)

    def test_reject_invalid_inputs_and_oversized_components(self):
        for name, size in (("INPUT", 461), ("REPORT_MAP", 284), ("RUMBLE", 113)):
            with (
                patch.object(_tc32, name, bytes(size)),
                self.assertRaisesRegex(DeviceError, "component"),
            ):
                _ = plan.build(STOCK, "custom")

    def test_same_size_component_damage_blocks_planning_and_simulation(self):
        current = self.save(snapshot())
        for name in ("INPUT", "REPORT_MAP", "RUMBLE"):
            data = cast(bytes, getattr(_tc32, name))
            damaged = bytes([data[0] ^ 1]) + data[1:]
            with (
                self.subTest(component=name),
                patch.object(_tc32, name, damaged),
                patch("u2cdo.simulation.simulate") as simulate,
                self.assertRaisesRegex(DeviceError, "target hash"),
            ):
                _ = plan.preview(current, "custom", simulate="complete")
            simulate.assert_not_called()

    def test_only_custom_and_stock_are_selectable(self):
        self.assertEqual(set(fw.TARGETS), {"stock", "custom"})
        for command in ("plan", "preflight", "flash"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                _ = main(
                    [
                        command,
                        "--profile",
                        "other",
                        "--current",
                        "unused",
                        "--original",
                        "unused",
                        *([] if command == "plan" else ["--confirm-target", "0" * 64]),
                    ]
                )

    def test_modified_custom_backup_refuses_planning(self):
        for offset in (0, 0xB908 - fw.BASE, fw.PAYLOAD_SIZE, fw.END - fw.BASE - 1):
            data = bytearray(snapshot("custom"))
            data[fw.BASE + offset] ^= 1
            self.assertIsNone(fw.snapshot_info(bytes(data))["patches"])
            with self.assertRaises(DeviceError):
                _ = plan.prepare(self.save(bytes(data)), "stock")
