import asyncio
import ctypes
import queue
from collections.abc import Callable
from typing import TYPE_CHECKING, final

from . import DeviceError
from .battery import Level, Reading, percentage
from .devices import hid_module, windows_devices

if TYPE_CHECKING:
    import hid


def _connected_selector() -> str:
    from winrt.windows.devices.bluetooth import BluetoothConnectionStatus, BluetoothLEDevice

    return BluetoothLEDevice.get_device_selector_from_connection_status(
        BluetoothConnectionStatus.CONNECTED
    )


def _state_reader() -> Callable[[int, ctypes.Array[ctypes.c_uint32]], int]:
    get_state = ctypes.WinDLL("xinput1_4").XInputGetState
    get_state.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
    get_state.restype = ctypes.c_uint32
    return get_state


def xinput_level(kind: int, value: int) -> Level | None:
    # XInput only defines levels for known wireless battery types
    levels: tuple[Level, ...] = ("empty", "low", "medium", "full")
    return levels[value] if kind in (2, 3) and 0 <= value < len(levels) else None


def _xinput_battery(identity: str, charging: bool | None) -> Reading:
    devices = windows_devices(hid_module())
    candidates = [d for d in devices if d.mode == "bluetooth-xbox-candidate" and d.gamepad]
    if not candidates:
        return Reading("pending", "windows-bluetooth", identity, charging=charging)
    if len(candidates) != 1 or any(d.mode != "bluetooth-xbox-candidate" for d in devices):
        return Reading("ambiguous", "xinput")
    state = (ctypes.c_uint32 * 4)()
    get_state = _state_reader()
    slots: list[int] = []
    for slot in range(4):
        result = get_state(slot, state)
        if result == 0:
            slots.append(slot)
        elif result != 1167:
            return Reading("unavailable", "xinput", identity)
    if len(slots) != 1:
        return Reading("ambiguous" if slots else "pending", "xinput", identity)
    get_battery = ctypes.WinDLL("xinput1_4").XInputGetBatteryInformation
    get_battery.argtypes = [ctypes.c_uint32, ctypes.c_ubyte, ctypes.POINTER(ctypes.c_ubyte)]
    get_battery.restype = ctypes.c_uint32
    info = (ctypes.c_ubyte * 2)()
    if get_battery(slots[0], 0, info) != 0:
        return Reading("unavailable", "xinput", identity)
    kind, value = bytes(info)
    level = xinput_level(kind, value)
    return Reading(
        "available" if level else "unavailable", "xinput", identity, level=level, charging=charging
    )


def _byte(value: object) -> int | None:
    if value is None or type(value) is int:
        return value
    from winrt.system import unbox_uint8

    try:
        return unbox_uint8(value)
    except (OSError, TypeError, ValueError, RuntimeError):
        return None


async def _battery() -> Reading:
    from winrt.windows.devices.enumeration import DeviceInformation, DeviceInformationKind

    life = "System.Devices.BatteryLife"
    charge = "System.Devices.ChargingState"
    operation = DeviceInformation.find_all_async(
        _connected_selector(), [life, charge], DeviceInformationKind.ASSOCIATION_ENDPOINT
    )
    connected = await asyncio.wait_for(operation, timeout=5)
    matches = [device for device in connected if "ultimate 2c" in (device.name or "").lower()]
    if len(matches) != 1:
        return Reading("ambiguous" if matches else "disconnected", "windows-bluetooth")
    device = matches[0]
    percent = percentage(_byte(device.properties.get(life)))
    state = _byte(device.properties.get(charge))
    charging = bool(state) if state in (0, 1) else None
    if percent is not None:
        return Reading(
            "available", "windows-bluetooth", device.id, percent=percent, charging=charging
        )
    return _xinput_battery(device.id, charging)


def read_battery() -> Reading:
    try:
        return asyncio.run(_battery())
    except (DeviceError, ImportError, OSError, RuntimeError, AttributeError, TypeError, ValueError):
        return Reading("unavailable", "windows-bluetooth")


