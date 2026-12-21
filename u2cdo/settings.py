"""Read saved controller settings and send validated changes to custom firmware"""

import time
from pathlib import Path
from typing import TypedDict

from . import DeviceError, backup, firmware, usb

SECTOR = 0x7A000
SECTOR_SIZE = 4096
SIZE = 36
STOCK_SETTINGS = 0x73000
BUTTONS = (
    "menu",
    "l3",
    "r3",
    "view",
    "x",
    "y",
    "right",
    "left",
    "down",
    "up",
    "lb",
    "rb",
    "b",
    "a",
)
MAPPINGS = (*BUTTONS, "lt", "rt")
RING = ("normal", "25", "5", "1", "0.1", "off")
CURVES = ("linear", "soft", "fast")
# Order matches the byte offsets after the record header in controller/settings.h
FIELDS = {
    "deadzone-left": (0, 30, 14),
    "deadzone-right": (0, 30, 14),
    "outer-left": (70, 100, 100),
    "outer-right": (70, 100, 100),
    "curve-left": (0, 2, 0),
    "curve-right": (0, 2, 0),
    "invert": (0, 15, 0),
    "lt-start": (0, 40, 0),
    "lt-end": (60, 100, 100),
    "rt-start": (0, 40, 0),
    "rt-end": (60, 100, 100),
    "vibration": (0, 100, 100),
    "idle-minutes": (1, 60, 15),
    "buzz": (0, 1, 1),
    **{f"remap-{key}": (0, 13, i) for i, key in enumerate(BUTTONS)},
    "rumble-ms": (1, 255, 255),  # The motor timer counts 10 ms ticks
}
OPTIONS = (*FIELDS, "ring", "deadzone-off")
type Value = str | int


class State(TypedDict):
    record: str
    values: dict[str, Value]


def options() -> dict[str, object]:
    fields: dict[str, object] = {}
    for key, (low, high, default) in FIELDS.items():
        if key.startswith("remap-"):
            fields[key] = (*BUTTONS, "none")
        elif key.startswith("curve-"):
            fields[key] = CURVES
        else:
            fields[key] = {"min": low, "max": high, "default": default}
    return {
        **fields,
        "ring": RING,
        "rumble-ms": {"min": 10, "max": 2550, "default": 2550, "step": 10},
        "deadzone-off": [0, 1],
    }


def command(key: str, value: str) -> bytes:
    value = value.lower()
    if key == "ring":
        if value not in RING:
            raise DeviceError("Use normal, 25, 5, 1, 0.1 or off for the ring.")
        return bytes((0x52, RING.index(value)))
    if key in ("l4", "r4"):
        raise DeviceError("L4 and R4 are reserved for independent input.")
    if key == "rumble-ms":
        if (
            not value.isascii()
            or not value.isdecimal()
            or len(value) > 4
            or not 10 <= int(value) <= 2550
            or int(value) % 10
        ):
            raise DeviceError("Use 10 to 2550 ms in 10 ms steps.")
        value = str(int(value) // 10)
    if key == "deadzone-off" and value in ("0", "1"):
        return bytes((0x58, int(value)))
    if key not in FIELDS:
        raise DeviceError("Unknown setting or invalid switch value.")
    low, high, _ = FIELDS[key]
    if key.startswith("remap-"):
        if value not in (*BUTTONS, "none"):
            raise DeviceError("Choose a remappable button or none.")
        code = 255 if value == "none" else BUTTONS.index(value)
    elif key.startswith("curve-"):
        if value not in CURVES:
            raise DeviceError("Use linear, soft or fast for the response curve.")
        code = CURVES.index(value)
    else:
        if (
            not value.isascii()
            or not value.isdecimal()
            or len(value) > 3
            or not low <= int(value) <= high
        ):
            raise DeviceError(f"Use a whole number from {low} to {high} for {key}.")
        code = int(value)
    return bytes((0x54, tuple(FIELDS).index(key), code))


def checksum(data: bytes) -> bytes:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8408 if crc & 1 else 0)
    return crc.to_bytes(2, "big")


def _decode(field: str, value: int) -> Value:
    if field.startswith("remap-"):
        return "none" if value == 255 else BUTTONS[value]
    if field.startswith("curve-"):
        return CURVES[value]
    return value * 10 if field == "rumble-ms" else value


def _mapping(raw: bytes, slot: int) -> str:
    mask = int.from_bytes(raw, "little")
    if mask in (0, 0xFFFFFFFF, 1 << (25 + slot)):
        return "none"
    return "+".join(button for i, button in enumerate(MAPPINGS) if mask & (1 << i)) or "none"


