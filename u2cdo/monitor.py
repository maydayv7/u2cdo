import json
import os
import platform
import sys
import tempfile
import time
from datetime import UTC, datetime
from typing import Protocol, final

from . import DeviceError
from .backup import data_dir
from .linux import LinuxMonitor
from .windows import WindowsMonitor


class LogStream(Protocol):
    def write(self, line: str, /) -> int: ...
    def flush(self) -> None: ...


@final
class Timeline:
    def __init__(self, stream: LogStream, start: float):
        self.start = start
        self.stream = stream
        self.state: dict[str, object] = {}
        self.changes = 0
        self.last_change: float | None = None
        self.markers = 0
        self.losses = 0

    def emit(self, event: str, now: float, **data: object) -> None:
        record = {"seconds": round(now - self.start, 3), "event": event, **data}
        line = json.dumps(record, separators=(",", ":"))
        _ = self.stream.write(line + "\n")
        self.stream.flush()
        print(line, flush=True)

    def update(self, now: float, signals: dict[str, object], changes: int = 0) -> None:
        if changes:
            self.changes += changes
            self.last_change = now
        diff = {k: v for k, v in signals.items() if k not in self.state or self.state[k] != v}
        if diff:
            if diff.get("ble") == "disconnected" and self.state.get("ble") == "connected":
                self.losses += 1
            self.state.update(diff)
            self.emit("state", now, **diff)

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


def monitor(duration: int | None, scenario: str) -> None:
    root = data_dir() / "logs"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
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
            refresh = start
            heartbeat = start + 5
            previous = start
            try:
                while True:
                    tick = time.monotonic()
                    if duration and tick - start >= duration:
                        break
                    if tick - previous > 0.5:
                        timeline.emit("observation_gap", tick, length_s=round(tick - previous, 3))
                    previous = tick
                    if tick >= refresh:
                        state = source.refresh()
                        timeline.update(time.monotonic(), state)
                        refresh = tick + 1
                    if isinstance(source, WindowsMonitor):
                        for status in source.link_events():
                            timeline.update(time.monotonic(), {"ble": status})
                    signals, changes = source.sample()
                    tick = time.monotonic()
                    timeline.update(tick, {**signals, "ble": source.link}, changes)
                    if marker_pressed(source):
                        timeline.report(tick, "marker")
                    if tick >= heartbeat:
                        timeline.report(tick, "heartbeat")
                        heartbeat = tick + 5
                    time.sleep(0.025)
            except KeyboardInterrupt:
                pass
            finally:
                timeline.report(time.monotonic(), "stop")
    finally:
        source.close()
