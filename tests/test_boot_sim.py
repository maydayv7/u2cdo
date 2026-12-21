import unittest
from unittest.mock import patch

from u2cdo import DeviceError
from u2cdo.boot_reports import crc16
from u2cdo.boot_sim import VirtualBootloader, replay
from u2cdo.firmware import ERASED, PADDING, PAYLOAD_SIZE
from u2cdo.simulation import STEPS

TARGET = bytes(range(256)) * (PAYLOAD_SIZE // 256) + PADDING
INITIAL = bytes(len(TARGET))
ERASE = bytes.fromhex("05 04 00 00 00 00 00 00 00 00 30 01 00 00 60 00 00").ljust(64, b"\0")
FIRST = (
    bytes.fromhex("05 03 00 00 00 2e 00 ed 7c 00 24 01 00 00 60 00 00") + bytes(range(46)) + b"\0"
)
LAST = bytes.fromhex("05 03 00 00 00 02 00 01 90 00 24 01 00 fe 83 01 00 fe ff").ljust(64, b"\0")
READ = bytes.fromhex("05 05 00 00 00 26 00 00 00 26 00 00 00 da 8f 01 00").ljust(64, b"\0")
RESTART = b"\x05\x07" + bytes(62)


def flip(packet: bytes, index: int) -> bytes:
    return packet[:index] + bytes([packet[index] ^ 1]) + packet[index + 1 :]


class BootSimulationTests(unittest.TestCase):
    def test_reports_at_application_and_payload_boundaries(self):
        self.assertEqual(crc16(b"123456789"), 0x4B37)
        reports: list[bytes] = []
        receive = VirtualBootloader.receive

        def record(device: VirtualBootloader, packet: bytes) -> bytes | None:
            reports.append(packet)
            return receive(device, packet)

        with patch.object(VirtualBootloader, "receive", record):
            device = replay(INITIAL, TARGET, len(STEPS))
        self.assertEqual(len(reports), 5012)
        self.assertEqual(reports[0], ERASE)
        self.assertEqual(reports[1:1693], reports[3319:-1])
        self.assertEqual(device.blank_checked, len(TARGET))
        self.assertEqual(reports[1693], FIRST)
        self.assertEqual(reports[3318], LAST)
        self.assertEqual(reports[-2:], [READ, RESTART])
        self.assertEqual(device.written, PAYLOAD_SIZE)
        self.assertEqual(device.verified, len(TARGET))
        self.assertEqual(bytes(device.app), TARGET)
        self.assertTrue(device.restarted)
        with self.assertRaises(DeviceError):
            _ = device.receive(RESTART)

    def test_rejects_malformed_or_out_of_order_reports_before_mutation(self):
        device = VirtualBootloader(INITIAL)
        for packet in (
            ERASE[:-1],
            ERASE + b"\0",
            FIRST,
            READ,
            RESTART,
            *(flip(ERASE, i) for i in (0, 1, 2, 3, 5, 7, 9, 13, 17)),
        ):
            with self.assertRaises(DeviceError):
                _ = device.receive(packet)
        self.assertEqual(bytes(device.app), INITIAL)
        _ = device.receive(ERASE)
        erased = bytes(device.app)
        for packet in (
            ERASE,
            LAST,
            READ,
            RESTART,
            *(flip(FIRST, i) for i in (5, 7, 9, 13, 17, 63)),
        ):
            with self.assertRaises(DeviceError):
                _ = device.receive(packet)
        self.assertEqual(bytes(device.app), erased)
        _ = device.receive(FIRST)
        with self.assertRaises(DeviceError):
            _ = device.receive(FIRST)
        self.assertEqual(device.written, 46)

    def test_partial_erase_has_no_acknowledgement_and_cannot_continue(self):
        device = VirtualBootloader(INITIAL)
        self.assertIsNone(device.receive(ERASE, sectors=7))
        self.assertEqual(bytes(device.app), b"\xff" * (7 * 4096) + INITIAL[7 * 4096 :])
        with self.assertRaises(DeviceError):
            _ = device.receive(FIRST)

    def test_blank_recovery_starts_at_the_first_write(self):
        device = replay(ERASED, TARGET, len(STEPS))
        self.assertEqual(device.requests, 3319)
        self.assertEqual(device.erased, 0)
        self.assertEqual(device.blank_checked, 0)
        self.assertTrue(device.restarted)
        self.assertEqual(bytes(device.app), TARGET)
        with self.assertRaisesRegex(DeviceError, "erase"):
            _ = VirtualBootloader(ERASED).receive(ERASE)

    def test_lost_or_corrupted_replies_stop_at_the_first_failure(self):
        receive = VirtualBootloader.receive
        seen: list[bytes] = []

        def fault(device: VirtualBootloader, packet: bytes) -> bytes | None:
            seen.append(packet)
            reply = receive(device, packet)
            if packet != at or len(seen) != count or reply is None:
                return reply
            if isinstance(damage, int):
                return flip(reply, damage)
            return reply[:-1] if damage == "truncate" else None

        cases: list[tuple[bytes, str | int, int]] = [
            (ERASE, "drop", 1),
            (READ, "drop", 1693),
            (READ, 55, 1693),
            (FIRST, "drop", 1694),
            (FIRST, "truncate", 1694),
            (LAST, "drop", 3319),
            (READ, "drop", 5011),
            (READ, 55, 5011),
        ]
        cases.extend((FIRST, i, 1694) for i in (0, 2, 4, 6, 8, 10, 14))
        for at, damage, count in cases:
            seen.clear()
            with (
                self.subTest(command=at[1], damage=damage),
                patch.object(VirtualBootloader, "receive", fault),
            ):
                with self.assertRaises(DeviceError):
                    _ = replay(INITIAL, TARGET, len(STEPS))
                self.assertEqual(len(seen), count)
                self.assertEqual(seen[-1], at)
