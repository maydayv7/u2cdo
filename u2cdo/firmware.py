from hashlib import sha256
from typing import Literal, TypedDict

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
    "xbox": "7b47ba47fd4be7bf3b508f5821d997ab2582a606c46a6e168a325decfa5421ff",
    "xbox-rumble": "474b2d1d4bf8be66b8a59b8120a57a6595b6b58aa195d446a25b53e9ec4c1bee",
    "xbox-timing": "bb2bdb196f6aea25b401cd9d33dfb24fd40fbf578e5fb6c0dcf7bd68da946950",
    "xbox-rumble-timing": "aa63a987cdfb377c2ed8b6835aca73ed6265e6ff9ca689f7331b0d352c68ea45",
}

# Recognize installed paddle builds without enabling them as USB targets
PADDLE_HASHES = {
    "paddles": "de3e6b386f2247b84e8b9064f9496d0de4e6ec0e280848f706e0a6d9d93cff03",
    "paddles-rumble": "0a14bb6eb079aba27d40cfaa46268c618a2ce56ed172364e4816f16e410641be",
}

# Precision also installs the ring hooks, even at default brightness
XBOX: tuple[Literal["bt_xbox"], Literal["bt_rumble"], Literal["ble_interval"]] = (
    "bt_xbox",
    "bt_rumble",
    "ble_interval",
)
PRECISION = ("ring_normal", "stick_precision")
PROFILES: dict[str, tuple[str, ...]] = {
    PADDLE_HASHES["paddles"]: ("bt_elite", "independent_paddles"),
    PADDLE_HASHES["paddles-rumble"]: ("bt_elite", "independent_paddles", "bounded_rumble"),
    TARGETS["xbox"]: ("bt_xbox",),
    TARGETS["xbox-rumble"]: ("bt_xbox", "bt_rumble"),
    TARGETS["xbox-timing"]: ("bt_xbox", "ble_interval"),
    TARGETS["xbox-rumble-timing"]: XBOX,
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
        known = TARGETS | PADDLE_HASHES
        name = next((name for name, value in known.items() if value == digest), "modified")
        profile = f"{name} 1.09"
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
