import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from . import DeviceError

if TYPE_CHECKING:
    import hid

USB = (0x2DC8, 0x310A)
BT = (0x2DC8, 0x301B)
ELITE = (0x045E, 0x0B22)
XBOX_BLUETOOTH = ((0x045E, 0x0B13), ELITE)
RECEIVER = (0x2DC8, 0x301C)
BOOT = (0x2DC8, 0x3208)
VENDOR_PAGE = 0xFF7A
HID_ROOT = Path("/sys/class/hidraw")


class HidApi(Protocol):
    def enumerate(self, vid: int, pid: int, /) -> list["hid.Interface"]: ...
    def device(self) -> "hid.device": ...


@dataclass(frozen=True)
class Device:
    mode: str
    path: bytes | str
    accessible: bool | None = None
    gamepad: bool = False
    paddle_input: bool = False

    def public(self) -> dict[str, str | bool | None]:
        return {"mode": self.mode, "accessible": self.accessible}


def classify(
    ids: tuple[int, int], page: int | None, bluetooth: bool, *, microsoft: bool = False
) -> str | None:
    if bluetooth:
        if ids == BT:
            return "bluetooth"
        if ids in XBOX_BLUETOOTH and not microsoft:
            return "bluetooth-xbox-candidate"
    elif ids == USB and page == VENDOR_PAGE:
        return "usb-vendor"
    elif ids == BOOT:
        return "update-mode"
    elif ids == RECEIVER:
        return "receiver"
    return None


def usage_page(desc: bytes) -> int | None:
    """Read the active usage page at the first HID collection"""
    page = None
    i = 0
    while i < len(desc):
        prefix = desc[i]
        i += 1
        if prefix == 0xFE:
            if i + 2 > len(desc):
                return None
            i += 2 + desc[i]
            continue
        size = (0, 1, 2, 4)[prefix & 3]
        if i + size > len(desc):
            return None
        if prefix & 0xFC == 0x04:
            page = int.from_bytes(desc[i : i + size], "little")
        if prefix & 0xFC == 0xA0:
            return page
        i += size
    return None


def linux_devices(root: Path = HID_ROOT) -> list[Device]:
    result: list[Device] = []
    for node in sorted(root.glob("hidraw*")):
        device = node / "device"
        try:
            props = dict(
                line.split("=", 1)
                for line in (device / "uevent").read_text(errors="replace").splitlines()
                if "=" in line
            )
            bus, vid, pid = (int(n, 16) for n in props["HID_ID"].split(":"))
            ids = (vid, pid)
            if bus not in (3, 5):
                continue
            page = usage_page((device / "report_descriptor").read_bytes()) if ids == USB else None
            mode = classify(
                ids, page, bus == 5, microsoft=props.get("HID_NAME", "").startswith("Xbox ")
            )
        except FileNotFoundError:
            continue  # device removed during enumeration
        except (ValueError, KeyError):
            continue
        if mode:
            path = f"/dev/{node.name}"
            access = os.R_OK | os.W_OK if mode in ("usb-vendor", "update-mode") else os.R_OK
            paddles = ids == ELITE and "ultimate 2c" in props.get("HID_NAME", "").lower()
            result.append(Device(mode, path, os.access(path, access), paddle_input=paddles))
    return result


def hid_module() -> HidApi:
    try:
        import hid
    except ImportError as exc:
        raise DeviceError("Install the Windows dependencies with py -m pip install .") from exc
    return hid


def windows_devices(api: HidApi) -> list[Device]:
    result: list[Device] = []
    for vendor in (0x2DC8, 0x045E):
        for row in api.enumerate(vendor, 0):
            path = row["path"]
            upper = path.upper()
            bt = row.get("bus_type") == 2 or any(
                s in upper for s in (b"BTHENUM", b"BTHLE", b"00001812-0000-1000-8000-00805F9B34FB")
            )
            ids = row["vendor_id"], row["product_id"]
            mode = classify(
                ids,
                row.get("usage_page"),
                bt,
                microsoft="Microsoft" in (row.get("manufacturer_string") or ""),
            )
            if mode:
                gamepad = row.get("usage_page") == 1 and row.get("usage") in (4, 5)
                product = row.get("product_string") or ""
                paddles = ids == ELITE and gamepad and "ultimate 2c" in product.lower()
                result.append(Device(mode, path, gamepad=gamepad, paddle_input=paddles))
    return result


def devices() -> list[Device]:
    if sys.platform == "win32":
        return windows_devices(hid_module())
    if sys.platform == "linux":
        return linux_devices()
    raise DeviceError("Only Linux and Windows are supported.")


def usb_target(found: list[Device]) -> Device:
    targets = [item for item in found if item.mode == "usb-vendor"]
    if len(targets) != 1 or any(item.mode in ("receiver", "update-mode") for item in found):
        raise DeviceError(
            "Connect one running Ultimate 2C Wireless by USB data cable. Unplug the receiver and any other 2C."
        )
    if targets[0].accessible is False:
        raise DeviceError(
            "USB access denied. Check the hidraw udev rule and reconnect the controller."
        )
    return targets[0]


def boot_target(found: list[Device]) -> Device:
    wired = [item for item in found if item.mode in ("usb-vendor", "receiver", "update-mode")]
    if len(wired) != 1 or wired[0].mode != "update-mode":
        raise DeviceError(
            "Connect one controller already in update mode. Unplug the receiver and other controllers."
        )
    if wired[0].accessible is False:
        raise DeviceError("Update interface access denied. Check the hidraw udev rule.")
    return wired[0]
