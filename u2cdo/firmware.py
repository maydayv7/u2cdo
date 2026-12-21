from hashlib import sha256
from typing import TypedDict

from . import DeviceError

FLASH_SIZE = 0x80000
CONTROLLER_ID = 0x301B
BASE = 0x6000
END = 0x19000
RECORD = 0x3F000
BANK_B = 0x40000
PAYLOAD_SIZE = 0x12400
PADDING = b"\xff" * (END - BASE - PAYLOAD_SIZE)
ERASED = b"\xff" * (END - BASE)
STOCK = "dfd443c77f831008aa453ee2c1c9cb6871c36f8947c548e61d4387fba0a9da70"

# These cover the full application including the final sector's padding
TARGETS = {
    "stock": "d9bc83eddb8b703affe4fcf4091fd7c5daa7909447f487289cffc6542f8ea836",
    "custom": "4dd99b7e3e09f5f5fa2bb2680924e07c841588e4eccac35672012b988f237a0e",
}

FEATURES = (
    "fixes",
    "cpu_rest",
    "stick_precision",
    "battery_table",
    "battery_alerts",
    "ring_brightness",
    "settings",
)
CUSTOM = ("bt_elite", "independent_paddles", "bt_rumble", *FEATURES)
PROFILES: dict[str, tuple[str, ...]] = {TARGETS["custom"]: CUSTOM}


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
    if stock_payload(app[:PAYLOAD_SIZE]) and app[PAYLOAD_SIZE:] == PADDING:
        return ()
    return PROFILES.get(sha256(app).hexdigest())


def describe(app: bytes, record: bytes) -> FirmwareInfo:
    pending = pending_update(record)
    patches = identify(app)
    digest = sha256(app).hexdigest()
    if patches is None:
        profile = "unknown"
    elif not patches:
        profile = "stock 1.09"
    else:
        profile = "custom 1.09"
    version = record[12]
    return {
        "profile": profile,
        "patches": list(patches) if patches is not None else None,
        "record_version": None if version in (0, 255) else f"{version // 100}.{version % 100:02}",
        "pending_update": pending,
        "app_sha256": digest,
    }


def pending_update(record: bytes) -> bool:
    if len(record) < 0x24:
        raise DeviceError("Incomplete update record.")
    return any(record[i : i + 4] not in (bytes(4), b"\xff" * 4) for i in (0x18, 0x20))


def snapshot_info(data: bytes) -> SnapshotInfo:
    if len(data) != FLASH_SIZE:
        raise DeviceError(f"Expected a {FLASH_SIZE}-byte full controller backup.")
    return {
        **describe(data[BASE:END], data[RECORD : RECORD + 52]),
        "stock_1_09_in_bank_b": stock_payload(data[BANK_B : BANK_B + PAYLOAD_SIZE]),
    }
