import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import cast, final
from unittest.mock import MagicMock, Mock, call, patch

from tests.test_plan import PlanFixture, snapshot
from u2cdo import DeviceError, boot_reports, power, recovery
from u2cdo import firmware as fw
from u2cdo.boot_sim import VirtualBootloader
from u2cdo.cli import main
from u2cdo.devices import Device

BOOT = Device("update-mode", b"test-device", True)


@final
class Controller:
    """A USB endpoint backed by synthetic flash and the packet emulator"""

    def __init__(self, initial: bytes, *, windows: bool = False, fault: str = ""):
        self.memory = bytearray(initial)
        self.windows = windows
        self.fault = fault
        self.engine = VirtualBootloader(initial[fw.BASE : fw.END])
        self.reply = b""
        self.erases = 0
        self.writes = 0
        self.restarts = 0
        self.verified = 0
        self.open_path = Mock()
        self.close = Mock()

    def write(self, output: bytes) -> int:
        report = output[1:] if self.windows else output
        if len(report) != 64 or (self.windows and output[0] != 0) or report[0] != 5:
            raise AssertionError("Bad USB report framing")
        command = int.from_bytes(report[1:3], "little")
        address = int.from_bytes(report[13:17], "little")
        size = int.from_bytes(report[5:7], "little")
        if self.reply or self.restarts:
            raise AssertionError("Unexpected extra request")
        if command in (8, 5):
            if command == 8:
                data = (0x301B).to_bytes(2, "little")
            else:
                if size < 1 or size > 46 or address + size > fw.FLASH_SIZE:
                    raise AssertionError("Bad read")
                data = bytes(self.memory[address : address + size])
                if (
                    self.writes
                    and address == self.verified
                    and size == min(46, fw.FLASH_SIZE - address)
                ):
                    self.verified += size
            header = b"\0\x05\0\0" + report[1:3] + len(data).to_bytes(2, "little") + report[7:17]
            self.reply = (header + data).ljust(64, b"\0")
        elif command in (4, 3):
            ack = self.engine.receive(report)
            if ack is None:
                raise AssertionError("Incomplete emulator operation")
            self.reply = ack
            if self.fault in ("short-echo", "bad-erase", "bad-block"):
                self.reply = ack[:6] + bytes(8) + ack[14:]
            if command == 4:
                self.erases += 1
                self.memory[fw.BASE : fw.END] = self.engine.app
                if self.fault == "erase-timeout":
                    self.reply = b""
                elif self.fault in ("bad-erase", "false-success"):
                    self.memory[fw.END - 1] = 0
            else:
                self.writes += 1
                start = address - fw.BASE
                self.memory[address : address + size] = self.engine.app[start : start + size]
                if self.fault == "bad-block":
                    self.memory[address] ^= 1
                if self.fault == "tail-timeout" and address == 0x18400:
                    self.reply = b""
                if self.writes == 10:
                    if self.fault == "timeout":
                        self.reply = b""
                    elif self.fault == "short":
                        return len(output) - 1
                    elif self.fault == "disconnect":
                        raise OSError("Device lost")
                    elif self.fault == "interrupt":
                        raise KeyboardInterrupt
                    elif self.fault in ("status", "stale"):
                        bad = bytearray(ack)
                        bad[2 if self.fault == "status" else 14] ^= 1
                        self.reply = bytes(bad)
                if address + size == fw.END:
                    if self.fault == "padding":
                        self.memory[fw.END - 1] ^= 1
                    elif self.fault == "protected":
                        self.memory[-1] ^= 1
        elif command == 7:
            self.restarts += 1
            if self.verified != fw.FLASH_SIZE or report != b"\x05\x07" + bytes(62):
                raise AssertionError("Restart before complete readback")
            if self.fault == "restart":
                raise OSError("Disconnected on restart")
        else:
            raise AssertionError("Unexpected request")
        return len(output)

    def read(self, size: int, timeout_ms: int) -> bytes:
        if size != 64 or timeout_ms < 1:
            raise AssertionError("Invalid read")
        reply, self.reply = self.reply, b""
        return reply


