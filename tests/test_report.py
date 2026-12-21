import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import patch

from u2cdo import DeviceError
from u2cdo.cli import main
from u2cdo.monitor import Timeline
from u2cdo.report import Row, Session, analyze, report


def session(**signals: object) -> Session:
    run = Session()
    run.add({"seconds": 0, "os": "Windows", "event": "start", "scenario": "baseline"})
    run.add({"seconds": 0, "event": "state", **signals})
    return run


def finish(run: Session) -> Row:
    run.add({"seconds": 20, "event": "stop", "changes": 3})
    return cast(list[Row], run.summary()["markers"])[0]


class ReportTests(unittest.TestCase):
    def test_rapid_reconnect_does_not_reuse_input_from_the_previous_link(self):
        run = session(ble="connected", xinput_slots=[0])
        run.add({"seconds": 1, "event": "activity", "source": "xinput"})
        for at, status in ((1.2, "disconnected"), (1.3, "connected"), (1.5, "disconnected")):
            run.add(
                {
                    "seconds": at,
                    "event": "state",
                    "ble": status,
                    "last_activity_s": {"xinput": 1},
                }
            )
        run.add({"seconds": 1.8, "event": "state", "ble": "connected"})
        run.add({"seconds": 2, "event": "activity", "source": "xinput"})
        run.add({"seconds": 2.1, "event": "state", "ble": "disconnected"})
        summary = run.summary()
        self.assertEqual(summary["ble_losses_with_recent_input"], 2)
        first, second, third = cast(list[Row], summary["losses"])
        self.assertEqual(first["recent_input_sources"], ["xinput"])
        self.assertEqual(second["recent_input_sources"], [])
        self.assertEqual(third["recent_input_sources"], ["xinput"])

    def test_battery_before_loss_is_bound_to_one_connection(self):
        run = session(ble="connected", xinput_slots=[0])
        run.add(
            {
                "event": "battery",
                "seconds": 1,
                "status": "available",
                "level": "low",
                "identity": "private",
            }
        )
        run.add({"event": "state", "seconds": 8, "ble": "disconnected"})
        run.add({"event": "state", "seconds": 9, "ble": "connected"})
        run.add({"event": "state", "seconds": 10, "ble": "disconnected"})
        summary = run.summary()
        self.assertNotIn("private", json.dumps(summary))
        self.assertEqual(summary["battery_samples"], 1)
        first, second = cast(list[Row], summary["losses"])
        self.assertEqual(
            first["battery"], {"percent": None, "level": "low", "charging": None, "sample_age_s": 7}
        )
        self.assertNotIn("battery", second)

    def test_unavailable_expired_or_invalid_battery_is_omitted(self):
        for status, when, percent in (
            ("stale", 10, 10),
            ("available", 80, 50),
            ("available", 10, 101),
        ):
            run = session(ble="connected")
            run.add({"event": "battery", "seconds": 1, "status": "available", "percent": 70})
            run.add(
                {
                    "event": "battery",
                    "seconds": 2,
                    "status": status,
                    "percent": percent,
                    "level": "private",
                    "charging": "private",
                }
            )
            run.add({"event": "state", "seconds": when, "ble": "disconnected"})
            loss = cast(list[Row], run.summary()["losses"])[0]
            self.assertNotIn("battery", loss)

    def test_recent_input_survives_log_throttling_and_a_fast_reconnect(self):
        stream = io.StringIO()
        with redirect_stdout(io.StringIO()):
            timeline = Timeline(stream, 100)
            timeline.emit("start", 100, scenario="baseline")
            timeline.update(100, {"ble": "connected", "xinput_slots": [0]})
            timeline.update(101, {}, {"xinput": 1})
            timeline.update(101.8, {}, {"xinput": 1})
            timeline.update(104.5, {"ble": "disconnected", "xinput_slots": []})
            timeline.update(104.6, {"ble": "connected", "xinput_slots": [0]})
            timeline.update(105, {}, {"xinput": 1})
            timeline.report(110, "stop")
        run = Session()
        for line in stream.getvalue().splitlines():
            run.add(cast(Row, json.loads(line)))
        summary = run.summary()
        self.assertEqual(summary["ble_losses_with_recent_input"], 1)
        for loss in cast(list[Row], summary["losses"]):
            self.assertEqual(loss["seconds_since_input"], 2.7)
            self.assertEqual(loss["recent_input_sources"], ["xinput"])
            self.assertFalse(loss["observation_gap"])

    def test_idle_loss_gap_and_unrelated_activity_are_distinct(self):
        run = session(ble="connected", xinput_slots=[0], generic="present")
        run.add({"seconds": 10, "event": "activity", "source": "xinput"})
        run.add({"seconds": 11, "event": "observation_gap", "length_s": 0.6})
        run.add({"seconds": 12, "event": "state", "ble": "disconnected", "generic": "lost"})
        run.add({"seconds": 15, "event": "state", "ble": "connected"})
        run.add({"seconds": 110, "event": "state", "ble": "disconnected"})
        run.add({"seconds": 111, "event": "activity", "source": "hid"})
        summary = run.summary()
        self.assertEqual(summary["observed_ble_losses"], 2)
        self.assertEqual(summary["ble_losses_with_recent_input"], 0)
        first, generic, second = cast(list[Row], summary["losses"])
        self.assertTrue(first["observation_gap"])
        self.assertEqual(first["recent_input_sources"], ["xinput"])
        self.assertIsNone(generic["seconds_since_input"])
        self.assertEqual(second["seconds_since_input"], 100)
        self.assertEqual(second["recent_input_sources"], [])
        self.assertFalse(second["observation_gap"])

    def test_logs_correlate_ble_and_slot_loss_and_recovery(self):
        stream = io.StringIO()
        with redirect_stdout(io.StringIO()):
            timeline = Timeline(stream, 100)
            timeline.emit("start", 100, os="Windows", scenario="baseline", private="secret-id")
            timeline.update(100, {"ble": "connected", "xinput_slots": [0]})
            timeline.update(101, {}, {"xinput": 1})
            timeline.update(104, {"ble": "disconnected"})
            timeline.update(104.5, {"xinput_slots": []})
            timeline.report(105, "marker")
            timeline.update(108, {"ble": "connected"})
            timeline.update(109, {"xinput_slots": [1]})
            timeline.report(115, "stop")
        with TemporaryDirectory() as tmp, patch("u2cdo.report.data_dir", return_value=Path(tmp)):
            with self.assertRaisesRegex(DeviceError, "No local"):
                _ = report([])
            logs = Path(tmp) / "logs"
            logs.mkdir()
            log = logs / "secret-path.jsonl"
            _ = log.write_text(stream.getvalue())
            out = io.StringIO()
            with patch("u2cdo.usb.interface") as usb, redirect_stdout(out):
                self.assertEqual(main(["report"]), 0)
                usb.assert_not_called()
            self.assertNotIn("secret", out.getvalue())
            result = cast(Row, json.loads(out.getvalue()))
            self.assertEqual(result["observed_ble_losses"], 1)
            self.assertEqual(result["activity_sources"], ["xinput"])
            self.assertEqual(result["input_changes"], 1)
            self.assertEqual(cast(list[Row], result["markers"])[0]["finding"], "bluetooth-loss")
            losses = cast(list[Row], result["losses"])
            self.assertEqual([loss["duration_s"] for loss in losses], [4, 4.5])
            self.assertEqual(report([log, log]), [result, result])
            with self.assertRaisesRegex(DeviceError, "Only 1"):
                _ = report([], 2)
            second = logs / "z-second.jsonl"
            _ = second.write_text(stream.getvalue().replace("baseline", "no-rumble"))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["report", "--last", "2"]), 0)
            comparison = cast(list[Row], json.loads(out.getvalue()))
            self.assertEqual([r["scenario"] for r in comparison], ["baseline", "no-rumble"])
            for files, count in (([], 0), ([log], 1)):
                with self.assertRaises(DeviceError):
                    _ = report(files, count)

    def test_input_disappears_or_changes_slots_while_link_stays_up(self):
        for key, before, after in (
            ("xinput_slots", [0], []),
            ("xinput_slots", [0], [2]),
            ("generic", "present", "lost"),
            ("input", "present", "absent"),
        ):
            run = session(ble="connected", **{key: before})
            run.add({"seconds": 4, "event": "state", key: after})
            run.add({"seconds": 5, "event": "marker", "changes": 0})
            self.assertEqual(finish(run)["finding"], "input-device-loss-or-slot-change")
            self.assertEqual(run.summary()["observed_ble_losses"], 0)

    def test_wired_marker_ignores_unrelated_bluetooth_state(self):
        run = session(ble="connected", input="present")
        run.scenario = "usb"
        run.add({"seconds": 8, "event": "activity", "source": "evdev"})
        run.add({"seconds": 9, "event": "state", "ble": "disconnected"})
        run.add({"seconds": 10, "event": "marker", "changes": 1})
        self.assertEqual(finish(run)["finding"], "input-stall-unconfirmed")
        self.assertEqual(run.summary()["ble_losses_with_recent_input"], 0)

    def test_markers_need_input_on_the_same_path_before_and_after(self):
        for after, expected in (
            ("hid", "input-active-around-marker"),
            ("xinput", "input-stall-unconfirmed"),
        ):
            run = session(ble="connected", generic="present", xinput_slots=[1])
            run.add({"seconds": 9, "event": "activity", "source": "hid"})
            run.add({"seconds": 10, "event": "marker", "changes": 1})
            run.add({"seconds": 11, "event": "activity", "source": after})
            self.assertEqual(finish(run)["finding"], expected)

    def test_missing_evidence_is_never_called_a_disconnect(self):
        for status, expected in (
            ("connected", "input-stall-unconfirmed"),
            ("unavailable", "link-unobserved"),
            ("ambiguous", "link-unobserved"),
        ):
            run = session(ble=status, input="present")
            run.add({"seconds": 10, "event": "marker", "changes": 0})
            self.assertEqual(finish(run)["finding"], expected)
            self.assertFalse(run.losses)
        run = session(ble="connected", xinput_slots=[0])
        run.add({"seconds": 9, "event": "state", "xinput_error": True, "xinput_slots": []})
        run.add({"seconds": 10, "event": "marker", "changes": 1})
        run.add({"seconds": 15, "event": "observation_gap", "length_s": 4})
        self.assertEqual(finish(run)["finding"], "observation-gap")
        self.assertFalse(run.losses)

    def test_partial_legacy_and_invalid_logs(self):
        with TemporaryDirectory() as tmp:
            log = Path(tmp) / "run.jsonl"
            start = '{"seconds":0,"event":"start","scenario":"usb","os":"Linux"}\n'
            heartbeat = '{"seconds":5,"event":"heartbeat","changes":1,"last_change_s":3}\n'
            _ = log.write_text(start + heartbeat + '{"seconds":')
            result = analyze(log)
            self.assertFalse(result["complete"])
            self.assertEqual(result["activity_sources"], ["input"])
            for line in (
                start,
                "not JSON\n",
                "[]",
                '{"seconds":-1,"event":"state"}',
                '{"seconds":4,"event":"state"}',
                '{"seconds":NaN,"event":"state"}',
            ):
                _ = log.write_text(start + heartbeat + line)
                with self.assertRaises(DeviceError):
                    _ = analyze(log)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["report", str(log)]), 1)
