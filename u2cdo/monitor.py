import json
import os
import platform
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Protocol, cast, final

from . import DeviceError, data_dir, private_dir
from .battery import BatterySampler, Reading, announce
from .linux import LinuxMonitor
from .windows import WindowsMonitor

SCENARIOS = ("baseline", "no-rumble", "steam-on", "steam-off", "native", "usb", "receiver")


class LogStream(Protocol):
    def write(self, line: str, /) -> int: ...
    def flush(self) -> None: ...


@final
class Timeline:
    def __init__(self, stream: LogStream | None, start: float):
        self.start = start
        self.stream = stream
        self.state: dict[str, object] = {}
        self.changes = 0
        self.last_change: float | None = None
        self.markers = 0
        self.losses = 0
        self.gaps = 0
        self.activity: dict[str, int] = {}
        self.last_activity: dict[str, float] = {}
        self.last_logged: dict[str, float] = {}

    def emit(self, event: str, now: float, **data: object) -> None:
        if self.stream is None:
            return
        record = {"seconds": round(now - self.start, 3), "event": event, **data}
        line = json.dumps(record, separators=(",", ":"))
        _ = self.stream.write(line + "\n")
        self.stream.flush()
        if event != "activity":
            print(line, flush=True)

    def update(
        self, now: float, signals: dict[str, object], changes: dict[str, int] | None = None
    ) -> None:
        for source, count in (changes or {}).items():
            self.changes += count
            self.last_change = now
            self.activity[source] = self.activity.get(source, 0) + count
            self.last_activity[source] = round(now - self.start, 3)
            if now - self.last_logged.get(source, self.start - 1) >= 1:
                self.emit("activity", now, source=source)
                self.last_logged[source] = now
        diff = {k: v for k, v in signals.items() if k not in self.state or self.state[k] != v}
        if diff:
            if diff.get("ble") == "disconnected" and self.state.get("ble") == "connected":
                self.losses += 1
            self.state.update(diff)
            # A link can disappear between the once-per-second activity samples
            self.emit("state", now, last_activity_s=self.last_activity, **diff)

    def report(self, now: float, event: str) -> None:
        if event == "marker":
            self.markers += 1
        self.emit(
            event,
            now,
            state=self.state,
            changes=self.changes,
            last_change_s=None
            if self.last_change is None
            else round(self.last_change - self.start, 3),
            activity=self.activity,
            last_activity_s=self.last_activity,
            markers=self.markers,
            observed_ble_losses=self.losses,
        )


def backend() -> LinuxMonitor | WindowsMonitor:
    if sys.platform == "linux":
        return LinuxMonitor()
    if sys.platform == "win32":
        return WindowsMonitor()
    raise DeviceError("Monitoring is supported on Windows and Linux.")


def marker_pressed(source: LinuxMonitor | WindowsMonitor) -> bool:
    if isinstance(source, WindowsMonitor):
        return source.mark()
    if sys.stdin.isatty():
        import select

        if select.select([sys.stdin], [], [], 0)[0]:
            return bool(sys.stdin.readline())
    return False


def observe(
    source: LinuxMonitor | WindowsMonitor,
    timeline: Timeline,
    duration: int | None,
    sampler: BatterySampler | None = None,
) -> None:
    refresh = previous = timeline.start
    heartbeat = timeline.start + 5
    while True:
        tick = time.monotonic()
        if duration and tick - timeline.start >= duration:
            break
        state: dict[str, object] = {}
        if tick >= refresh:
            state = source.refresh()
            refresh = tick + 1
        events = source.link_events() if isinstance(source, WindowsMonitor) else []
        signals, changes = source.sample()
        tick = time.monotonic()
        if tick - previous > 0.5 or signals.get("input") == "queue-overrun":
            timeline.gaps += 1
            timeline.emit("observation_gap", tick, length_s=round(tick - previous, 3))
        previous = tick
        previous_link = timeline.state.get("ble")
        for status in events:
            timeline.update(tick, {"ble": status})
        timeline.update(tick, {**state, **signals, "ble": source.link}, changes)
        if (
            sampler
            and previous_link == "connected"
            and (source.link != "connected" or "disconnected" in events or "ambiguous" in events)
        ):
            sampler.reset()
        if sampler and source.link == "connected":
            sample = sampler.poll(tick)
            if sample is not None:
                timeline.emit("battery", tick, **sample)
                announce(sample)
        if timeline.stream is not None and marker_pressed(source):
            timeline.report(tick, "marker")
        if tick >= heartbeat:
            timeline.report(tick, "heartbeat")
            heartbeat = tick + 5
        time.sleep(0.025)


