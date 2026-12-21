import unittest
from hashlib import sha256
from typing import override
from unittest.mock import patch

from u2cdo import DeviceError
from u2cdo import firmware as fw
from u2cdo.boot_sim import replay
from u2cdo.simulation import STEPS, Simulator, rehearse

PAYLOAD = bytes(range(256)) * (fw.PAYLOAD_SIZE // 256)
STOCK = PAYLOAD + fw.PADDING
TARGET = b"T" * fw.PAYLOAD_SIZE + fw.PADDING
INITIAL = b"I" * (fw.END - fw.BASE)


def snapshot(application: bytes) -> bytes:
    memory = bytearray(bytes(range(256)) * (fw.FLASH_SIZE // 256))
    memory[fw.BASE : fw.END] = application
    memory[fw.RECORD : fw.RECORD + 52] = bytes(52)
    memory[fw.RECORD + 12] = 109
    return bytes(memory)


SAVED = snapshot(INITIAL)
RESTORED = snapshot(STOCK)
UPDATED = snapshot(TARGET)


class SimulationTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        _ = self.enterContext(patch.object(fw, "STOCK", sha256(PAYLOAD).hexdigest()))
        self.enterContext(
            patch.dict(
                fw.TARGETS,
                {"stock": sha256(STOCK).hexdigest(), "custom": sha256(TARGET).hexdigest()},
            )
        )
        self.enterContext(
            patch.dict(
                fw.PROFILES,
                {
                    sha256(INITIAL).hexdigest(): ("fixture",),
                    sha256(TARGET).hexdigest(): ("another-fixture",),
                },
            )
        )

    def test_complete_and_unchanged(self):
        device = Simulator(SAVED)
        self.assertIsNone(device.install(SAVED, TARGET))
        self.assertEqual(bytes(device.memory), UPDATED)
        self.assertTrue(device.restarted)
        report = rehearse(SAVED, TARGET, STOCK, "complete")
        self.assertEqual(report["bootloader_requests"], 5012)
        self.assertEqual(report["recovery_requests"], 0)
        self.assertEqual(report["erase_sectors"], 19)
        self.assertEqual(report["write_blocks"], 1626)
        self.assertEqual(report["verified_bytes"], 77824)
        self.assertEqual(report["outcome"], "verified")
        same = rehearse(UPDATED, TARGET, STOCK, "complete")
        self.assertEqual(same["outcome"], "unchanged")
        self.assertEqual(same["completed_steps"], 0)
        self.assertEqual(same["bootloader_requests"], 0)
        self.assertEqual(same["recovery_requests"], 0)
        self.assertFalse(same["restart_sent"])
        with self.assertRaisesRegex(DeviceError, "unchanged"):
            _ = rehearse(UPDATED, TARGET, STOCK, "before:erase:1")

    def test_layout_matches_controller(self):
        self.assertEqual(len(STEPS), 3338)
        position = 0
        for phase, size, block in (
            ("erase", 77824, 4096),
            ("write", 74752, 46),
            ("verify", 77824, 46),
        ):
            for index, offset in enumerate(range(0, size, block), 1):
                step = STEPS[position]
                self.assertEqual((step.phase, step.number), (phase, index))
                self.assertEqual((step.offset, step.end), (offset, min(offset + block, size)))
                position += 1
        self.assertEqual(STEPS[position].phase, "restart")
        self.assertEqual(position + 1, len(STEPS))

    def test_every_interruption_and_fresh_recovery(self):
        expected = bytearray(SAVED)
        for i, step in enumerate(STEPS):
            for side in ("before", "after"):
                cut = f"{side}:{step.phase}:{step.number}"
                if side == "after":
                    start, end = fw.BASE + step.offset, fw.BASE + step.end
                    if step.phase == "erase":
                        expected[start:end] = b"\xff" * 4096
                    elif step.phase == "write":
                        expected[start:end] = UPDATED[start:end]
                device = Simulator(SAVED)
                checkpoint = device.install(SAVED, TARGET, cut)
                if checkpoint is None:
                    self.fail(cut)
                completed = i + (side == "after")
                self.assertEqual(checkpoint.completed, completed, cut)
                self.assertEqual(device.restarted, completed == len(STEPS), cut)
                self.assertTrue(device.memory == expected, cut)
                fresh = Simulator(bytes(device.memory))
                if completed in (0, len(STEPS)):
                    with self.assertRaisesRegex(DeviceError, "No interrupted"):
                        fresh.recover(SAVED, STOCK, checkpoint)
                else:
                    fresh.recover(SAVED, STOCK, checkpoint)
                    self.assertTrue(bytes(fresh.memory) == RESTORED, cut)
                    self.assertTrue(fresh.restarted, cut)

    def test_restart_acknowledgement_loss_never_retries(self):
        result = rehearse(SAVED, TARGET, STOCK, "after:restart:1")
        self.assertEqual(result["bootloader_requests"], 5012)
        self.assertEqual(result["recovery_requests"], 0)
        self.assertTrue(result["restart_sent"])
        self.assertEqual(result["recovery"], "restart-unconfirmed")
        self.assertEqual(result["outcome"], "interrupted")

    def test_recovery_does_not_rewrite_already_restored_stock(self):
        device = Simulator(SAVED)
        checkpoint = device.install(SAVED, STOCK, "before:restart:1")
        if checkpoint is None:
            self.fail("Expected interruption")
        fresh = Simulator(bytes(device.memory))
        fresh.recover(SAVED, STOCK, checkpoint)
        self.assertEqual(bytes(fresh.memory), RESTORED)
        self.assertEqual(fresh.completed, 0)
        self.assertFalse(fresh.restarted)

        result = rehearse(SAVED, STOCK, STOCK, "before:restart:1")
        self.assertEqual(result["bootloader_requests"], 5011)
        self.assertEqual(result["recovery_requests"], 0)

    def test_partial_erase_and_write_replay_from_interrupted_state(self):
        for cut, count, recovery, erases in (
            ("before:erase:1", 0, 0, 0),
            ("after:erase:7", 1, 5012, 19),
            ("after:erase:19", 1, 3319, 0),
            ("before:write:1", 1, 3319, 0),
            ("after:write:10", 1703, 5012, 19),
            ("before:verify:1692", 5010, 5012, 19),
        ):
            report = rehearse(SAVED, TARGET, STOCK, cut)
            self.assertEqual(report["bootloader_requests"], count, cut)
            self.assertEqual(report["recovery_requests"], recovery, cut)
            self.assertEqual(report["recovery_erase_sectors"], erases, cut)

    def test_replay_disagreement_blocks_recovery(self):
        device = replay(INITIAL, TARGET, 20)
        device.app[0] ^= 1
        with patch("u2cdo.simulation.replay", return_value=device) as run:
            with self.assertRaisesRegex(DeviceError, "disagrees"):
                _ = rehearse(SAVED, TARGET, STOCK, "after:write:1")
            run.assert_called_once()

    def test_bad_readback_blocks_restart_including_final_padding(self):
        for position in (0, fw.PAYLOAD_SIZE - 1, fw.END - fw.BASE - 1):
            device = Simulator(SAVED)
            bad = bytearray(TARGET)
            bad[position] ^= 1
            corrupted = bytes(bad)

            def damaged(start: int, end: int, data: bytes = corrupted) -> bytes:
                return data[start:end]

            with (
                patch.object(device, "readback", side_effect=damaged),
                self.assertRaisesRegex(DeviceError, "readback"),
            ):
                _ = device.install(SAVED, TARGET)
            self.assertFalse(device.restarted)
            self.assertLess(device.completed, len(STEPS))

    def test_recovery_rejects_swaps_stale_checkpoint_and_nonstock(self):
        device = Simulator(SAVED)
        checkpoint = device.install(SAVED, TARGET, "after:write:4")
        if checkpoint is None:
            self.fail("Expected interruption")
        state = bytes(device.memory)
        for offset in (0, fw.BASE, fw.END, fw.RECORD, fw.BANK_B, 0x76000):
            wrong = Simulator(state)
            wrong.memory[offset] ^= 1
            with self.assertRaises(DeviceError):
                wrong.recover(SAVED, STOCK, checkpoint)
            self.assertEqual(wrong.completed, 0)
        for saved, stock in ((UPDATED, STOCK), (SAVED, TARGET), (SAVED, STOCK[:-1])):
            wrong = Simulator(state)
            with self.assertRaises(DeviceError):
                wrong.recover(saved, stock, checkpoint)
            self.assertEqual(wrong.completed, 0)
        with self.assertRaises(DeviceError):
            Simulator(state, 0x301C).recover(SAVED, STOCK, checkpoint)

    def test_preflight_refuses_unknown_device_and_invalid_images(self):
        for identity in (0x301C, 0, None):
            device = Simulator(SAVED, identity)
            with self.assertRaisesRegex(DeviceError, "identity"):
                _ = device.install(SAVED, TARGET)
            self.assertEqual(bytes(device.memory), SAVED)
        for offset in (0, fw.BASE, fw.RECORD + 12, fw.RECORD + 24, fw.RECORD + 32, 0x76000):
            device = Simulator(SAVED)
            device.memory[offset] ^= 1
            with self.assertRaises(DeviceError):
                _ = device.install(SAVED, TARGET)
            self.assertEqual(device.completed, 0)
        for invalid in (TARGET[:-1], TARGET + b"X", TARGET[:-1] + b"X", INITIAL):
            device = Simulator(SAVED)
            with self.assertRaises(DeviceError):
                _ = device.install(SAVED, invalid)
            self.assertEqual(bytes(device.memory), SAVED)

    def test_bad_interruption_is_rejected_before_erasing(self):
        for cut in ("", "write:1", "after:erase:20", "before:verify:0", "after:restart:2"):
            device = Simulator(SAVED)
            with self.assertRaises(DeviceError):
                _ = device.install(SAVED, TARGET, cut)
            self.assertEqual(bytes(device.memory), SAVED)
