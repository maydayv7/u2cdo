import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import final
from unittest.mock import Mock, patch

from u2cdo import DeviceError, backup, data_dir, firmware
from u2cdo.cli import main


@final
class BackupTests(unittest.TestCase):
    data = bytes(range(256)) * 2048
    sha = sha256(data).hexdigest()

    @cached_property
    def root(self) -> Path:
        return Path(self.enterContext(TemporaryDirectory()))

    @cached_property
    def file(self) -> Path:
        path = self.root / "controller-20260101-100000.bin"
        _ = path.write_bytes(self.data)
        return path

    @property
    def ledger(self) -> Path:
        return self.root / "SHA256SUMS"

    @cached_property
    def read(self) -> Mock:
        return Mock(return_value=self.data)

    @cached_property
    def reader(self) -> Mock:
        return Mock(read=self.read)

    def test_two_pass_save_and_reopen(self):
        result = backup.create(self.reader, root=self.root)
        self.assertEqual(self.read.call_count, 2)
        path = Path(result["backup"])
        self.assertEqual(backup.verify(path)["checksum"], "matched")
        self.assertEqual(path.read_bytes(), self.data)
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)

    def test_source_and_installed_cli_use_the_same_private_directory(self):
        checkout = self.root.resolve() / "checkout"
        module = checkout / "u2cdo" / "__init__.py"
        module.parent.mkdir(parents=True)
        module.touch()
        (checkout / "pyproject.toml").touch()
        home = self.root / "home"
        home.mkdir()
        env = dict.fromkeys(("LOCALAPPDATA", "HOME", "XDG_DATA_HOME"), str(home))
        with patch.dict(os.environ, env):
            with patch("u2cdo.__file__", str(module)), patch("pathlib.Path.cwd", return_value=home):
                path = Path(backup.create(self.reader)["backup"])
                self.assertEqual(path.parents[2], checkout / "store")
                self.assertEqual(backup.verified_bytes(path), self.data)
                if os.name == "posix":
                    self.assertEqual(path.parents[2].stat().st_mode & 0o777, 0o700)
            installed = self.root / "site-packages" / "u2cdo" / "__init__.py"
            with patch("u2cdo.__file__", str(installed)):
                with patch("pathlib.Path.cwd", return_value=module.parent):
                    self.assertEqual(data_dir(), path.parents[2])
                with patch("pathlib.Path.cwd", return_value=home), self.assertRaises(DeviceError):
                    _ = backup.create(self.reader)
        self.assertEqual(list(home.iterdir()), [])

    def test_portable_bundle_keeps_data_beside_the_launcher(self):
        bundle = self.root.resolve()
        (bundle / "u2cdo.cmd").touch()
        module = bundle / "runtime" / "u2cdo" / "__init__.py"
        with patch("u2cdo.__file__", str(module)):
            self.assertEqual(data_dir(), bundle / "store")

    @unittest.skipUnless(os.name == "posix", "requires symlinks")
    def test_redirected_private_directories_cannot_receive_backups(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        root = self.root / "store"
        for link in (root, root / "backups"):
            link.symlink_to(elsewhere, target_is_directory=True)
            with self.assertRaisesRegex(DeviceError, "link"):
                _ = backup.create(self.reader, root=root)
            link.unlink()
            root.mkdir(exist_ok=True)
        self.read.assert_not_called()
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_inconsistent_second_pass_or_interruption(self):
        for second in (self.data[:-1], self.data[::-1], OSError("unplugged")):
            self.read.side_effect = [self.data, second]
            with self.assertRaises((DeviceError, OSError)):
                _ = backup.create(self.reader, root=self.root)
            self.assertFalse(list((self.root / "backups").iterdir()))

    def test_disk_failure_does_not_publish_partial_backup(self):
        with patch("u2cdo.backup.os.fsync", side_effect=OSError), self.assertRaises(OSError):
            _ = backup.create(self.reader, root=self.root)
        self.assertFalse(list((self.root / "backups").iterdir()))

    def test_ledger_formats_and_explicit_digest(self):
        self.assertEqual(backup.verify(self.file, self.sha.upper())["profile"], "unknown")
        _ = self.ledger.write_text(f"\ufeff{self.sha}  {self.file.name}\n")
        self.assertEqual(backup.verify(self.file)["checksum"], "matched")
        _ = self.ledger.write_text(f"{self.sha} *{self.file.name}\n")
        self.assertEqual(backup.verify(self.file)["checksum"], "matched")
        _ = self.file.write_bytes(self.data[::-1])
        with self.assertRaises(DeviceError):
            _ = backup.verify(self.file)

    def test_missing_conflicting_and_foreign_checksums(self):
        for ledger in (
            None,
            "",
            "bad",
            f"{self.sha}  other.bin",
            f"{self.sha}  {self.file.name}\n{'a' * 64}  {self.file.name}",
        ):
            if ledger is not None:
                _ = self.ledger.write_text(ledger)
            with self.assertRaises(DeviceError):
                _ = backup.verify(self.file)

    def test_truncated_oversized_or_blank(self):
        for data in (self.data[:-1], self.data + b"x", bytes(len(self.data))):
            _ = self.file.write_bytes(data)
            with self.assertRaises(DeviceError):
                _ = backup.load(self.file)

    def test_offline_cli_does_not_probe_usb(self):
        with (
            patch("u2cdo.cli.usb.controller") as probe,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(main(["inspect", "--file", str(self.file)]), 0)
            self.assertEqual(
                main(["backup", "verify", str(self.file), "--sha256", self.sha, "--require-stock"]),
                1,
            )
            probe.assert_not_called()

    def test_profile_requires_entire_application(self):
        app = self.data[firmware.BASE : firmware.END]
        with patch.dict(firmware.PROFILES, {sha256(app).hexdigest(): firmware.XBOX}):
            self.assertEqual(firmware.identify(app), firmware.XBOX)
            self.assertIsNone(firmware.identify(app[:-1] + b"\x00"))
        with self.assertRaises(DeviceError):
            _ = firmware.identify(app[:-1])

    def test_paired_unit_and_older_backup(self):
        old = bytearray(self.data)
        old[0x76000:0x76003] = bytes.fromhex("ffffff")
        old[0x76007:0x77000] = b"\xff" * (4096 - 7)
        new = bytearray(self.data)
        new[0x76000:0x76003] = bytes(3)
        new[0x76006] = 1
        self.assertTrue(backup.unit_matches(bytes(old), bytes(new)))
        new[0x76003] ^= 1
        self.assertFalse(backup.unit_matches(bytes(old), bytes(new)))
        self.assertFalse(backup.unit_matches(bytes(len(old)), bytes(len(old))))

    def test_against_checks_both_ledgers_and_unit(self):
        saved = Path(backup.create(self.reader, root=self.root)["backup"])
        info = backup.verify(self.file, self.sha, saved)
        self.assertEqual(info.get("unit_check"), "consistent")
        other = bytearray(self.data)
        other[10] ^= 1
        _ = saved.write_bytes(other)
        with self.assertRaisesRegex(DeviceError, "checksum"):
            _ = backup.verify(self.file, self.sha, saved)
        _ = saved.with_name("SHA256SUMS").write_text(f"{sha256(other).hexdigest()}  {saved.name}\n")
        with self.assertRaisesRegex(DeviceError, "identifiers"):
            _ = backup.verify(self.file, self.sha, saved)

    def test_record_does_not_override_hash(self):
        record = bytearray(52)
        record[12] = 109
        record[32] = 10
        info = firmware.describe(self.data[firmware.BASE : firmware.END], bytes(record))
        self.assertTrue(info["pending_update"])
        self.assertEqual(info["record_version"], "1.09")
        self.assertIsNone(info["patches"])
