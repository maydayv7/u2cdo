import io
import json
import sys
import unittest
from collections.abc import Generator
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast, final, override
from unittest.mock import Mock, patch

from u2cdo import DeviceError, bootloader, firmware, usb
from u2cdo.cli import main
from u2cdo.devices import Device, boot_target, linux_devices

PAYLOAD = bytes(range(256)) * (firmware.PAYLOAD_SIZE // 256)
BOOT = Device("update-mode", b"mock-path", True)
IDENTITY = bytes.fromhex("05 08 00 00 00 04 00 00 00 04 00 00 00").ljust(64, b"\0")


def snapshot() -> bytes:
    data = bytearray(firmware.FLASH_SIZE)
    data[:16] = bytes(range(16))
    data[firmware.BASE : firmware.END] = PAYLOAD + firmware.PADDING
    data[firmware.RECORD + 12] = 109
    data[0x76000:0x76006] = b"unit01"
    return bytes(data)


@final
class BootHID:
    def __init__(self, windows: bool = False):
        self.windows = windows
        self.memory = bytearray(snapshot())
        self.identities = [0x301B, 0x301B]
        self.requests: list[bytes] = []
        self.replies: list[bytes] = []
        self.open_path = Mock()
        self.close = Mock()

    def write(self, report: bytes) -> int:
        self.requests.append(report)
        packet = report[1:] if self.windows else report
        if len(packet) != 64 or (self.windows and report[0] != 0):
            raise AssertionError("Bad report ID or packet length")
        if packet == IDENTITY:
            payload = self.identities.pop(0).to_bytes(2, "little")
        else:
            length = int.from_bytes(packet[5:7], "little")
            start = int.from_bytes(packet[13:17], "little")
            expected = (
                b"\x05\x05"
                + bytes(3)
                + length.to_bytes(2, "little")
                + bytes(2)
                + length.to_bytes(4, "little")
                + start.to_bytes(4, "little")
                + bytes(47)
            )
            if packet != expected or not 1 <= length <= 46 or start + length > len(self.memory):
                raise AssertionError("Unexpected command or read outside flash")
            payload = bytes(self.memory[start : start + length])
        header = (
            b"\x00\x05\x00\x00" + packet[1:3] + len(payload).to_bytes(2, "little") + packet[7:17]
        )
        self.replies.append((header + payload).ljust(64, b"\0"))
        return len(report)

    def read(self, size: int, timeout_ms: int) -> bytes:
        if size != 64 or not 1 <= timeout_ms <= 1000:
            raise AssertionError("Invalid read size or deadline")
        return self.replies.pop(0)


class BootloaderTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        _ = self.enterContext(patch.object(firmware, "STOCK", sha256(PAYLOAD).hexdigest()))

    @cached_property
    def current(self) -> Path:
        root = Path(self.enterContext(TemporaryDirectory()))
        file = root / "current.bin"
        data = snapshot()
        _ = file.write_bytes(data)
        _ = (root / "SHA256SUMS").write_text(f"{sha256(data).hexdigest()}  {file.name}\n")
        return file

    @contextmanager
    def connected(
        self, hid: BootHID, scans: list[list[Device]] | None = None
    ) -> Generator[None, None, None]:
        with (
            patch("u2cdo.usb.devices", side_effect=scans, return_value=[BOOT]),
            patch("u2cdo.usb.sys.platform", "win32" if hid.windows else "linux"),
            patch("u2cdo.usb.hid_module", return_value=Mock(device=Mock(return_value=hid))),
            patch("u2cdo.usb.LinuxHID", return_value=hid),
        ):
            yield

    def test_both_hosts_read_every_byte_and_leave_update_mode_untouched(self):
        for windows in (False, True):
            hid = BootHID(windows)
            stream = io.StringIO()
            with self.connected(hid), redirect_stdout(stream), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["bootloader", "--check", str(self.current)]), 0)
            report = cast(dict[str, object], json.loads(stream.getvalue()))
            self.assertEqual(report["backup"], "matched")
            self.assertEqual(report["verified_bytes"], firmware.FLASH_SIZE)
            self.assertEqual(report["profile"], "stock 1.09")
            self.assertNotIn("mock-path", stream.getvalue())
            self.assertNotIn("unit01", stream.getvalue())
            self.assertNotIn(str(self.current), stream.getvalue())
            frames = [r[1:] if windows else r for r in hid.requests]
            self.assertEqual(frames[0], IDENTITY)
            self.assertEqual(frames[-1], IDENTITY)
            self.assertEqual(
                [int.from_bytes(r[13:17], "little") for r in frames[4:-1]],
                list(range(0, firmware.FLASH_SIZE, 46)),
            )
            self.assertEqual(bytes(hid.memory), self.current.read_bytes())
            hid.close.assert_called_once()
            if windows:
                hid.open_path.assert_called_once_with(b"mock-path")

    def test_receiver_unknown_and_aliased_memory(self):
        for who in (0x301C, 0xFFFF, 0):
            hid = BootHID()
            hid.identities = [who]
            with self.connected(hid), self.assertRaisesRegex(DeviceError, "receiver|identity"):
                _ = bootloader.check(self.current)
            self.assertEqual(hid.requests, [IDENTITY])
            hid.close.assert_called_once()
        hid = BootHID()
        hid.memory[0x20000:0x20010] = hid.memory[:16]
        with self.connected(hid), self.assertRaisesRegex(DeviceError, "repeat"):
            _ = bootloader.check(self.current)
        self.assertEqual(len(hid.requests), 3)

    def test_pending_or_changed_update_record(self):
        for offset in (12, 24, 32):
            hid = BootHID()
            hid.memory[firmware.RECORD + offset] ^= 1
            with self.connected(hid), self.assertRaisesRegex(DeviceError, "update"):
                _ = bootloader.check(self.current)
            self.assertEqual(len(hid.requests), 4)

    def test_refuse_changes_across_all_regions(self):
        for address in (
            0,
            firmware.BASE - 1,
            firmware.BASE,
            firmware.END - 1,
            firmware.BANK_B,
            0x76000,
            firmware.FLASH_SIZE - 1,
        ):
            hid = BootHID()
            hid.memory[address] ^= 1
            with self.connected(hid), self.assertRaisesRegex(DeviceError, "differs"):
                _ = bootloader.check(self.current)
            hid.close.assert_called_once()

    def test_stale_malformed_and_truncated_replies(self):
        hid = BootHID()
        wrong = bytearray.fromhex("00 05 00 00 08 00 02 00 00 00 04 00 00 00 00 00 00 00 1c 30")
        for index in (0, 1, 2, 4, 5, 6, 7, 14, 17):
            altered = wrong.copy()
            altered[index] ^= 1
            hid.replies.append(bytes(altered))
        hid.replies.append(bytes(wrong[:-1]))
        with self.connected(hid):
            self.assertEqual(bootloader.check(self.current)["backup"], "matched")
        self.assertFalse(hid.replies)

    def test_timeout_short_request_and_disconnect_close_channel(self):
        hid = BootHID()
        with (
            self.connected(hid),
            patch.object(hid, "write", return_value=64) as send,
            patch.object(hid, "read", return_value=b""),
            self.assertRaisesRegex(DeviceError, "reply"),
        ):
            _ = bootloader.check(self.current)
        self.assertEqual(send.call_count, 3)
        hid.close.assert_called_once()
        hid = BootHID(windows=True)
        with (
            self.connected(hid),
            patch.object(hid, "write", return_value=64),
            self.assertRaisesRegex(DeviceError, "Short"),
        ):
            _ = bootloader.check(self.current)
        hid.close.assert_called_once()
        hid = BootHID()
        with (
            self.connected(hid),
            patch.object(hid, "read", side_effect=OSError("removed")),
            self.assertRaises(OSError),
        ):
            _ = bootloader.check(self.current)
        hid.close.assert_called_once()

    def test_recheck_enumeration_and_identity(self):
        replacement = Device("update-mode", b"replacement")
        for scans in ([[BOOT], [replacement]], [[BOOT], [BOOT], [replacement]]):
            hid = BootHID()
            with self.connected(hid, scans), self.assertRaisesRegex(DeviceError, "changed"):
                _ = bootloader.check(self.current)
            if len(scans) == 2:
                self.assertFalse(hid.requests)
            hid.close.assert_called_once()
        hid = BootHID()
        hid.identities = [0x301B, 0x301C]
        with self.connected(hid), self.assertRaisesRegex(DeviceError, "receiver"):
            _ = bootloader.check(self.current)
        hid.close.assert_called_once()

    def test_invalid_backup_never_opens_usb(self):
        _ = self.current.write_bytes(snapshot()[:-1])
        with patch("u2cdo.usb.devices") as scan, self.assertRaises(DeviceError):
            _ = bootloader.check(self.current)
        scan.assert_not_called()

    def test_damaged_checksum_rejected_before_device_discovery(self):
        data = bytearray(snapshot())
        data[-1] ^= 1
        _ = self.current.write_bytes(data)
        with patch("u2cdo.usb.devices") as scan, self.assertRaisesRegex(DeviceError, "checksum"):
            _ = bootloader.check(self.current)
        scan.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "requires Linux file locking")
    def test_linux_prevents_interleaved_transactions(self):
        path = str(self.current)
        with closing(usb.LinuxHID(path)), self.assertRaisesRegex(DeviceError, "busy"):
            _ = usb.LinuxHID(path)
        with closing(usb.LinuxHID(path)):
            self.assertEqual(self.current.read_bytes(), snapshot())

    def test_linux_update_interface_requires_read_and_write_access(self):
        root = self.current.parent
        device = root / "hidraw12" / "device"
        device.mkdir(parents=True)
        _ = (device / "uevent").write_text("HID_ID=0003:00002DC8:00003208\n")
        with patch("u2cdo.devices.os.access", return_value=False) as access:
            found = linux_devices(root)
        access.assert_called_once_with("/dev/hidraw12", 6)
        with self.assertRaisesRegex(DeviceError, "denied"):
            _ = boot_target(found)

    def test_ambiguous_and_denied_update_targets(self):
        for found in (
            [],
            [BOOT, BOOT],
            [BOOT, Device("receiver", "r")],
            [Device("usb-vendor", "a")],
            [BOOT, Device("usb-vendor", "a")],
            [Device("update-mode", "a", False)],
        ):
            with self.assertRaises(DeviceError):
                _ = boot_target(found)

    def test_bootloader_has_no_mutating_cli_options(self):
        for option in ("--write", "--restart", "--erase", "--enter"):
            with (
                patch("u2cdo.usb.devices") as scan,
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                _ = main(["bootloader", "--check", str(self.current), option])
            scan.assert_not_called()

    def test_windows_lock_released_on_failure_and_busy_lock_refused(self):
        create = Mock(side_effect=[1, 2, None])
        close = Mock()
        with (
            patch(
                "ctypes.WinDLL",
                return_value=Mock(CreateMutexW=create, CloseHandle=close),
                create=True,
            ),
            patch("ctypes.get_last_error", side_effect=[0, 183, 5], create=True),
        ):
            with self.assertRaisesRegex(DeviceError, "removed"), usb.windows_lock():
                with self.assertRaisesRegex(DeviceError, "Another U2CDO"), usb.windows_lock():
                    self.fail("Busy USB lock was accepted")
                close.assert_called_once_with(2)
                raise DeviceError("removed")
            close.assert_called_with(1)
            with self.assertRaisesRegex(DeviceError, "error 5"), usb.windows_lock():
                self.fail("Access without a USB lock was accepted")
            self.assertEqual(close.call_count, 2)
            self.assertEqual(create.call_args_list[0], create.call_args_list[1])

    @unittest.skipUnless(sys.platform == "win32", "requires a Windows mutex")
    def test_native_windows_lock_excludes_a_second_open(self):
        with (
            usb.windows_lock(),
            self.assertRaisesRegex(DeviceError, "Another U2CDO"),
            usb.windows_lock(),
        ):
            self.fail("Busy USB lock was accepted")
        with usb.windows_lock():
            pass
