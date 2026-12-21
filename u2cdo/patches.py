"""Bluetooth patch locations and offline paddle profiles for firmware 1.09"""

from hashlib import sha256

from . import DeviceError, _tc32, firmware
from .firmware import BASE, PAYLOAD_SIZE, TARGETS

# Only these parts of a known Xbox application belong to its input profile
INPUT_PACKER = (0xB908, 0xBAD4)
REPORT_MAP = (0x18274, 0x1838F)
XBOX_REGIONS = (
    (0xA214, 0xA216),  # scan response length
    INPUT_PACKER,
    (0x17254, 0x17271),  # advertised name
    (0x172C0, 0x172C2),  # gamepad appearance
    (0x172DC, 0x172F7),  # GATT name
    (0x173C0, 0x173C7),  # PnP identifier
    (0x17488, 0x1748C),  # GATT name length
    (0x17764, 0x17768),  # output handler pointer
    (0x177A0, 0x177A4),  # report map length
    (0x177A8, 0x177AC),  # report map pointer
    (0x18098, 0x1809A),  # output report reference
    REPORT_MAP,
)
OUTPUT = 0x18390
NO_RUMBLE = _tc32.IGNORE_OUTPUT
TIMING = 0xA0DE
TIMING_12_5_MS = bytes.fromhex("0aa00aa100a2c8a3")

# These profiles are only available to the planner and memory simulator
PADDLES = {
    "paddles": ("bt_elite", "independent_paddles"),
    "paddles-rumble": ("bt_elite", "independent_paddles", "bounded_rumble"),
}

# Full 1.09 applications including padding, kept separate from USB targets
PADDLE_HASHES = {
    "paddles": "de3e6b386f2247b84e8b9064f9496d0de4e6ec0e280848f706e0a6d9d93cff03",
    "paddles-rumble": "0a14bb6eb079aba27d40cfaa46268c618a2ce56ed172364e4816f16e410641be",
}


def build_paddles(stock: bytes, profile: str) -> bytes:
    """Assemble a paddle experiment using only stock 1.09 and the local TC32 build"""
    if profile not in PADDLES:
        raise DeviceError("Unknown paddle experiment.")
    if firmware.identify(stock) != () or sha256(stock).hexdigest() != TARGETS["stock"]:
        raise DeviceError("Expected a stock 1.09 application with intact padding.")

    name = b"8BitDo Ultimate 2C (L4/R4)"
    callback = _tc32.BOUNDED_RUMBLE if profile == "paddles-rumble" else NO_RUMBLE
    # The scan response and GATT name must agree, including their separate lengths
    fields = {
        0xA214: bytes((len(name) + 2, 0xA1)),
        INPUT_PACKER[0]: _tc32.INPUT,
        0x17254: bytes((len(name) + 1, 9)) + name,
        0x172C0: bytes.fromhex("c403"),
        0x172DC: name,
        0x173C0: bytes.fromhex("025e04220b2305"),  # Elite Series 2 BLE
        0x17488: len(name).to_bytes(4, "little"),
        0x17764: (OUTPUT | 1).to_bytes(4, "little"),
        0x177A0: len(_tc32.REPORT_MAP).to_bytes(4, "little"),
        0x177A8: REPORT_MAP[0].to_bytes(4, "little"),
        0x18098: bytes((3, 2)),
        REPORT_MAP[0]: _tc32.REPORT_MAP,
        OUTPUT: callback,
    }
    app = bytearray(stock)
    for start, end in (*XBOX_REGIONS, (OUTPUT, BASE + PAYLOAD_SIZE)):
        data = fields[start]
        if not data or len(data) > end - start:
            raise DeviceError(f"Invalid paddle component at {start:#x}.")
        app[start - BASE : end - BASE] = data.ljust(end - start, b"\0")
    if sha256(app).hexdigest() != PADDLE_HASHES.get(profile):
        raise DeviceError("Rebuilt paddle application does not match the expected target hash.")
    return bytes(app)
