import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast, override
from unittest.mock import patch

from u2cdo import DeviceError, patches, plan, recovery
from u2cdo import firmware as fw
from u2cdo.cli import main

PAYLOAD = bytes(range(256)) * (fw.PAYLOAD_SIZE // 256)
STOCK = PAYLOAD + fw.PADDING


def xbox_app(*, rumble: bool, timing: bool) -> bytes:
    app = bytearray(STOCK)
    for start, end in patches.XBOX_REGIONS:
        app[start - fw.BASE : end - fw.BASE] = b"X" * (end - start)
    pos = 0x18390 - fw.BASE
    if rumble:
        app[pos : pos + 112] = b"R" * 112
    else:
        app[pos : pos + 4] = bytes.fromhex("00a07007")
    if timing:
        app[0xA0DE - fw.BASE : 0xA0E6 - fw.BASE] = bytes.fromhex("0aa00aa100a2c8a3")
    return bytes(app)


APPS = {
    "stock": STOCK,
    "xbox": xbox_app(rumble=False, timing=False),
    "xbox-timing": xbox_app(rumble=False, timing=True),
    "xbox-rumble": xbox_app(rumble=True, timing=False),
    "xbox-rumble-timing": xbox_app(rumble=True, timing=True),
}


def snapshot(profile: str = "xbox-rumble-timing") -> bytes:
    buf = bytearray(fw.FLASH_SIZE)
    buf[0:4] = b"boot"
    buf[fw.BASE : fw.END] = APPS[profile]
    buf[fw.RECORD + 12] = 109
    buf[fw.BANK_B : fw.BANK_B + len(PAYLOAD)] = PAYLOAD
    buf[0x76000:0x76006] = b"unit01"
    return bytes(buf)


class PlanFixture(unittest.TestCase):
    @override
    def setUp(self) -> None:
        hashes = {k: sha256(v).hexdigest() for k, v in APPS.items()}
        profiles = {
            digest: fw.PROFILES[fw.TARGETS[k]] for k, digest in hashes.items() if k != "stock"
        }
        _ = self.enterContext(patch.object(fw, "STOCK", sha256(PAYLOAD).hexdigest()))
        self.enterContext(patch.dict(fw.PROFILES, profiles))
        self.enterContext(patch.dict(fw.TARGETS, hashes))

    @cached_property
    def root(self) -> Path:
        return Path(self.enterContext(TemporaryDirectory()))

    def save(self, data: bytes, name: str = "current") -> Path:
        folder = self.root / name
        folder.mkdir(exist_ok=True)
        file = folder / "controller.bin"
        _ = file.write_bytes(data)
        _ = (folder / "SHA256SUMS").write_text(f"{sha256(data).hexdigest()}  {file.name}\n")
        return file


class PlanTests(PlanFixture):
    def test_all_profiles_rebuild_exactly(self):
        current = self.save(snapshot())
        for profile, expected in APPS.items():
            with self.subTest(profile=profile):
                self.assertEqual(plan.build(STOCK, APPS["xbox-rumble-timing"], profile), expected)
                result = plan.preview(current, profile)
                count = sum(
                    x != y for x, y in zip(APPS["xbox-rumble-timing"], expected, strict=True)
                )
                self.assertEqual(result["changed_bytes"], count)
                self.assertEqual(result["no_change"], profile == "xbox-rumble-timing")
                self.assertEqual(result["pairing_may_change"], profile == "stock")
                self.assertFalse(result["original_checked"])
                self.assertEqual(result["target_app_sha256"], sha256(expected).hexdigest())
        self.assertEqual(current.read_bytes(), snapshot())

    def test_precision_and_ring_changes_do_not_leak_into_target(self):
        extra = bytearray(APPS["xbox-rumble-timing"])
        extra[0x18400 - fw.BASE] ^= 1
        extra[0x7640 - fw.BASE] ^= 1
        digest = sha256(extra).hexdigest()
        with patch.dict(fw.PROFILES, {digest: fw.XBOX + fw.PRECISION}):
            self.assertEqual(plan.build(STOCK, bytes(extra), "xbox"), APPS["xbox"])

    def test_reject_corrupt_or_unknown_components(self):
        for bad in (STOCK[:-1], STOCK[:-1] + b"X", APPS["xbox"]):
            with self.assertRaises(DeviceError):
                _ = plan.build(bad, APPS["xbox-rumble-timing"], "xbox")
            with self.assertRaises(DeviceError):
                _ = plan.build(STOCK, bad, "xbox-rumble")
        with self.assertRaises(DeviceError):
            _ = plan.build(STOCK, APPS["xbox-rumble-timing"], "unsafe")
        with (
            patch.object(plan, "NO_RUMBLE", b"oops"),
            self.assertRaisesRegex(DeviceError, "target hash"),
        ):
            _ = plan.build(STOCK, APPS["xbox-rumble-timing"], "xbox")

    def test_diff_addresses_include_first_and_last_byte(self):
        other = bytearray(STOCK)
        other[:2] = b"XX"
        other[-1] = 0
        self.assertEqual(plan.differences(STOCK, bytes(other)), [(fw.BASE, 2), (fw.END - 1, 1)])
        self.assertEqual(plan.differences(STOCK, STOCK), [])
        with self.assertRaises(DeviceError):
            _ = plan.differences(STOCK[:-1], STOCK[:-1])

    def test_reject_pending_unknown_bad_version_or_blank_markers(self):
        for offset in (fw.RECORD + 24, fw.RECORD + 32, fw.RECORD + 12, fw.BASE, fw.END - 1):
            bad = bytearray(snapshot())
            bad[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(DeviceError):
                _ = plan.preview(self.save(bytes(bad)), "stock")
        for start, size in ((0, fw.BASE), (0x76000, 6)):
            bad = bytearray(snapshot())
            bad[start : start + size] = bytes(size)
            with self.assertRaisesRegex(DeviceError, "markers"):
                _ = plan.preview(self.save(bytes(bad)), "stock")

    def test_original_can_replace_missing_bank_b_but_must_be_stock(self):
        bad = bytearray(snapshot())
        bad[fw.BANK_B] ^= 1
        current = self.save(bytes(bad))
        with self.assertRaisesRegex(DeviceError, "bank B"):
            _ = plan.preview(current, "stock")
        with self.assertRaisesRegex(DeviceError, "stock 1.09"):
            _ = plan.preview(current, "stock", original=current)
        original = self.save(snapshot("stock"), "original")
        result = plan.preview(current, "stock", original=original)
        self.assertTrue(result["original_checked"])
        self.assertEqual(result["stock_source"], "original")

    def test_reject_foreign_original_or_patch_source(self):
        current = self.save(snapshot())
        for pos in (0x76003, 12):
            other = bytearray(snapshot("stock"))
            other[pos] ^= 1
            with self.assertRaisesRegex(DeviceError, "identifiers"):
                _ = plan.preview(current, "stock", original=self.save(bytes(other), "other"))
            other[fw.BASE : fw.END] = APPS["xbox-rumble-timing"]
            with self.assertRaisesRegex(DeviceError, "identifiers"):
                _ = plan.preview(current, "xbox", source_backup=self.save(bytes(other), "other"))

    def test_separate_source_after_stock_restore(self):
        current = self.save(snapshot("stock"))
        with self.assertRaisesRegex(DeviceError, "--source-backup"):
            _ = plan.preview(current, "xbox")
        donor = self.save(snapshot(), "donor")
        result = plan.preview(current, "xbox", source_backup=donor)
        self.assertEqual(result["target_patches"], ["bt_xbox"])
        _ = donor.write_bytes(snapshot("stock"))
        with self.assertRaisesRegex(DeviceError, "checksum"):
            _ = plan.preview(current, "xbox", source_backup=donor)

    def test_cli_rebuilds_combined_profile_from_separate_backup(self):
        current = self.save(snapshot("stock"))
        source = self.save(snapshot(), "source")
        profile = "xbox-rumble-timing"
        args = [
            "plan",
            "--profile",
            profile,
            "--current",
            str(current),
            "--source-backup",
            str(source),
        ]
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(args), 0)
        result = cast(dict[str, object], json.loads(out.getvalue()))
        self.assertEqual(result["profile"], profile)
        self.assertEqual(result["target_app_sha256"], fw.TARGETS[profile])
        self.assertEqual(fw.snapshot_info(source.read_bytes())["profile"], f"{profile} 1.09")

    def test_verify_both_inputs_even_when_unchanged(self):
        current = self.save(snapshot("stock"))
        original = self.save(snapshot("stock"), "original")
        original.with_name("SHA256SUMS").unlink()
        with self.assertRaisesRegex(DeviceError, "SHA256SUMS"):
            _ = plan.preview(current, "stock", original=original)
        digest = sha256(original.read_bytes()).hexdigest()
        result = plan.preview(current, "stock", original=original, original_sha256=digest)
        self.assertTrue(result["no_change"])
        with self.assertRaisesRegex(DeviceError, "checksum"):
            _ = plan.preview(current, "stock", original=original, original_sha256="0" * 64)
        _ = current.write_bytes(snapshot())
        with self.assertRaisesRegex(DeviceError, "checksum"):
            _ = plan.preview(current, "stock", original=original, original_sha256=digest)

    def test_cli_is_offline_and_never_exports_backup_data(self):
        current = self.save(snapshot())
        original = self.save(snapshot("stock"), "original")
        for command in (["plan", "--profile", "xbox"], ["restore", "--check", str(original)]):
            out = io.StringIO()
            with patch("u2cdo.cli.usb.controller") as usb, redirect_stdout(out):
                self.assertEqual(main([*command, "--current", str(current), "--diff"]), 0)
                usb.assert_not_called()
            report = cast(dict[str, object], json.loads(out.getvalue()))
            self.assertTrue(report["offline"])
            self.assertTrue(report["changes"])
            self.assertEqual(report["original_checked"], command[0] == "restore")
            self.assertNotIn("unit01", out.getvalue())
            self.assertNotIn(str(self.root), out.getvalue())
        self.assertEqual(current.read_bytes(), snapshot())
        self.assertEqual(original.read_bytes(), snapshot("stock"))
        self.assertEqual(len(list(self.root.rglob("*.bin"))), 2)

    def test_restore_requires_check_and_current(self):
        for args in ([], ["--current", "a"], ["--check", "a"], ["--current", "a", "--flash"]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                _ = main(["restore", *args])

    def test_cli_simulation_keeps_backups_private_and_never_opens_usb(self):
        current = self.save(snapshot())
        original = self.save(snapshot("stock"), "original")
        for cmd, expected in (
            (["plan", "--profile", "xbox", "--simulate"], "verified"),
            (["restore", "--check", str(original), "--simulate", "after:write:10"], "interrupted"),
        ):
            stream = io.StringIO()
            with (
                patch("u2cdo.cli.usb.controller") as usb,
                patch("u2cdo.usb.interface") as interface,
                redirect_stdout(stream),
            ):
                self.assertEqual(main([*cmd, "--current", str(current)]), 0)
                usb.assert_not_called()
                interface.assert_not_called()
            result = cast(dict[str, dict[str, object]], json.loads(stream.getvalue()))["simulation"]
            self.assertEqual(result["outcome"], expected)
            self.assertTrue(result["protected_memory_unchanged"])
            if expected == "interrupted":
                self.assertEqual(result["bootloader_requests"], 1703)
                self.assertEqual(result["recovery_requests"], 5012)
                self.assertEqual(result["write_blocks"], 10)
                self.assertFalse(result["restart_sent"])
                self.assertEqual(result["recovery"], "stock-verified")
            self.assertNotIn("unit01", stream.getvalue())
            self.assertNotIn(str(self.root), stream.getvalue())
        self.assertEqual(current.read_bytes(), snapshot())
        self.assertEqual(original.read_bytes(), snapshot("stock"))
        self.assertEqual(
            {path for path in self.root.rglob("*") if path.is_file()},
            {current, original, current.with_name("SHA256SUMS"), original.with_name("SHA256SUMS")},
        )

    def test_preflight_needs_full_reviewed_target_and_stock_original(self):
        current = self.save(snapshot())
        original = self.save(snapshot("stock"), "original")
        with (
            patch("u2cdo.recovery.data_dir", return_value=self.root),
            patch("u2cdo.usb.interface") as usb,
        ):
            for digest in ("", fw.TARGETS["xbox"][:12], fw.TARGETS["stock"]):
                with self.assertRaisesRegex(DeviceError, "Target hash mismatch"):
                    _ = recovery.preflight(current, original, "xbox", digest)
            with self.assertRaisesRegex(DeviceError, "stock 1.09"):
                _ = recovery.preflight(current, current, "stock", fw.TARGETS["stock"])
            for cut in ("before:erase:1", "after:restart:1", "complete"):
                with self.assertRaisesRegex(DeviceError, "interruption"):
                    _ = recovery.preflight(
                        current, original, "stock", fw.TARGETS["stock"], interrupt=cut
                    )
            for profile in APPS:
                result = recovery.preflight(current, original, profile, fw.TARGETS[profile].upper())
                changed = profile != "xbox-rumble-timing"
                self.assertEqual(result["erase_bytes"], 77824 if changed else 0)
                self.assertTrue(result["target_confirmed"])
                self.assertFalse(result["hardware_checked"])
                self.assertEqual(result["stock_app_sha256"], fw.TARGETS["stock"])
                self.assertEqual(
                    cast(dict[str, object], result["simulation"])["restart_sent"], changed
                )
                restore = cast(dict[str, object], result["stock_restore"])
                self.assertEqual(restore["restart_sent"], profile != "stock")
                self.assertEqual(restore["verified_bytes"], 0 if profile == "stock" else 77824)
                self.assertTrue(restore["protected_memory_unchanged"])
            usb.assert_not_called()
        self.assertFalse((self.root / "recovery").exists())

    def test_separate_cli_recovery_checks_reconstructed_interruption(self):
        current = self.save(snapshot())
        original = self.save(snapshot("stock"), "original")
        args = ["--current", str(current), "--original", str(original)]
        output = io.StringIO()
        with (
            patch("u2cdo.recovery.data_dir", return_value=self.root),
            patch("u2cdo.usb.interface") as usb,
        ):
            with redirect_stdout(output):
                self.assertEqual(
                    main(
                        [
                            "preflight",
                            *args,
                            "--profile",
                            "xbox",
                            "--confirm-target",
                            fw.TARGETS["xbox"],
                            "--interrupt",
                            "after:write:10",
                        ]
                    ),
                    0,
                )
            interrupted = cast(dict[str, dict[str, object]], json.loads(output.getvalue()))
            self.assertNotIn("stock_restore", interrupted)
            sim = interrupted["simulation"]
            record = Path(str(sim["recovery_record"]))
            self.assertEqual(sim["bootloader_requests"], 1703)
            self.assertFalse(sim["restart_sent"])
            self.assertNotIn(b"unit01", record.read_bytes())
            self.assertNotIn(str(current), record.read_text())
            self.assertLess(record.stat().st_size, 1024)
            if os.name == "posix":
                self.assertEqual(record.stat().st_mode & 0o777, 0o600)
            recovered = io.StringIO()
            with redirect_stdout(recovered):
                self.assertEqual(main(["recover", "--check", str(record), *args]), 0)
            result = cast(dict[str, object], json.loads(recovered.getvalue()))
            self.assertTrue(result["offline"])
            self.assertEqual(result["stock_app_sha256"], fw.TARGETS["stock"])
            self.assertEqual(result["recovery_requests"], 5012)
            self.assertEqual(result["recovery_erase_sectors"], 19)
            self.assertEqual(result["recovery"], "stock-verified")
            usb.assert_not_called()
        self.assertEqual(current.read_bytes(), snapshot())
        self.assertEqual(original.read_bytes(), snapshot("stock"))

    def test_recovery_rejects_changed_backups_and_damaged_or_inconsistent_records(self):
        current = self.save(snapshot())
        original = self.save(snapshot("stock"), "original")
        with patch("u2cdo.recovery.data_dir", return_value=self.root):
            result = recovery.preflight(
                current, original, "stock", fw.TARGETS["stock"], interrupt="after:erase:3"
            )
        record = Path(str(cast(dict[str, object], result["simulation"])["recovery_record"]))
        for source in (current, original):
            altered = bytearray(source.read_bytes())
            altered[-1] ^= 1
            replacement = self.save(bytes(altered), "changed")
            with self.assertRaisesRegex(DeviceError, "does not match"):
                _ = recovery.check(
                    record,
                    replacement if source == current else current,
                    replacement if source == original else original,
                )
        other = bytearray(original.read_bytes())
        other[0x76005] ^= 1
        with self.assertRaisesRegex(DeviceError, "controller identifiers"):
            _ = recovery.check(record, current, self.save(bytes(other), "other"))
        pending = bytearray(current.read_bytes())
        pending[fw.RECORD + 0x18] = 1
        with self.assertRaisesRegex(DeviceError, "pending"):
            _ = recovery.check(record, self.save(bytes(pending), "pending"), original)
        encoded = record.read_bytes()
        for invalid in (b"", encoded[:-10], encoded + b"x", b"x" * 4097):
            _ = record.write_bytes(invalid)
            with self.assertRaises(DeviceError):
                _ = recovery.check(record, current, original)
        body = encoded.splitlines()[1].replace(b"after:erase:3", b"after:erase:4")
        _ = record.write_bytes(sha256(body).hexdigest().encode() + b"\n" + body + b"\n")
        with self.assertRaisesRegex(DeviceError, "does not match"):
            _ = recovery.check(record, current, original)

    def test_recovery_skips_a_second_erase_only_when_fully_blank(self):
        current = self.save(snapshot())
        original = self.save(snapshot("stock"), "original")
        with patch("u2cdo.recovery.data_dir", return_value=self.root):
            for sector, erased in ((18, 19), (19, 0)):
                result = recovery.preflight(
                    current, original, "xbox", fw.TARGETS["xbox"], interrupt=f"after:erase:{sector}"
                )
                sim = cast(dict[str, object], result["simulation"])
                checked = recovery.check(Path(str(sim["recovery_record"])), current, original)
                self.assertEqual(checked["recovery_erase_sectors"], erased)
                self.assertEqual(checked["stock_app_sha256"], fw.TARGETS["stock"])
                self.assertTrue(checked["restart_sent"])

    def test_stock_already_restored_needs_no_rewrite_on_recovery(self):
        current = self.save(snapshot())
        original = self.save(snapshot("stock"), "original")
        with patch("u2cdo.recovery.data_dir", return_value=self.root):
            result = recovery.preflight(
                current, original, "stock", fw.TARGETS["stock"], interrupt="before:restart:1"
            )
        sim = cast(dict[str, object], result["simulation"])
        checked = recovery.check(Path(str(sim["recovery_record"])), current, original)
        self.assertFalse(checked["restart_sent"])
        self.assertEqual(checked["recovery_requests"], 0)
