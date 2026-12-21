"""Summarize local monitoring sessions without copying raw device details"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast, final

from . import DeviceError, data_dir
from .battery import MONITOR_INTERVAL, percentage
from .monitor import SCENARIOS

WINDOW = 3
SOURCES = ("evdev", "hid", "xinput")
SINGLE_SLOT = ([0], [1], [2], [3])
NEXT_CHECK = {
    "observation-gap": "Repeat with the monitor running continuously.",
    "bluetooth-loss": "Compare with the same game and vibration disabled.",
    "link-unobserved": "Use doctor to check Bluetooth visibility.",
    "input-device-loss-or-slot-change": "Check controller enumeration and virtual gamepads.",
    "insufficient-evidence": "Keep recording through recovery and check input visibility.",
    "input-active-around-marker": "Compare a native input tester with the game and toggle Steam Input separately.",
    "input-stall-unconfirmed": "Press buttons around the next marker and note the Home light.",
}
type Row = dict[str, object]


def seconds(value: object) -> float:
    if isinstance(value, (float, int)) and not isinstance(value, bool) and 0 <= value <= 1e12:
        return float(value)
    raise DeviceError("Invalid timestamp in monitor log.")


@dataclass
class Loss:
    source: str
    at: float
    recovered: float | None = None
    battery: Row | None = None
    connected_since: float | None = None

    def summary(self) -> Row:
        result: Row = {
            "source": self.source,
            "seconds": self.at,
            "recovered_s": self.recovered,
            "duration_s": None if self.recovered is None else round(self.recovered - self.at, 3),
        }
        if self.battery is not None:
            result["battery"] = self.battery
        return result


@final
class Session:
    def __init__(self):
        self.started = False
        self.complete = False
        self.os = "unknown"
        self.scenario = "unknown"
        self.end = 0.0
        self.changes = 0
        self.state: Row = {}
        self.losses: list[Loss] = []
        self.pending: dict[str, Loss] = {}
        self.markers: list[tuple[float, bool, bool]] = []
        self.gaps: list[tuple[float, float]] = []
        self.activity: dict[str, list[float]] = {}
        self.ble_seen = False
        self.connected_since: float | None = None
        self.battery_samples = 0
        self.battery_at = 0.0
        self.battery: Row | None = None

    def sample_battery(self, row: Row) -> None:
        self.battery_samples += 1
        self.battery = None
        if row.get("status") != "available" or self.state.get("ble") != "connected":
            return
        percent = percentage(row.get("percent"))
        level = row.get("level")
        if level not in ("empty", "critical", "low", "medium", "high", "full"):
            level = None
        if percent is None and level is None:
            return
        charging = row.get("charging")
        self.battery_at = self.end
        self.battery = {
            "percent": percent,
            "level": level,
            "charging": charging if isinstance(charging, bool) else None,
        }

    def transition(self, source: str, lost: bool, present: bool) -> None:
        if lost and source not in self.pending:
            loss = Loss(source, self.end)
            if source == "bluetooth":
                loss.connected_since = self.connected_since
                if self.battery is not None and self.scenario not in ("usb", "receiver"):
                    age = self.end - self.battery_at
                    if age <= 2 * MONITOR_INTERVAL:
                        loss.battery = {**self.battery, "sample_age_s": round(age, 3)}
            self.pending[source] = loss
            self.losses.append(loss)
        if present and source in self.pending:
            self.pending.pop(source).recovered = self.end

    def update(self, row: Row) -> None:
        for key, source, up, down in (
            ("ble", "bluetooth", "connected", ("disconnected",)),
            ("input", "evdev", "present", ("lost", "absent")),
            ("generic", "hid", "present", ("lost", "absent")),
        ):
            if key in row:
                value = row[key]
                self.transition(source, self.state.get(key) == up and value in down, value == up)
                if key == "ble":
                    if value != up:
                        self.battery = None
                        self.connected_since = None
                    elif self.connected_since is None:
                        self.connected_since = self.end
                self.state[key] = value
        self.ble_seen |= self.state.get("ble") == "connected"
        if "xinput_slots" in row or "xinput_error" in row:
            old = self.state.get("xinput_slots")
            slots = row.get("xinput_slots", old)
            error = row.get("xinput_error", self.state.get("xinput_error", False))
            if not error:
                unique = old in SINGLE_SLOT and not self.state.get("xinput_error")
                present = slots in SINGLE_SLOT
                self.transition(
                    "xinput", unique and slots != old and (slots == [] or present), present
                )
            self.state.update(xinput_slots=slots, xinput_error=error)

    def add(self, row: Row) -> None:
        now = seconds(row.get("seconds"))
        event = row.get("event")
        if (
            self.complete
            or now < self.end
            or (not self.started and event != "start")
            or (self.started and event == "start")
        ):
            raise DeviceError("Expected a single monitor session in chronological order.")
        self.end = now
        if event in ("state", "marker", "heartbeat", "stop"):
            latest = row.get("last_activity_s")
            if isinstance(latest, dict):
                times = cast(Row, latest)
            else:
                times = {"input": row.get("last_change_s")}
            for path in (*SOURCES, "input"):
                if times.get(path) is not None:
                    when = seconds(times[path])
                    if when > now:
                        raise DeviceError("Input time exceeds the observation time.")
                    self.activity.setdefault(path, []).append(when)
        if event == "start":
            self.started = True
            scenario, system = row.get("scenario"), row.get("os")
            if isinstance(scenario, str) and scenario in SCENARIOS:
                self.scenario = scenario
            if isinstance(system, str) and system in ("Linux", "Windows"):
                self.os = system
        elif event == "state":
            self.update(row)
        elif event == "battery":
            self.sample_battery(row)
        elif event == "activity":
            source = row.get("source")
            if isinstance(source, str) and source in SOURCES:
                self.activity.setdefault(source, []).append(now)
        elif event == "observation_gap":
            self.gaps.append((now - seconds(row.get("length_s")), now))
        elif event in ("marker", "heartbeat", "stop"):
            count = row.get("changes")
            if type(count) is not int or count < self.changes:
                raise DeviceError("Invalid input count in monitor log.")
            self.changes = count
            if event == "marker":
                linked = self.state.get("ble") == "connected"
                readable = (
                    self.state.get("input") == "present"
                    or self.state.get("generic") == "present"
                    or (
                        self.state.get("xinput_slots") in SINGLE_SLOT
                        and not self.state.get("xinput_error")
                    )
                )
                self.markers.append((now, linked, readable))
            self.complete = event == "stop"
        else:
            raise DeviceError("Unknown monitor event.")

    def marker(self, at: float, linked: bool, readable: bool) -> Row:
        lo, hi = at - WINDOW, at + WINDOW
        nearby = sorted(
            {
                loss.source
                for loss in self.losses
                if loss.at <= hi
                and (loss.recovered is None or loss.recovered >= lo)
                and (loss.source != "bluetooth" or self.scenario not in ("usb", "receiver"))
            }
        )
        active = sorted(
            source
            for source, times in self.activity.items()
            if any(lo <= t <= at for t in times) and any(at < t <= hi for t in times)
        )
        if any(start <= hi and end >= lo for start, end in self.gaps):
            result = "observation-gap"
        elif "bluetooth" in nearby:
            result = "bluetooth-loss"
        elif not linked and self.scenario not in ("usb", "receiver"):
            result = "link-unobserved"
        elif nearby:
            result = "input-device-loss-or-slot-change"
        elif not readable or hi > self.end:
            result = "insufficient-evidence"
        elif active:
            result = "input-active-around-marker"
        else:
            result = "input-stall-unconfirmed"
        return {
            "seconds": at,
            "finding": result,
            "losses": nearby,
            "active_paths": active,
            "next_check": NEXT_CHECK[result],
        }

    def loss_summary(self, loss: Loss) -> Row:
        at = loss.at
        sources = self.activity.keys() if loss.source == "bluetooth" else (loss.source,)
        if loss.source == "bluetooth" and self.scenario in ("usb", "receiver"):
            sources = ()
        last = {
            source: max((t for t in self.activity.get(source, []) if t <= at), default=None)
            for source in sources
        }
        latest = max((t for t in last.values() if t is not None), default=None)
        recent = sorted(
            source
            for source, t in last.items()
            if t is not None
            and t >= at - WINDOW
            and (loss.connected_since is None or t >= loss.connected_since)
        )
        gap = any(start <= at and end >= at - WINDOW for start, end in self.gaps)
        return {
            **loss.summary(),
            "seconds_since_input": None if latest is None else round(at - latest, 3),
            "recent_input_sources": recent,
            "observation_gap": gap,
        }

    def summary(self) -> Row:
        if not self.started:
            raise DeviceError("No session found in monitor log.")
        losses = [self.loss_summary(loss) for loss in self.losses]
        return {
            "os": self.os,
            "scenario": self.scenario,
            "duration_s": self.end,
            "complete": self.complete,
            "ble_connection_observed": self.ble_seen,
            "battery_samples": self.battery_samples,
            "observed_ble_losses": sum(loss.source == "bluetooth" for loss in self.losses),
            "ble_losses_with_recent_input": sum(
                1
                for loss in losses
                if loss["source"] == "bluetooth"
                and loss["recent_input_sources"]
                and not loss["observation_gap"]
            ),
            "input_changes": self.changes,
            "activity_sources": sorted(self.activity),
            "observation_gaps": len(self.gaps),
            "losses": losses,
            "marker_window_s": WINDOW,
            "markers": [self.marker(*marker) for marker in self.markers],
        }


def analyze(path: Path) -> Row:
    session = Session()
    with path.open("rb") as stream:
        for number, line in enumerate(stream, 1):
            try:
                row = cast(object, json.loads(line))
            except (ValueError, RecursionError):
                if not line.endswith(b"\n") and session.started and not session.complete:
                    break
                raise DeviceError(f"Invalid monitor log on line {number}.") from None
            if not isinstance(row, dict):
                raise DeviceError(f"Invalid monitor event on line {number}.")
            session.add(cast(Row, row))
    return session.summary()


def report(files: list[Path], last: int | None = None) -> Row | list[Row]:
    if last is not None and (last < 1 or files):
        raise DeviceError("Use --last with a positive count and no filenames.")
    if not files:
        logs = (data_dir() / "logs").glob("*.jsonl")
        files = sorted(logs, key=lambda p: (p.stat().st_mtime_ns, p.name))[-(last or 1) :]
        if not files:
            raise DeviceError("No local monitor logs found. Run monitor first or provide a log.")
        if last is not None and len(files) < last:
            raise DeviceError(f"Only {len(files)} local monitor logs found.")
    if len(files) == 1:
        return analyze(files[0])
    return [analyze(path) for path in files]
