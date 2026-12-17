import ctypes
import queue
from collections.abc import Callable
from typing import TYPE_CHECKING, final

from .devices import hid_module, windows_devices

if TYPE_CHECKING:
    import hid


@final
class LinkWatcher:
    """Observe connected BLE endpoints without opening a GATT connection"""

    def __init__(self):
        from winrt.windows.devices.bluetooth import BluetoothConnectionStatus, BluetoothLEDevice
        from winrt.windows.devices.enumeration import DeviceInformation, DeviceInformationKind

        self.events: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        self.connected: set[str] = set()
        self.status = "unobserved"
        selector = BluetoothLEDevice.get_device_selector_from_connection_status(
            BluetoothConnectionStatus.CONNECTED
        )
        watcher = DeviceInformation.create_watcher(
            selector, [], DeviceInformationKind.ASSOCIATION_ENDPOINT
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
        get_state = ctypes.WinDLL("xinput1_4").XInputGetState
        get_state.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
        get_state.restype = ctypes.c_uint32
        self.get_state: Callable[[int, ctypes.Array[ctypes.c_uint32]], int] = get_state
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
                    _ = device.set_nonblocking(1)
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
