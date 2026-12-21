import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from typing import cast
from unittest.mock import patch

from tests.test_plan import STOCK, PlanFixture, snapshot
from u2cdo import DeviceError, _tc32, boot_reports, patches, plan, recovery, simulation
from u2cdo import firmware as fw
from u2cdo.cli import main


class TuningTests(PlanFixture):
    def test_list_profiles_offline(self):
        output = io.StringIO()
        with patch("u2cdo.usb.controller") as controller, redirect_stdout(output):
            self.assertEqual(main(["patches"]), 0)
        controller.assert_not_called()
        listed = cast(dict[str, object], json.loads(output.getvalue()))
        self.assertEqual(listed["profile"], "custom")
        self.assertEqual(
            listed["patches"], ["bt_elite", "independent_paddles", "bt_rumble", *fw.FEATURES]
        )
        self.assertEqual(len(fw.FEATURES), 7)

    def test_stick_threshold_flags_and_unchanged_timing(self):
        target = plan.build(STOCK, "custom")
        for address in (0xB1F2, 0xB208, 0xB220, 0xB238):
            self.assertEqual(target[address - fw.BASE], 14)
        self.assertEqual(target[-16:], b"\x01" * 3 + b"\xff" * 13)
        for address in (0xA0DE, 0x9964, 0xD288):
            i = address - fw.BASE
            self.assertEqual(target[i : i + 8], STOCK[i : i + 8])
        self.assertEqual(fw.identify(target), fw.CUSTOM)

    def test_reject_overlaps_bad_base_and_changed_code(self):
        target = plan.build(STOCK, "custom")
        with self.assertRaisesRegex(DeviceError, "stock 1.09"):
            _ = patches.assemble(target)
        for position in (fw.BASE - 1, 0x18401, fw.END):
            edits = patches.changes() | {position: b"x"}
            with (
                patch.object(patches, "changes", return_value=edits),
                self.assertRaisesRegex(DeviceError, "component"),
            ):
                _ = patches.assemble(STOCK)
        with (
            patch.object(_tc32, "RINGTAIL", b"x"),
            self.assertRaisesRegex(DeviceError, "target hash"),
        ):
            _ = plan.build(STOCK, "custom")
        with self.assertRaisesRegex(DeviceError, "Invalid simulated"):
            _ = simulation.simulate(snapshot(), target[:-1] + b"x", "complete")

    def test_sparse_extension_and_recovery(self):
        target = plan.build(STOCK, "custom")
        spans = list(boot_reports.write_ranges(target))
        self.assertEqual(len(spans), 1692)
        self.assertEqual(spans[1625][1], fw.PAYLOAD_SIZE)
        self.assertEqual(spans[1626][0], fw.PAYLOAD_SIZE)
        self.assertEqual(spans[-1][1], len(target))
        self.assertLess(spans[-2][1], spans[-1][0])
        for start, end in spans[1626:]:
            report = boot_reports.write_block(start, target[start:end])
            self.assertEqual(int.from_bytes(report[9:13], "little"), fw.PAYLOAD_SIZE)
            self.assertEqual(int.from_bytes(report[13:17], "little"), fw.BASE + start)
        for cut in ("after:write:1627", "before:restart:1"):
            result = simulation.rehearse(snapshot(), target, STOCK, cut)
            self.assertEqual(result["recovery"], "stock-verified")
            self.assertTrue(result["protected_memory_unchanged"])

    def test_replay_last_extension_write_across_runs(self):
        current = self.save(snapshot())
        original = self.save(snapshot("stock"), "original")
        with patch("u2cdo.recovery.data_dir", return_value=self.root):
            _ = recovery.preflight(
                current, original, "custom", fw.TARGETS["custom"], interrupt="after:write:1692"
            )
        record = next(self.root.glob("recovery/*/simulation.record"))
        result = recovery.check(Path(record), current, original)
        self.assertEqual(result["recovery"], "stock-verified")
        self.assertTrue(result["restart_sent"])
