import json
import os
import struct
import subprocess
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import cast, final

from .devices import BT, USB, XBOX

EVENT = struct.Struct("@llHHi")
INPUT_ROOT = Path("/sys/class/input")
type BluezProperties = Mapping[str, Mapping[str, object]]
type BluezObjects = Mapping[str, Mapping[str, BluezProperties]]
type InputEvent = tuple[int, int, int, int, int]


def link_status(objects: BluezObjects) -> str:
    matches: list[object] = []
    for obj in objects.values():
        props = obj.get("org.bluez.Device1", {})
        name = str(props.get("Name", {}).get("data", "")).lower()
        modalias = str(props.get("Modalias", {}).get("data", "")).lower()
        if "ultimate 2c" in name or "v2dc8p301b" in modalias:
            matches.append(props.get("Connected", {}).get("data"))
    if len(matches) > 1:
        return "ambiguous"
    if not matches or not isinstance(matches[0], bool):
        return "unobserved"
    return "connected" if matches[0] else "disconnected"


def bluez() -> str:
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
        return link_status(message["data"][0])
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        IndexError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        return "unavailable"


def gamepads(root: Path = INPUT_ROOT) -> Iterator[tuple[str, Path, str, str]]:
    for node in root.glob("event*"):
        dev = node / "device"
        try:
            ids = tuple(int((dev / "id" / key).read_text(), 16) for key in ("vendor", "product"))
            if ids not in (BT, USB, XBOX):
                continue
            # The keyboard and mouse interfaces lack the stick axes
            axes = int((dev / "capabilities/abs").read_text().split()[-1], 16)
            if axes & 3 != 3:
                continue
            if ids == XBOX and (dev / "name").read_text().startswith("Xbox "):
                continue
            bus = int((dev / "id/bustype").read_text(), 16)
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