def diagnosis(timeline: Timeline, transport: str) -> dict[str, object]:
    state = timeline.state
    issues: list[str] = []
    if transport == "bluetooth":
        if state.get("ble") != "connected":
            issues.append("Check Bluetooth visibility and connect just one Ultimate 2C.")
        if timeline.losses:
            issues.append("Bluetooth disconnected during the check.")
    if "input" in state:
        if state.get("input") == "permission-denied":
            issues.append("Grant your user access to the controller input device.")
        elif state.get("input") != "present":
            issues.append("Connect exactly one readable controller.")
        elif state.get("transport") != (
            "bluetooth" if transport == "bluetooth" else "usb-or-receiver"
        ):
            issues.append("The active input device uses a different transport.")
    else:
        slots = state.get("xinput_slots")
        if (
            state.get("hid") == "unavailable"
            or state.get("generic") == "unavailable"
            or state.get("xinput_error")
        ):
            issues.append("Windows input discovery failed. Close other controller tools and retry.")
        if state.get("generic") == "ambiguous" or (
            isinstance(slots, list) and len(cast(list[object], slots)) > 1
        ):
            issues.append("Disconnect extra gamepads and disable virtual controllers.")
        modes = state.get("hid")
        if isinstance(modes, list):
            if transport == "bluetooth" and ("usb-vendor" in modes or "receiver" in modes):
                issues.append("Unplug the USB cable and receiver for Bluetooth testing.")
            if transport != "bluetooth" and "usb-vendor" not in modes and "receiver" not in modes:
                issues.append("No USB controller or receiver detected.")
        if not slots and state.get("generic") != "present":
            issues.append("No readable gamepad detected. Reconnect the controller.")
    if not timeline.activity:
        issues.append("No input changes detected. Move a stick and press buttons during the check.")
    if timeline.gaps:
        issues.append("Input samples were missed. Check system load and repeat.")
    return {
        "ready": not issues,
        "transport": transport,
        "state": state,
        "activity": timeline.activity,
        "observed_ble_losses": timeline.losses,
        "observation_gaps": timeline.gaps,
        "issues": issues,
    }


def doctor(duration: int, transport: str) -> dict[str, object]:
    source = backend()
    try:
        print(f"Move the sticks and press buttons for {duration} seconds.", file=sys.stderr)
        timeline = Timeline(None, time.monotonic())
        observe(source, timeline, duration)
        return diagnosis(timeline, transport)
    finally:
        source.close()


def monitor(
    duration: int | None, scenario: str, read_battery: Callable[[], Reading] | None = None
) -> None:
    root = private_dir(data_dir(), "logs")
    now = datetime.now(UTC)
    source = backend()
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=root,
            prefix=now.strftime("%Y%m%d-%H%M%S-"),
            suffix=".jsonl",
            delete=False,
        ) as output:
            print(f"Private log: {output.name}", file=sys.stderr)
            key = "F8" if os.name == "nt" else "Enter in this terminal"
            print(f"Press {key} to mark a drop. Ctrl+C stops recording.", file=sys.stderr)
            start = time.monotonic()
            timeline = Timeline(output, start)
            timeline.emit(
                "start",
                start,
                utc=now.isoformat(),
                os=platform.system(),
                version=platform.version() if os.name == "nt" else platform.release(),
                scenario=scenario,
            )
            with ThreadPoolExecutor(max_workers=1) as pool:
                sampler = BatterySampler(pool, read_battery) if read_battery else None
                try:
                    observe(source, timeline, duration, sampler)
                except KeyboardInterrupt:
                    pass
                finally:
                    timeline.report(time.monotonic(), "stop")
    finally:
        source.close()