def decode(record: bytes, stock: bytes) -> State:
    if len(record) != SIZE or len(stock) != 26:
        raise DeviceError("Incomplete controller settings.")
    saved = record[:5] == b"U2CS\x02" and record[-2:] == checksum(record[:-2])
    if saved:
        for key, value in zip(FIELDS, record[5:-2], strict=True):
            low, high, _ = FIELDS[key]
            if not low <= value <= high and not (key.startswith("remap-") and value == 255):
                saved = False
                break
    values = {
        key: _decode(key, record[5 + i] if saved else default)
        for i, (key, (_, _, default)) in enumerate(FIELDS.items())
    }
    values["ring"] = RING[stock[25]] if stock[25] < len(RING) else RING[0]
    values["deadzone-off"] = int(stock[6] == 1)
    for slot, paddle in enumerate(("r4", "l4")):
        pos = 9 + 4 * slot
        values[paddle] = _mapping(stock[pos + 8 : pos + 12], slot)
        values[f"cable-{paddle}"] = _mapping(stock[pos : pos + 4], slot)
    return {"record": "saved" if saved else "defaults", "values": values}


def _read(reader: usb.Reader) -> State:
    return decode(reader.read(SECTOR, SIZE), reader.read(STOCK_SETTINGS, 26))


def _check(info: firmware.FirmwareInfo) -> None:
    if (
        info["record_version"] != "1.09"
        or info["pending_update"]
        or info["app_sha256"] != firmware.TARGETS["custom"]
    ):
        raise DeviceError("Settings require custom 1.09 firmware with no pending update.")


def _check_storage(reader: usb.Reader) -> None:
    # The firmware erases the whole sector to save a 36-byte record
    sector = reader.read(SECTOR, SECTOR_SIZE)
    if sector == b"\xff" * SECTOR_SIZE:
        return
    if sector[:5] != b"U2CS\x02" or sector[SIZE:] != b"\xff" * (SECTOR_SIZE - SIZE):
        raise DeviceError("Unrecognized data in the settings sector. Nothing was sent.")


def _send(reader: usb.Reader, payload: bytes) -> None:
    packet = (b"\x81\x05\x00" + payload).ljust(64, b"\x00")
    if reader.channel.write(packet) != len(packet):
        raise DeviceError("Short settings write. Check the saved settings before retrying.")


def _verify(reader: usb.Reader, expected: dict[str, Value]) -> State:
    # Settings run every 100 ms and the ring is saved on the next 200 ms LED tick
    time.sleep(0.25)
    deadline = time.monotonic() + 1
    while True:
        state = _read(reader)
        values = state["values"]
        if state["record"] == "saved" and all(values.get(k) == v for k, v in expected.items()):
            return state
        if time.monotonic() >= deadline:
            raise DeviceError("Settings readback did not confirm the save. Check settings show.")
        time.sleep(0.05)


def run(
    operation: str, field: str, value: str, save: bool, file: Path | None
) -> State | dict[str, object]:
    if file is not None:
        if operation != "show":
            raise DeviceError("Only settings show can read a backup.")
        data = backup.verified_bytes(file)
        _check(firmware.snapshot_info(data))
        return decode(data[SECTOR : SECTOR + SIZE], data[STOCK_SETTINGS : STOCK_SETTINGS + 26])
    payload = command(field, value) if operation == "set" else b""
    with usb.controller() as reader:
        info = reader.inspect()
        _check(info)
        if operation == "show":
            return _read(reader)
        if save or operation in ("save", "reset"):
            _check_storage(reader)
        expected: dict[str, Value] = {}
        if operation == "set":
            _send(reader, payload)
            if not save:
                return {"status": "sent", "field": field, "value": value, "persistent": False}
            if field == "ring":
                expected[field] = RING[payload[1]]
            else:
                expected[field] = _decode(field, payload[-1])
        elif operation == "reset":
            expected = {key: _decode(key, default) for key, (_, _, default) in FIELDS.items()}
            expected.update(
                {
                    "ring": "normal",
                    "r4": "none",
                    "l4": "none",
                    "cable-l4": "none",
                    "cable-r4": "none",
                    "deadzone-off": 0,
                }
            )
            _send(reader, bytes((0x52, 0)))
        elif operation != "save":
            raise DeviceError("Unknown settings operation.")
        _send(reader, bytes((0x56 if operation == "reset" else 0x55,)))
        time.sleep(0.15)
        _send(reader, bytes((0x53,)))
        return _verify(reader, expected)
