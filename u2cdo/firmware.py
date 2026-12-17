from hashlib import sha256
from typing import Literal, TypedDict

from . import DeviceError

FLASH_SIZE = 0x80000
BASE = 0x6000
END = 0x19000
RECORD = 0x3F000
PAYLOAD_SIZE = 0x12400
STOCK = "dfd443c77f831008aa453ee2c1c9cb6871c36f8947c548e61d4387fba0a9da70"
PAD8_DEFAULT = "aa63a987cdfb377c2ed8b6835aca73ed6265e6ff9ca689f7331b0d352c68ea45"

# Precision also installs the ring hooks, even at default brightness
XBOX: tuple[Literal["bt_xbox"], Literal["bt_rumble"], Literal["ble_interval"]] = (
    "bt_xbox",
    "bt_rumble",
    "ble_interval",
)
PRECISION = ("ring_normal", "stick_precision")
PROFILES = {
    PAD8_DEFAULT: XBOX,
    "d36215c19150841d0d31c7b1d3d97c91d349f61e152f75985cf2eb21ffc0a893": PRECISION
    + ("ble_interval",),
    "f3a44926b6aed9b3e4125c3a65ebb68bb27bdc9b74f3706bcc40456a9114ac3f": XBOX + PRECISION,
}


class FirmwareInfo(TypedDict):
    profile: str
    patches: list[str] | None
    record_version: str | None
    pending_update: bool
    app_sha256: str


class SnapshotInfo(FirmwareInfo):
    stock_1_09_in_bank_b: bool


def stock_payload(payload: bytes) -> bool:
    return sha256(payload).hexdigest() == STOCK


def identify(app: bytes) -> tuple[str, ...] | None:
    if len(app) != END - BASE:
        raise DeviceError("Invalid application size.")
    padding = bytes([255]) * (END - BASE - PAYLOAD_SIZE)
    if stock_payload(app[:PAYLOAD_SIZE]) and app[PAYLOAD_SIZE:] == padding:
        return ()
    return PROFILES.get(sha256(app).hexdigest())


def describe(app: bytes, record: bytes) -> FirmwareInfo:
    if len(record) < 0x24:
        raise DeviceError("Incomplete update record.")
    patches = identify(app)
    version = record[12]
    pending = any(record[i : i + 4] not in (bytes(4), b"\xff" * 4) for i in (0x18, 0x20))
    return {
        "profile": "unknown"
        if patches is None
        else ("Pad8Lab-compatible 1.09" if patches else "stock 1.09"),
        "patches": list(patches) if patches is not None else None,
        "record_version": None if version in (0, 255) else f"{version // 100}.{version % 100:02}",
        "pending_update": pending,
        "app_sha256": sha256(app).hexdigest(),
    }


def snapshot_info(data: bytes) -> SnapshotInfo:
    if len(data) != FLASH_SIZE:
        raise DeviceError(f"Expected a {FLASH_SIZE}-byte full controller backup.")
    return {
        **describe(data[BASE:END], data[RECORD : RECORD + 52]),
        "stock_1_09_in_bank_b": stock_payload(data[0x40000 : 0x40000 + PAYLOAD_SIZE]),
    }