@final
class LinkWatcher:
    """Observe connected BLE endpoints without opening a GATT connection"""

    def __init__(self):
        from winrt.windows.devices.enumeration import DeviceInformation, DeviceInformationKind

        self.events: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        self.connected: set[str] = set()
        self.status = "unobserved"
        watcher = DeviceInformation.create_watcher(
            _connected_selector(), [], DeviceInformationKind.ASSOCIATION_ENDPOINT
        )
        _ = watcher.add_added(lambda _, item: self.added(item.name, item.id))
        _ = watcher.add_updated(lambda _sender, _item: None)
        _ = watcher.add_removed(lambda _, update: self.events.put(("removed", update.id)))
        _ = watcher.add_stopped(lambda _sender, _args: self.events.put(("stopped", "")))
        self.watcher = watcher
        watcher.start()

    def added(self, name: str | None, key: str) -> None:
        if name and "ultimate 2c" in name.lower():
            self.events.put(("added", key))

    def poll(self) -> list[str]:
        changes: list[str] = []
        while not self.events.empty():
            kind, key = self.events.get()
            if kind == "stopped":
                self.status = "unavailable"
            else:
                if kind == "added":
                    self.connected.add(key)
                elif key in self.connected:
                    self.connected.remove(key)
                else:
                    continue
                self.status = (
                    "ambiguous"
                    if len(self.connected) > 1
                    else "connected"
                    if self.connected
                    else "disconnected"
                )
            changes.append(self.status)
        return changes


@final
class WindowsMonitor:
    def __init__(self):
        self.hid = hid_module()
        self.get_state = _state_reader()
        key_state = ctypes.WinDLL("user32").GetAsyncKeyState
        key_state.argtypes = [ctypes.c_int]
        key_state.restype = ctypes.c_short
        self.key_state: Callable[[int], int] = key_state
        self.marked = False
        self.packets: dict[int, int] = {}
        self.scan_slots = True
        self.raw: hid.device | None = None
        self.raw_path: bytes | None = None
        self.last_report: bytes | None = None
        try:
            self.watcher: LinkWatcher | None = LinkWatcher()
        except (ImportError, OSError, RuntimeError, AttributeError, TypeError):
            self.watcher = None

    @property
    def link(self) -> str:
        return self.watcher.status if self.watcher else "unavailable"

    def link_events(self) -> list[str]:
        return self.watcher.poll() if self.watcher else []

    def mark(self) -> bool:
        down = bool(self.key_state(0x77) & 0x8000)
        new = down and not self.marked
        self.marked = down
        return new

    def refresh(self) -> dict[str, object]:
        self.scan_slots = True
        try:
            found = windows_devices(self.hid)
        except OSError:
            self.close_raw()
            return {"hid": "unavailable", "generic": "unavailable"}
        modes = sorted({d.mode for d in found})
        raw = [
            d.path
            for d in found
            if d.mode == "bluetooth" and d.gamepad and isinstance(d.path, bytes)
        ]
        path = raw[0] if len(raw) == 1 else None
        if path != self.raw_path:
            self.close_raw()
            if path:
                device = self.hid.device()
                try:
                    device.open_path(path)
                    if device.set_nonblocking(1) != 0:
                        device.close()
                        return {"hid": modes, "generic": "unavailable"}
                    self.raw, self.raw_path = device, path
                except OSError:
                    device.close()
                    return {"hid": modes, "generic": "unavailable"}
        generic = "ambiguous" if len(raw) > 1 else "present" if self.raw else "absent"
        return {"hid": modes, "generic": generic}

    def sample(self) -> tuple[dict[str, object], dict[str, int]]:
        active: dict[int, int] = {}
        errors = False
        # XINPUT_STATE is a 32-bit packet number followed by a 12-byte gamepad
        state = (ctypes.c_uint32 * 4)()
        # Poll occupied slots frequently and scan empty slots once a second
        slots = range(4) if self.scan_slots else self.packets
        self.scan_slots = False
        for i in slots:
            result = self.get_state(i, state)
            if result == 0:
                active[i] = state[0]
            elif result != 1167:  # ERROR_DEVICE_NOT_CONNECTED
                errors = True
        changes: dict[str, int] = {}
        if len(active) == 1 and not errors:
            slot, packet = next(iter(active.items()))
            if slot in self.packets and packet != self.packets[slot]:
                changes["xinput"] = 1
        self.packets = active
        signals: dict[str, object] = {"xinput_slots": list(active), "xinput_error": errors}
        if self.raw:
            try:
                for _ in range(32):
                    report = bytes(self.raw.read(64))
                    if not report:
                        break
                    if self.last_report is not None and report != self.last_report:
                        changes["hid"] = changes.get("hid", 0) + 1
                    self.last_report = report
            except OSError:
                self.close_raw()
                signals["generic"] = "lost"
        return signals, changes

    def close_raw(self) -> None:
        if self.raw:
            self.raw.close()
        self.raw = self.raw_path = self.last_report = None

    def close(self) -> None:
        self.close_raw()
        if self.watcher:
            try:
                self.watcher.watcher.stop()
            except (OSError, RuntimeError):
                pass
