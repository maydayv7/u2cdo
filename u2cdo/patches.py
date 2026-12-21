"""Apply the custom firmware components to a verified 1.09 application"""

from hashlib import sha256

from . import DeviceError, _tc32, firmware
from .firmware import BASE, END, PAYLOAD_SIZE, TARGETS

INPUT_PACKER = (0xB908, 0xBAD4)
REPORT_MAP = (0x18274, 0x1838F)
BLUETOOTH_REGIONS = (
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


def changes() -> dict[int, bytes]:
    name = b"8BitDo Ultimate 2C (L4/R4)"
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
        OUTPUT: _tc32.RUMBLE,
    }

    for start, end in (*BLUETOOTH_REGIONS, (OUTPUT, BASE + PAYLOAD_SIZE)):
        data = fields[start]
        if not data or len(data) > end - start:
            raise DeviceError(f"Invalid Bluetooth component at {start:#x}.")
        fields[start] = data.ljust(end - start, b"\0")

    # Code below 0x9000 is copied into RAM at startup and linked at its run address
    fields.update(
        {
            0x6020: _tc32.WDOG.ljust(0x94, b"\0"),
            0x6A90: _tc32.HSTICKL,
            0x6ABC: _tc32.HSTICKR,
            0x7210: _tc32.SRAM.ljust(0xC0, b"\0"),
            0x7640: bytes(0x90),
            0x76D0: b"\xff\xff",
            0x848C: _tc32.STALL.ljust(0x74, b"\0"),
            0x9CEC: _tc32.BATTPCT.ljust(0x54, b"\0"),
            0xA0F8: _tc32.HBUZZA,
            0xA2DC: _tc32.HSWEEP,
            0xA3FA: b"\0",
            0xA480: _tc32.HIDLETASK,
            0xA484: _tc32.RESTHOOK,
            0xA4AE: _tc32.HSTALL,
            0xB5B6: _tc32.HPCTA,
            0xB5C0: _tc32.HPCTB,
            0xB62C: (3300).to_bytes(4, "little"),
            0xC910: _tc32.HSCAN,
            0xD1C8: _tc32.HIDLE,
            0xD4F0: _tc32.RINGHOOK,
            0xDAA8: _tc32.HBUZZB,
            0xDCE6: _tc32.HGAMEA,
            0xEA88: _tc32.HUNPLUG,
            0xEAF4: _tc32.HGAMEB,
            0xF83C: _tc32.VHOOKA,
            0xF842: _tc32.VHOOKB,
            0x178CC: _tc32.HOTA,
            0x18400: _tc32.RINGTAIL,
            0x18FF0: bytes((1, 1, 1)),  # Battery alerts, settings and processor rest
        }
    )
    for address in (0xB1F2, 0xB208, 0xB220, 0xB238):
        fields[address] = bytes((14,))
    return fields


def assemble(stock: bytes) -> bytes:
    if firmware.identify(stock) != () or sha256(stock).hexdigest() != TARGETS["stock"]:
        raise DeviceError("Expected a stock 1.09 application with intact padding.")
    app = bytearray(stock)
    previous = BASE
    for address, data in sorted(changes().items()):
        if not data or address < previous or address + len(data) > END:
            raise DeviceError(f"Invalid controller component at {address:#x}.")
        previous = address + len(data)
        app[address - BASE : previous - BASE] = data
    return bytes(app)