class FlashTests(PlanFixture):
    def invoke(
        self,
        controller: Controller,
        profile: str = "custom",
        *,
        record: Path | None = None,
        confirm: str | None = None,
        digest: str | None = None,
        tty: bool = True,
        scans: list[list[Device]] | None = None,
        use_copies: bool = False,
        installed: str = "initial",
    ) -> tuple[int, str, str]:
        backups: list[str] = []
        if not use_copies:
            original = self.save(snapshot("stock"), "original")
            current = self.save(snapshot(installed))
            backups = ["--current", str(current), "--original", str(original)]
        mode = ["--recover", str(record)] if record else ["--profile", profile]
        phrase = "RECOVER stock" if record else f"FLASH {profile}"

        def answer() -> str:
            if controller.fault == "changed":
                controller.memory[fw.BASE + 17] ^= 1
            return (confirm or phrase) + "\n"

        terminal = Mock(isatty=Mock(return_value=tty), readline=answer)
        out, err = io.StringIO(), io.StringIO()
        with (
            patch("u2cdo.usb.devices", return_value=[BOOT], side_effect=scans),
            patch("u2cdo.usb.LinuxHID", return_value=controller),
            patch("u2cdo.usb.hid_module", return_value=Mock(device=Mock(return_value=controller))),
            patch("u2cdo.recovery.data_dir", return_value=self.root),
            patch("u2cdo.power.awake"),
            patch("sys.platform", "win32" if controller.windows else "linux"),
            patch("sys.stdin", terminal),
            redirect_stderr(err),
            redirect_stdout(out),
        ):
            code = main(
                [
                    "flash",
                    *mode,
                    *backups,
                    "--confirm-target",
                    digest or fw.TARGETS[profile],
                ]
            )
        return code, out.getvalue(), err.getvalue()

    def record(self) -> Path:
        records = list(self.root.glob("recovery/*/flash.record"))
        self.assertEqual(len(records), 1)
        return records[0]

    def test_install_and_stock_restore_both_hosts(self):
        for windows in (False, True):
            for profile in ("stock", "custom"):
                device = Controller(snapshot(), windows=windows)
                code, output, error = self.invoke(device, profile)
                self.assertEqual(code, 0, error)
                self.assertEqual(cast(dict[str, object], json.loads(output))["outcome"], "verified")
                self.assertEqual(
                    (device.erases, device.writes, device.restarts),
                    (1, 1626 if profile == "stock" else 1692, 1),
                )
                self.assertEqual(device.verified, fw.FLASH_SIZE)
                self.assertEqual(bytes(device.memory), snapshot(profile))
                device.close.assert_called_once()
                if windows:
                    device.open_path.assert_called_once_with(BOOT.path)
        self.assertEqual(len(list(self.root.glob("recovery/*/flash.verified"))), 4)

    def test_lost_first_extension_reply_stops_and_recovers_stock(self):
        device = Controller(snapshot(), fault="tail-timeout")
        code, _, error = self.invoke(device, "custom")
        self.assertEqual(code, 1)
        self.assertIn("0x18400", error)
        self.assertEqual((device.writes, device.restarts), (1627, 0))
        fresh = Controller(bytes(device.memory), windows=True)
        code, _, error = self.invoke(fresh, "stock", record=self.record(), use_copies=True)
        self.assertEqual(code, 0, error)
        self.assertEqual(bytes(fresh.memory), snapshot("stock"))

    def test_unchanged_skips_erase_restart_and_record(self):
        device = Controller(snapshot("custom"))
        code, out, _ = self.invoke(device, "custom", installed="custom", tty=False)
        self.assertEqual(code, 0)
        self.assertEqual(cast(dict[str, object], json.loads(out))["outcome"], "unchanged")
        self.assertEqual((device.erases, device.writes, device.restarts), (0, 0, 0))
        self.assertFalse((self.root / "recovery").exists())

    def test_wrong_hash_confirmation_or_changed_device_stops_before_erase(self):
        device = Controller(snapshot())
        self.assertEqual(self.invoke(device, digest="a" * 64, scans=[])[0], 1)
        self.assertEqual(self.invoke(device, confirm="yes")[0], 1)
        self.assertEqual(self.invoke(device, tty=False)[0], 1)
        replacement = Device("update-mode", b"another", True)
        self.assertEqual(self.invoke(device, scans=[[BOOT]] * 3 + [[replacement]])[0], 1)
        device.memory[fw.BASE] ^= 1
        self.assertEqual(self.invoke(device)[0], 1)
        self.assertEqual(device.erases, 0)
        self.assertFalse((self.root / "recovery").exists())

    def test_memory_change_during_confirmation_stops_before_erase(self):
        device = Controller(snapshot(), fault="changed")
        code, _, error = self.invoke(device)
        self.assertEqual(code, 1)
        self.assertIn("differs", error)
        self.assertEqual(device.erases, 0)
        self.assertFalse((self.root / "recovery").exists())

    def test_failed_save_cannot_erase(self):
        device = Controller(snapshot())
        with patch("u2cdo.recovery.begin", side_effect=OSError("Disk full")):
            self.assertEqual(self.invoke(device)[0], 1)
        with patch("u2cdo.recovery.sync_directories", side_effect=OSError("Sync failed")):
            self.assertEqual(self.invoke(device)[0], 1)
        with patch("u2cdo.recovery.backup.save_copies"):
            self.assertEqual(self.invoke(device)[0], 1)
        self.assertEqual(device.erases, 0)

    def test_spare_record_survives_loss_of_all_three_inputs(self):
        initial = Controller(snapshot(), fault="disconnect")
        self.assertEqual(self.invoke(initial)[0], 1)
        record = self.record()
        spare = record.with_suffix(".spare")
        self.assertEqual(spare.read_bytes(), record.read_bytes())
        if os.name == "posix":
            for item in record.parent.iterdir():
                self.assertEqual(item.stat().st_mode & 0o777, 0o600)
        record.unlink()
        for name in ("current", "original"):
            (self.root / name / "controller.bin").unlink()

        output = io.StringIO()
        with patch("u2cdo.usb.connection") as connect, redirect_stdout(output):
            self.assertEqual(main(["recover", "--check", str(spare)]), 0)
            connect.assert_not_called()
        result = cast(dict[str, object], json.loads(output.getvalue()))
        self.assertEqual(result["profile"], "custom")
        self.assertEqual(result["stock_app_sha256"], fw.TARGETS["stock"])
        self.assertFalse(result["hardware_checked"])
        self.assertNotIn("unit01", output.getvalue())
        fresh = Controller(bytes(initial.memory), windows=True)
        code, _, error = self.invoke(fresh, "stock", record=spare, use_copies=True)
        self.assertEqual(code, 0, error)
        self.assertEqual(bytes(fresh.memory), snapshot("stock"))
        self.assertTrue(record.with_suffix(".verified").exists())

    def test_recovery_copies_and_retired_spares_fail_closed(self):
        initial = Controller(snapshot(), fault="erase-timeout")
        self.assertEqual(self.invoke(initial, "stock")[0], 1)
        record = self.record()
        spare = record.with_suffix(".spare")
        fresh = Controller(bytes(initial.memory))
        for file in (
            record,
            spare,
            *(record.parent / name for name in ("original.bin", "current.bin", "SHA256SUMS")),
        ):
            data = file.read_bytes()
            _ = file.write_bytes(b"bad")
            path = spare if file == spare else record
            with self.subTest(file=file.name):
                self.assertEqual(
                    self.invoke(fresh, "stock", record=path, scans=[], use_copies=True)[0], 1
                )
            _ = file.write_bytes(data)
        self.assertEqual(self.invoke(fresh, "stock", record=record, use_copies=True)[0], 0)
        self.assertEqual(self.invoke(fresh, "stock", record=spare, scans=[], use_copies=True)[0], 1)
        self.assertEqual(fresh.restarts, 1)

    def test_recover_when_power_fails_inside_a_sector_or_a_block(self):
        for fault in ("erase-timeout", "disconnect"):
            with self.subTest(fault=fault):
                failed = Controller(snapshot(), fault=fault)
                self.assertEqual(self.invoke(failed)[0], 1)
                self.assertEqual(failed.restarts, 0)
                if fault == "erase-timeout":
                    cut = fw.BASE + 3 * boot_reports.SECTOR + 137
                    failed.memory[cut : fw.END] = snapshot()[cut : fw.END]
                else:
                    end = fw.BASE + failed.writes * boot_reports.BLOCK
                    failed.memory[end - 19 : end] = b"\xff" * 19
                fresh = Controller(bytes(failed.memory), windows=True)
                code, _, error = self.invoke(fresh, "stock", record=self.record())
                self.assertEqual(code, 0, error)
                self.assertEqual(bytes(fresh.memory), snapshot("stock"))
                self.assertEqual((fresh.verified, fresh.restarts), (fw.FLASH_SIZE, 1))

    def test_recovery_skips_only_a_fully_erased_application(self):
        failed = Controller(snapshot(), fault="erase-timeout")
        self.assertEqual(self.invoke(failed, "stock")[0], 1)
        record = self.record()
        partial = Controller(bytes(failed.memory))
        partial.memory[fw.END - 1] = 0
        code, _, error = self.invoke(partial, "stock", record=record, confirm="cancel")
        self.assertEqual(code, 1)
        self.assertIn("Erase 0x6000", error)
        self.assertEqual(partial.erases, 0)
        blank = Controller(bytes(failed.memory), fault="short-echo")
        code, _, error = self.invoke(blank, "stock", record=record)
        self.assertEqual(code, 0, error)
        self.assertIn("without another erase", error)
        self.assertEqual((blank.erases, blank.writes, blank.restarts), (0, 1626, 1))
        self.assertEqual(bytes(blank.memory), snapshot("stock"))

    def test_verify_every_erase_and_blocks_with_incomplete_replies(self):
        for fault, writes in (("bad-erase", 0), ("false-success", 0), ("bad-block", 1)):
            device = Controller(snapshot(), fault=fault)
            code, _, error = self.invoke(device, "stock")
            self.assertEqual(code, 1)
            self.assertIn("readback failed", error)
            self.assertEqual((device.erases, device.writes, device.restarts), (1, writes, 0))

    def test_failed_mutations_never_retry_or_restart(self):
        for fault in (
            "erase-timeout",
            "timeout",
            "short",
            "disconnect",
            "interrupt",
            "status",
            "stale",
            "padding",
            "protected",
        ):
            with self.subTest(fault=fault):
                device = Controller(snapshot(), fault=fault)
                code, _, error = self.invoke(device)
                self.assertEqual(code, 1)
                self.assertIn("without restart", error)
                expected = (
                    0
                    if fault == "erase-timeout"
                    else 1692
                    if fault in ("padding", "protected")
                    else 10
                )
                self.assertEqual((device.erases, device.writes, device.restarts), (1, expected, 0))
        self.assertFalse(list(self.root.glob("recovery/*/flash.verified")))

    def test_recovery_requires_live_record_and_original_protected_bytes(self):
        failed = Controller(snapshot(), fault="timeout")
        self.assertEqual(self.invoke(failed)[0], 1)
        record = self.record()
        self.assertNotIn(b"unit01", record.read_bytes())
        if os.name == "posix":
            self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        partial = bytes(failed.memory)
        for offset in (0, fw.BASE - 1, fw.END, fw.RECORD + 24, 0x76000, fw.FLASH_SIZE - 1):
            wrong = Controller(partial)
            wrong.memory[offset] ^= 1
            self.assertEqual(self.invoke(wrong, "stock", record=record)[0], 1)
            self.assertEqual(wrong.erases, 0)
        device = Controller(partial, windows=True)
        self.assertEqual(self.invoke(device, "stock")[0], 1)
        self.assertEqual(self.invoke(device, record=record)[0], 1)
        self.assertEqual(self.invoke(device, "stock", record=record, confirm="FLASH stock")[0], 1)
        self.assertEqual(device.erases, 0)
        code, _, err = self.invoke(device, "stock", record=record)
        self.assertEqual(code, 0, err)
        self.assertEqual(bytes(device.memory), snapshot("stock"))
        self.assertEqual(device.restarts, 1)
        self.assertEqual(self.invoke(Controller(partial), "stock", record=record, scans=[])[0], 1)

    def test_interrupted_recovery_preserves_record_for_next_attempt(self):
        initial = Controller(snapshot(), fault="timeout")
        self.assertEqual(self.invoke(initial)[0], 1)
        record = self.record()
        saved = record.read_bytes()
        different = Controller(snapshot("other"))
        self.assertEqual(self.invoke(different, "stock", record=record)[0], 1)
        self.assertEqual(different.erases, 0)
        failed = Controller(bytes(initial.memory), fault="erase-timeout")
        self.assertEqual(self.invoke(failed, "stock", record=record)[0], 1)
        self.assertEqual(failed.restarts, 0)
        self.assertEqual(self.record().read_bytes(), saved)
        fresh = Controller(bytes(failed.memory))
        self.assertEqual(self.invoke(fresh, "stock", record=record)[0], 0)
        self.assertEqual(bytes(fresh.memory), snapshot("stock"))
        self.assertFalse(record.exists())

    def test_verified_stock_after_interruption_needs_no_further_write(self):
        device = Controller(snapshot())
        with patch("u2cdo.recovery.finish", side_effect=OSError("Storage failure")):
            self.assertEqual(self.invoke(device, "stock")[0], 1)
        self.assertEqual(device.restarts, 0)
        fresh = Controller(bytes(device.memory))
        self.assertEqual(self.invoke(fresh, "stock", record=self.record())[0], 0)
        self.assertEqual((fresh.erases, fresh.writes, fresh.restarts), (0, 0, 0))
        self.assertFalse(list(self.root.glob("recovery/*/flash.record")))

    def test_lost_restart_is_reported_and_never_repeated(self):
        device = Controller(snapshot(), fault="restart")
        code, _, err = self.invoke(device)
        self.assertEqual(code, 1)
        self.assertIn("Restart unconfirmed", err)
        self.assertEqual(device.restarts, 1)
        self.assertTrue(list(self.root.glob("recovery/*/flash.verified")))
        self.assertFalse(list(self.root.glob("recovery/*/flash.record")))

    def test_damaged_or_simulated_record_cannot_recover_hardware(self):
        with patch("u2cdo.recovery.data_dir", return_value=self.root):
            _ = recovery.preflight(
                self.save(snapshot()),
                self.save(snapshot("stock"), "original"),
                "custom",
                fw.TARGETS["custom"],
                interrupt="after:write:1",
            )
        simulated = next(self.root.glob("recovery/*/simulation.record"))
        record = simulated.with_name("flash.record")
        device = Controller(snapshot())
        for data in (simulated.read_bytes(), b"bad"):
            _ = record.write_bytes(data)
            self.assertEqual(self.invoke(device, "stock", record=record, scans=[])[0], 1)
        self.assertEqual(device.erases, 0)

    def test_windows_sleep_guard_restores_previous_state_on_failure(self):
        state = Mock(return_value=0x80000002)
        with (
            patch("u2cdo.power.os.name", "nt"),
            patch("ctypes.WinDLL", return_value=Mock(SetThreadExecutionState=state), create=True),
            self.assertRaises(KeyboardInterrupt),
            power.awake(),
        ):
            raise KeyboardInterrupt
        self.assertEqual(state.call_args_list, [call(0x80000001), call(0x80000002)])

    def test_linux_sleep_guard_rejects_missing_acknowledgement(self):
        child = MagicMock(stdout=io.BytesIO(b""))
        with (
            patch("u2cdo.power.os.name", "posix"),
            patch("u2cdo.power.subprocess.Popen", return_value=child),
            patch("select.select", return_value=([1], [], [])),
            self.assertRaisesRegex(DeviceError, "sleep prevention"),
            power.awake(),
        ):
            self.fail("Guard did not acquire an inhibitor")

    def test_block_bounds(self):
        for offset, data in (
            (-46, bytes(46)),
            (1, bytes(46)),
            (0, bytes(45)),
            (fw.PAYLOAD_SIZE, b""),
            (fw.PAYLOAD_SIZE - 2, bytes(3)),
        ):
            with self.assertRaises(DeviceError):
                _ = boot_reports.write_block(offset, data)
