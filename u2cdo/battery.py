"""Opt-in battery polling and terminal alerts"""

import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, TypedDict, final

from . import DeviceError

type Status = Literal["available", "pending", "unavailable", "disconnected", "ambiguous"]
type Level = Literal["empty", "critical", "low", "medium", "high", "full"]


@dataclass(frozen=True)
class Reading:
    status: Status
    source: str
    identity: str = field(default="", repr=False)
    percent: int | None = None
    level: Level | None = None
    charging: bool | None = None


class Sample(TypedDict):
    status: str
    source: str
    percent: int | None
    level: Level | None
    charging: bool | None
    sampled_utc: str
    last_seen_s: float | None
    alerts: list[str]


def percentage(value: object) -> int | None:
    if type(value) is int and 0 <= value <= 100:
        return value
    return None


@final
class BatteryWatch:
    def __init__(self, low: int):
        if not 1 <= low <= 95:
            raise DeviceError("Use a low battery threshold between 1 and 95 percent.")
        self.low = low
        self.identity = ""
        self.last_seen: float | None = None
        self.warned = False
        self.charging: bool | None = None

    def update(self, reading: Reading, now: float) -> Sample:
        if reading.status in ("disconnected", "ambiguous") or (
            reading.identity and reading.identity != self.identity
        ):
            self.identity = reading.identity
            self.last_seen = None
            self.warned = False
            self.charging = None

        alerts: list[str] = []
        percent = reading.percent
        status: str = reading.status
        if reading.charging is not None:
            if self.charging is not None and self.charging != reading.charging:
                alerts.append("charging-started" if reading.charging else "charging-stopped")
            self.charging = reading.charging
        if status == "available":
            self.last_seen = now
            low = (
                percent <= self.low
                if percent is not None
                else reading.level in ("empty", "critical", "low")
            )
            # A small rebound near the threshold shouldn't keep ringing the terminal bell
            recovered = (
                percent >= self.low + 5
                if percent is not None
                else reading.level in ("medium", "high", "full")
            )
            if recovered or reading.charging:
                self.warned = False
            elif low and not self.warned:
                alerts.append("low-battery")
                self.warned = True
        elif self.last_seen is not None:
            status = "stale"

        return {
            "status": status,
            "source": reading.source,
            "percent": percent,
            "level": reading.level,
            "charging": reading.charging,
            "sampled_utc": datetime.now(UTC).isoformat(),
            "last_seen_s": None if self.last_seen is None else round(now - self.last_seen, 1),
            "alerts": alerts,
        }


def battery(read: Callable[[], Reading], *, watch: bool, interval: int, low: int) -> Sample | None:
    if interval < 5:
        raise DeviceError("Use an interval of at least 5 seconds.")
    tracker = BatteryWatch(low)
    while True:
        try:
            reading = read()
            result = tracker.update(reading, time.monotonic())
            if not watch:
                return result
            print(json.dumps(result), flush=True)
            for alert in result["alerts"]:
                bell = "\a" if sys.stderr.isatty() else ""
                detail = f" ({reading.percent}%)" if reading.percent is not None else ""
                print(
                    f"{bell}Ultimate 2C {alert.replace('-', ' ')}{detail}",
                    file=sys.stderr,
                    flush=True,
                )
            time.sleep(interval)
        except KeyboardInterrupt:
            if not watch:
                raise
            return None
