import io
import unittest
from contextlib import redirect_stderr
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import final
from unittest.mock import Mock, patch

from u2cdo import DeviceError, linux
from u2cdo.cli import main
from u2cdo.devices import Device, linux_devices, usage_page, usb_target, windows_devices
from u2cdo.firmware import FLASH_SIZE
from u2cdo.usb import Reader, controller, exchange


@final
class SimulatedHID:
    def __init__(self):
        self.memory = bytes(range(256)) * (FLASH_SIZE // 256)
        self.requests: list[bytes] = []
        self.responses: list[bytes] = []

    def write(self, data: bytes) -> int:
        self.requests.append(data)
        address = int.from_bytes(data[14:18], "little")
        length = int.from_bytes(data[6:8], "little")
        reply = bytearray(64)
        reply[:5] = b"\x02\x05\0\0\x05"
        reply[6:8] = data[6:8]
        reply[14:18] = data[14:18]
        reply[18 : 18 + length] = self.memory[address : address + length]
        self.responses.append(bytes(reply))
        return len(data)

    def read(self, _size: int, _timeout_ms: int) -> bytes:
        return self.responses.pop(0)


class ProtocolTests(unittest.TestCase):
    @cached_property
    def hid(self) -> SimulatedHID:
        return SimulatedHID()

    @cached_property
    def reader(self) -> Reader:
        return Reader(self.hid)

    def test_full_read_uses_only_bounded_read_requests(self):
        self.assertEqual(self.reader.read(0, FLASH_SIZE), self.hid.memory)
        addr = 0
        for r in self.hid.requests:
            n = min(46, FLASH_SIZE - addr)
            expected = (
                b"\x81\x05\x05"
                + bytes(3)
                + n.to_bytes(2, "little")
                + bytes(6)
                + addr.to_bytes(4, "little")
                + bytes(46)
            )
            self.assertEqual(r, expected)
            addr += n
        self.assertEqual(addr, FLASH_SIZE)

    def test_usb_exchange_rejects_mutating_and_unknown_commands_before_io(self):
        for platform, prefix in (("win32", b"\0"), ("linux", b"")):
            with patch("sys.platform", platform):
                for request in (
                    prefix + b"\x05\x03" + bytes(62),
                    prefix + b"\x05\x04" + bytes(62),
                    prefix + b"\x05\x07" + bytes(62),
                    prefix + b"\x05\x05" + bytes(61),
                    b"\x81\x05\x00\x51" + bytes(60),
                    b"\x81\x05\x05\x01" + bytes(60),
                    bytes(64),
                ):
                    with self.assertRaisesRegex(DeviceError, "read-only"):
                        _ = exchange(self.hid, request, lambda _: True)
        self.assertFalse(self.hid.requests)

    def test_invalid_bounds(self):
        for a, n in [(-1, 1), (FLASH_SIZE, 1), (0, 0), (FLASH_SIZE - 2, 3)]:
            with self.assertRaises(ValueError):
                _ = self.reader.read(a, n)
        self.assertFalse(self.hid.requests)

    def test_stale_truncated_and_malformed_replies(self):
        _ = self.reader.read(5, 12)
        _ = self.hid.write(self.hid.requests[-1])
        valid = self.hid.responses.pop()
        for index in [0, 1, 2, 4, 6, 7, 14, 17]:
            bad = bytearray(valid)
            bad[index] ^= 1
            bad[18] = 99
            self.hid.responses.append(bytes(bad))
        self.hid.responses.append(valid[:20])
        self.assertEqual(self.reader.read(5, 12), bytes(range(5, 17)))
        self.assertFalse(self.hid.responses)

    def test_empty_reply_never_unlocks_flash(self):
        with patch.object(self.hid, "read", return_value=b""), self.assertRaises(DeviceError):
            self.reader.check_controller()
        self.assertEqual([r[:3] for r in self.hid.requests], [b"\x81\x05\x05"] * 3)

    def test_receiver(self):
        self.hid.memory = b"\xff" * FLASH_SIZE
        with self.assertRaisesRegex(DeviceError, "receiver"):
            self.reader.check_controller()

    def test_short_request(self):
        with patch.object(self.hid, "write", return_value=63), self.assertRaises(DeviceError):
            self.reader.check_controller()

    def test_windows_framing_and_close(self):
        dev = Device("usb-vendor", b"path")
        hid = Mock(wraps=self.hid)
        open_path = Mock()
        close = Mock()
        hid.open_path = open_path
        hid.close = close
        with (
            patch("u2cdo.usb.sys.platform", "win32"),
            patch("u2cdo.usb.devices", return_value=[dev]),
            patch("u2cdo.usb.hid_module", return_value=Mock(device=Mock(return_value=hid))),
            controller() as reader,
        ):
            _ = reader.inspect()
        close.assert_called_once()
        open_path.assert_called_once_with(b"path")
        self.assertTrue(all(len(r) == 64 and r[0] == 129 for r in self.hid.requests))

    def test_unsupported_commands(self):
        for cmd in ("flash", "patch", "boot", "write"):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                _ = main([cmd])


class DiscoveryTests(unittest.TestCase):
    def test_paddle_identity_on_windows_is_only_a_bluetooth_candidate(self):
        row = {
            "path": b"BTHLE-private",
            "vendor_id": 0x045E,
            "product_id": 0x0B22,
            "usage_page": 1,
            "usage": 5,
        }
        rows = [row, dict(row, manufacturer_string="Microsoft"), dict(row, path=b"USB")]
        found = windows_devices(Mock(enumerate=Mock(side_effect=[[], rows])))
        self.assertEqual(
            found, [Device("bluetooth-xbox-candidate", b"BTHLE-private", gamepad=True)]
        )
        named = dict(row, product_string="8BitDo Ultimate 2C (L4/R4)")
        self.assertTrue(
            windows_devices(Mock(enumerate=Mock(side_effect=[[], [named]])))[0].paddle_input
        )
        with self.assertRaises(DeviceError):
            _ = usb_target(found)

    def test_linux_paddle_hid_and_gamepad_discovery_agree(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        hid = root / "hidraw0" / "device"
        event = root / "event0" / "device"
        hid.mkdir(parents=True)
        (event / "id").mkdir(parents=True)
        (event / "capabilities").mkdir()
        _ = (event / "id/vendor").write_text("045e")
        _ = (event / "id/product").write_text("0b22")
        _ = (event / "capabilities/abs").write_text("03")
        for bus, name, expected in (
            (5, "8BitDo Ultimate 2C (L4/R4)", True),
            (5, "Xbox Elite Wireless Controller", False),
            (3, "8BitDo Ultimate 2C (L4/R4)", False),
        ):
            with self.subTest(bus=bus, name=name):
                _ = (hid / "uevent").write_text(
                    f"HID_ID={bus:04x}:0000045E:00000B22\nHID_NAME={name}\n"
                )
                _ = (event / "id/bustype").write_text(f"{bus:04x}")
                _ = (event / "name").write_text(name)
                found = linux_devices(root)
                self.assertEqual(any(d.paddle_input for d in found), expected)
                modes = [d.mode for d in found]
                transports = [t for _, _, t, _ in linux.gamepads(root)]
                self.assertEqual(modes, ["bluetooth-xbox-candidate"] if expected else [])
                self.assertEqual(transports, ["bluetooth"] if expected else [])

    def test_vendor_descriptor(self):
        self.assertEqual(usage_page(bytes.fromhex("067aff0901a1018502")), 0xFF7A)
        self.assertEqual(usage_page(bytes.fromhex("05010906a101067aff")), 1)
        self.assertIsNone(usage_page(b"\x06\x7a"))

    def test_wrong_or_ambiguous_target(self):
        usb = Device("usb-vendor", "a")
        for found in (
            [],
            [usb, usb],
            [Device("bluetooth", "b")],
            [usb, Device("receiver", "b")],
            [usb, Device("update-mode", "b")],
            [Device("usb-vendor", "a", False)],
        ):
            with self.assertRaises(DeviceError):
                _ = usb_target(found)

    def test_hid_collections_and_privacy(self):
        def row(page: int, path: bytes = b"USB-private", pid: int = 0x310A, vid: int = 0x2DC8):
            return {
                "vendor_id": vid,
                "product_id": pid,
                "path": path,
                "usage_page": page,
                "usage": 5,
            }

        api = Mock(
            enumerate=Mock(
                side_effect=[
                    [row(1), row(0xFF7A), row(0xFF7A, b"BTHLE-private"), row(1, b"BTHLE", 0x301B)],
                    [dict(row(1, b"BTHLE", 0x0B13, 0x045E), manufacturer_string="Microsoft")],
                ]
            )
        )
        found = windows_devices(api)
        self.assertEqual([d.mode for d in found], ["usb-vendor", "bluetooth"])
        self.assertNotIn("private", str([d.public() for d in found]))
