import json
import os
import struct
import subprocess
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import cast, final

from .battery import Level, Reading, percentage
from .devices import BT, USB, XBOX_BLUETOOTH

EVENT = struct.Struct("@llHHi")
INPUT_ROOT = Path("/sys/class/input")
POWER_ROOT = Path("/sys/class/power_supply")
type BluezProperties = Mapping[str, Mapping[str, object]]
type BluezObjects = Mapping[str, Mapping[str, BluezProperties]]
type InputEvent = tuple[int, int, int, int, int]


def _controller(device: BluezProperties) -> bool:
    name = str(device.get("Name", {}).get("data", "")).lower()
    modalias = str(device.get("Modalias", {}).get("data", "")).lower()
    return "ultimate 2c" in name or "v2dc8p301b" in modalias


def link_status(objects: BluezObjects) -> str:
    matches = [
        props.get("Connected", {}).get("data")
        for obj in objects.values()
        if _controller(props := obj.get("org.bluez.Device1", {}))
    ]
    if len(matches) > 1:
        return "ambiguous"
    if not matches or not isinstance(matches[0], bool):
        return "unobserved"
    return "connected" if matches[0] else "disconnected"


def _managed_objects() -> BluezObjects | None:
    try:
        response = subprocess.run(
            [
                "busctl",
                "--system",
                "--json=short",
                "call",
                "org.bluez",
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "GetManagedObjects",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=1,
            check=True,
        )
        message = cast(dict[str, list[BluezObjects]], json.loads(response.stdout))
        return message["data"][0]
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        IndexError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        return None


def bluez() -> str:
    objects = _managed_objects()
    try:
        return link_status(objects) if objects is not None else "unavailable"
    except (TypeError, AttributeError):
        return "unavailable"


def _attribute(path: Path) -> str:
    try:
        return path.read_text().strip().lower()
    except OSError:
        return ""


def _power_supply(address: str, root: Path) -> Path | None:
    if not address:
        return None
    # Some kernel drivers report charging state separately from BlueZ
    for supply in root.glob("*"):
        properties = _attribute(supply / "device/uevent").splitlines()
        if (
            f"hid_uniq={address.lower()}" in properties
            and any(line.startswith("hid_id=0005:") for line in properties)
            and _attribute(supply / "present") != "0"
        ):
            return supply
    return None


def battery_reading(objects: BluezObjects, root: Path = POWER_ROOT) -> Reading:
    matches = [
        (key, obj)
        for key, obj in objects.items()
        if _controller(obj.get("org.bluez.Device1", {}))
        and obj["org.bluez.Device1"].get("Connected", {}).get("data") is True
    ]
    if len(matches) != 1:
        return Reading("ambiguous" if matches else "disconnected", "bluez")
    identity, obj = matches[0]
    address = obj["org.bluez.Device1"].get("Address", {}).get("data")
    supply = _power_supply(address, root) if isinstance(address, str) else None
    value = obj.get("org.bluez.Battery1", {}).get("Percentage", {}).get("data")
    percent = percentage(value)
    charging = None
    if supply is not None:
        status = _attribute(supply / "status")
        if status in ("charging", "discharging", "not charging", "full"):
            charging = status == "charging"
    if percent is not None:
        return Reading("available", "bluez", identity, percent=percent, charging=charging)
    if supply is not None:
        levels: dict[str, Level] = {
            "critical": "critical",
            "low": "low",
            "normal": "medium",
            "high": "high",
            "full": "full",
        }
        level = levels.get(_attribute(supply / "capacity_level"))
        if level is not None:
            return Reading(
                "available", "linux-power-supply", identity, level=level, charging=charging
            )
        capacity = _attribute(supply / "capacity")
        if capacity.isdecimal() and len(capacity) <= 3 and int(capacity) <= 100:
            return Reading(
                "available",
                "linux-power-supply",
                identity,
                percent=int(capacity),
                charging=charging,
            )
    return Reading(
        "pending" if value is None else "unavailable", "bluez", identity, charging=charging
    )


def read_battery() -> Reading:
    objects = _managed_objects()
    if objects is not None:
        try:
            return battery_reading(objects)
        except (TypeError, AttributeError, KeyError, OSError, UnicodeError):
            pass
    return Reading("unavailable", "bluez")


def gamepads(root: Path = INPUT_ROOT) -> Iterator[tuple[str, Path, str, str]]:
    for node in root.glob("event*"):
        dev = node / "device"
        try:
            ids = tuple(int((dev / "id" / key).read_text(), 16) for key in ("vendor", "product"))
            if ids not in (BT, USB, *XBOX_BLUETOOTH):
                continue
            # The keyboard and mouse interfaces lack the stick axes
            axes = int((dev / "capabilities/abs").read_text().split()[-1], 16)
            if axes & 3 != 3:
                continue
            bus = int((dev / "id/bustype").read_text(), 16)
            if ids in XBOX_BLUETOOTH and (
                bus != 5 or (dev / "name").read_text().startswith("Xbox ")
            ):
                continue
            driver = (dev / "device/driver").resolve().name
            if driver not in ("xpad", "hid-generic", "microsoft", "xpadneo", "hid-microsoft"):
                driver = "other"
            yield node.name, dev.resolve(), ("bluetooth" if bus == 5 else "usb-or-receiver"), driver
        except (OSError, ValueError, IndexError):
            continue


@final
class LinuxMonitor:
    def __init__(self):
        self.fd: int | None = None
        self.current: tuple[str, Path] | None = None
        self.link = "unobserved"

    def refresh(self) -> dict[str, object]:
        self.link = bluez()
        found = list(gamepads())
        if len(found) != 1:
            self.close()
            return {"input": "ambiguous" if found else "absent", "transport": None, "driver": None}
        name, path, bus, driver = found[0]
        state = {"transport": bus, "driver": driver}
        if self.current != (name, path):
            self.close()
            try:
                self.fd = os.open("/dev/input/" + name, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
                self.current = (name, path)
            except PermissionError:
                return {**state, "input": "permission-denied"}
            except OSError:
                return {**state, "input": "unavailable"}
        return {**state, "input": "present"}

    def sample(self) -> tuple[dict[str, object], dict[str, int]]:
        if self.fd is None:
            return {}, {}
        changes: dict[str, int] = {}
        try:
            for _ in range(8):
                data = os.read(self.fd, 256 * EVENT.size)
                if not data:
                    raise OSError
                for _, _, kind, code, _value in cast(Iterator[InputEvent], EVENT.iter_unpack(data)):
                    if kind == 0 and code == 3:  # SYN_DROPPED
                        return {"input": "queue-overrun"}, changes
                    if kind in (1, 3):
                        changes["evdev"] = changes.get("evdev", 0) + 1
        except BlockingIOError:
            pass
        except OSError:
            self.close()
            return {"input": "lost"}, changes
        return {}, changes

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
        self.fd = self.current = None
