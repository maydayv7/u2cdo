import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from pathlib import Path
from typing import cast, override
from unittest.mock import Mock, patch

from tests.test_plan import APPS, STOCK, PlanFixture, snapshot
from u2cdo import DeviceError, _tc32, flash, patches, plan, recovery, simulation
from u2cdo import firmware as fw
from u2cdo.cli import main

# These hashes cover the synthetic application used by PlanFixture
EXPECTED = {
    "paddles": "3d9465d73f9b5dafd8a22dce3c59809448a0a81005ab4e46ceeb706c9ab0491d",
    "paddles-rumble": "c657b97c3c63a214d26de1d706be6518863f589b97d36e393f6befd0fe4bdc60",
}


class PaddleHashTests(unittest.TestCase):
    def test_release_images_stay_out_of_usb_targets(self):
        self.assertEqual(fw.PADDLE_HASHES.keys(), EXPECTED.keys())
        self.assertTrue(set(fw.PADDLE_HASHES.values()).issubset(fw.PROFILES))
        self.assertTrue(fw.PADDLE_HASHES.keys().isdisjoint(fw.TARGETS))
        self.assertTrue(set(fw.PADDLE_HASHES.values()).isdisjoint(fw.TARGETS.values()))


class PaddleTests(PlanFixture):
    @override
    def setUp(self) -> None:
        super().setUp()
        profiles = {
            digest: fw.PROFILES[fw.PADDLE_HASHES[name]] for name, digest in EXPECTED.items()
        }
        self.enterContext(patch.dict(fw.PROFILES, profiles))
        self.enterContext(patch.dict(fw.PADDLE_HASHES, EXPECTED))

    def test_layout_uses_stock_and_only_changes_bluetooth_slots(self):
        for profile, digest in EXPECTED.items():
            with self.subTest(profile=profile):
                app = plan.build(STOCK, STOCK, profile)
                self.assertEqual(sha256(app).hexdigest(), digest)
                self.assertEqual(app, plan.build(STOCK, APPS["xbox-rumble-timing"], profile))
                self.assertEqual(len(app), fw.END - fw.BASE)
                self.assertEqual(app[fw.PAYLOAD_SIZE :], fw.PADDING)
                self.assertEqual(fw.identify(app), fw.PROFILES[digest])
                self.assertNotIn(digest, fw.TARGETS.values())
                for address, length in plan.differences(STOCK, app):
                    slots = (*patches.XBOX_REGIONS, (0x18390, 0x18400))
                    self.assertTrue(any(lo <= address < address + length <= hi for lo, hi in slots))

    def test_installed_profiles_can_restore_stock_and_recover_an_interruption(self):
        saved = snapshot("stock")
        original = self.save(saved, "original")
        for profile, digest in EXPECTED.items():
            with self.subTest(profile=profile):
                app = plan.build(STOCK, STOCK, profile)
                data = saved[: fw.BASE] + app + saved[fw.END :]
                current = self.save(data)
                info = fw.snapshot_info(data)
                self.assertEqual(info["profile"], f"{profile} 1.09")
                self.assertEqual(info["patches"], list(fw.PROFILES[digest]))
                prepared = recovery.reviewed(
                    current, original, "stock", fw.TARGETS["stock"], None, None
                )
                self.assertEqual(prepared.target, STOCK)
                self.assertTrue(prepared.details["pairing_may_change"])
                self.assertFalse(prepared.details["offline_only"])
                same = plan.preview(current, profile)
                self.assertTrue(same["no_change"])
                self.assertFalse(same["pairing_may_change"])
                result = plan.preview(
                    current, "stock", original=original, simulate="after:erase:19"
                )
                self.assertEqual(
                    cast(dict[str, object], result["simulation"])["recovery"], "stock-verified"
                )
                with self.assertRaisesRegex(DeviceError, "--source-backup"):
                    _ = plan.prepare(current, "xbox")
                with self.assertRaisesRegex(DeviceError, "stock 1.09"):
                    _ = plan.prepare(current, "stock", original=current)

    def test_modified_paddle_backup_is_not_a_recognized_application(self):
        for profile in EXPECTED:
            app = plan.build(STOCK, STOCK, profile)
            for offset in (0, 0xB908 - fw.BASE, fw.PAYLOAD_SIZE, len(app) - 1):
                image = bytearray(snapshot("stock"))
                image[fw.BASE : fw.END] = app
                image[fw.BASE + offset] ^= 1
                self.assertIsNone(fw.snapshot_info(bytes(image))["patches"])
                with self.assertRaisesRegex(DeviceError, "recognized"):
                    _ = plan.prepare(self.save(bytes(image)), "stock")

    def test_gatt_fields_and_callback_selection(self):
        quiet = patches.build_paddles(STOCK, "paddles")
        rumble = patches.build_paddles(STOCK, "paddles-rumble")
        pos = 0x18390 - fw.BASE
        self.assertEqual(quiet[:pos], rumble[:pos])
        self.assertEqual(quiet[pos : pos + 112], bytes.fromhex("00a07007").ljust(112, b"\0"))
        self.assertEqual(rumble[pos : pos + 112], _tc32.BOUNDED_RUMBLE.ljust(112, b"\0"))

        def read(addr: int, size: int) -> bytes:
            return quiet[addr - fw.BASE : addr - fw.BASE + size]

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
        for name, size in (("INPUT", 461), ("REPORT_MAP", 284), ("BOUNDED_RUMBLE", 113)):
            with (
                patch.object(_tc32, name, bytes(size)),
                self.assertRaisesRegex(DeviceError, "component"),
            ):
                _ = patches.build_paddles(STOCK, "paddles-rumble")
        with self.assertRaisesRegex(DeviceError, "stock 1.09"):
            _ = patches.build_paddles(APPS["xbox"], "paddles")
        current = self.save(snapshot())
        with self.assertRaisesRegex(DeviceError, "--source-backup"):
            _ = plan.preview(current, "paddles", source_backup=current)
        with self.assertRaisesRegex(DeviceError, "Target hash mismatch"):
            _ = recovery.preflight(
                current,
                self.save(snapshot("stock"), "stock"),
                "paddles",
                EXPECTED["paddles-rumble"],
            )

    def test_same_size_component_damage_blocks_planning_and_simulation(self):
        current = self.save(snapshot())
        for name in ("INPUT", "REPORT_MAP", "BOUNDED_RUMBLE"):
            data = cast(bytes, getattr(_tc32, name))
            damaged = bytes([data[0] ^ 1]) + data[1:]
            with (
                self.subTest(component=name),
                patch.object(_tc32, name, damaged),
                patch("u2cdo.simulation.simulate") as simulate,
                self.assertRaisesRegex(DeviceError, "target hash"),
            ):
                _ = plan.preview(current, "paddles-rumble", simulate="complete")
            simulate.assert_not_called()

    def test_cli_simulation_never_opens_usb_or_exports_an_image(self):
        current = self.save(snapshot("stock"))
        for profile, digest in EXPECTED.items():
            out = io.StringIO()
            with patch("u2cdo.usb.connection") as usb, redirect_stdout(out):
                self.assertEqual(
                    main(["plan", "--profile", profile, "--current", str(current), "--simulate"]), 0
                )
                usb.assert_not_called()
            info = cast(dict[str, object], json.loads(out.getvalue()))
            self.assertTrue(info["offline_only"])
            self.assertTrue(info["pairing_may_change"])
            self.assertEqual(info["stock_source"], "bank_b")
            self.assertEqual(info["target_app_sha256"], digest)
            result = cast(dict[str, object], info["simulation"])
            self.assertEqual(result["outcome"], "verified")
            self.assertEqual(result["verified_bytes"], 77824)
            self.assertTrue(result["protected_memory_unchanged"])
            self.assertNotIn("unit01", out.getvalue())
        self.assertEqual(list(self.root.rglob("*.bin")), [current])
        self.assertEqual(current.read_bytes(), snapshot("stock"))

    def test_preflight_rehearses_return_from_both_paddle_profiles(self):
        current = self.save(snapshot("stock"))
        older = bytearray(snapshot("stock"))
        older[-1] ^= 1
        original = self.save(bytes(older), "original")
        with patch("u2cdo.usb.connection") as usb, patch("u2cdo.recovery.data_dir") as data_dir:
            for profile, digest in EXPECTED.items():
                with self.subTest(profile=profile):
                    result = recovery.preflight(current, original, profile, digest)
                    self.assertTrue(result["offline_only"])
                    self.assertEqual(result["stock_app_sha256"], fw.TARGETS["stock"])
                    for phase in ("simulation", "stock_restore"):
                        report = cast(dict[str, object], result[phase])
                        self.assertEqual(report["outcome"], "verified")
                        self.assertEqual(report["blank_checked_bytes"], 77824)
                        self.assertEqual(report["verified_bytes"], 77824)
                        self.assertTrue(report["protected_memory_unchanged"])
            usb.assert_not_called()
            data_dir.assert_not_called()
        self.assertEqual(current.read_bytes(), snapshot("stock"))
        self.assertEqual(original.read_bytes(), bytes(older))

    def test_recovery_reconstructs_each_interrupted_profile(self):
        saved = bytearray(snapshot())
        saved[fw.BANK_B] ^= 1
        current = self.save(bytes(saved))
        original = self.save(snapshot("stock"), "original")
        with patch("u2cdo.recovery.data_dir", return_value=self.root):
            for profile, digest in EXPECTED.items():
                planned = recovery.preflight(
                    current, original, profile, digest, interrupt="after:write:1625"
                )
                sim = cast(dict[str, object], planned["simulation"])
                record = Path(str(sim["recovery_record"]))
                result = recovery.check(record, current, original)
                self.assertEqual(result["recovery"], "stock-verified")
                self.assertEqual(result["stock_app_sha256"], fw.TARGETS["stock"])
                self.assertTrue(result["protected_memory_unchanged"])
                with self.assertRaises(DeviceError):
                    _ = recovery.pending(record, plan.prepare(current, "stock", original=original))

    def test_modified_experiment_rejected_before_simulated_erase(self):
        data = snapshot()
        target = patches.build_paddles(STOCK, "paddles")
        for addr in (0x6000, 0xB908, 0x177A0, 0x18274, 0x18390, 0x18400):
            altered = bytearray(target)
            altered[addr - fw.BASE] ^= 1
            device = simulation.Simulator(data)
            with self.assertRaisesRegex(DeviceError, "Invalid simulated target"):
                _ = device.install(data, bytes(altered), stock=STOCK)
            self.assertEqual(device.memory, data)
            self.assertEqual(device.completed, 0)

    def test_flash_refuses_both_profiles_before_connecting(self):
        current = self.save(snapshot("stock"))
        with patch("u2cdo.usb.connection") as connect:
            for profile, digest in EXPECTED.items():
                args = [
                    "flash",
                    "--profile",
                    profile,
                    "--confirm-target",
                    digest,
                    "--current",
                    str(current),
                    "--original",
                    str(current),
                ]
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    _ = main(args)
                with self.assertRaisesRegex(DeviceError, "unavailable for USB"):
                    _ = flash.flash(current, current, profile, digest, Mock())
            connect.assert_not_called()
