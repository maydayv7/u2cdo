"""Read-only checks for a controller already in USB update mode"""

import sys
from pathlib import Path

from . import DeviceError, boot_reports, firmware, plan, usb
from .devices import RECEIVER
from .firmware import BASE, CONTROLLER_ID, END, FLASH_SIZE, RECORD

# Identity requests ask for four bytes and receive a two-byte product ID
IDENTIFY = bytes.fromhex("05 08 00 00 00 04 00 00 00 04").ljust(64, b"\0")
RECEIVER_SIZE = 0x20000


def output_report(request: bytes) -> bytes:
    # Windows HIDAPI needs a zero report ID on unnumbered output
    return b"\0" + request if sys.platform == "win32" else request


def _query(channel: usb.Channel, request: bytes, size: int) -> bytes:
    def matches(reply: bytes) -> bool:
        return (
            18 + size <= len(reply) <= 64
            and reply[:3] == b"\0\x05\0"
            and reply[4:6] == request[1:3]
            and int.from_bytes(reply[6:8], "little") == size
            and reply[14:18] == request[13:17]
        )

    reply = usb.exchange(channel, output_report(request), matches, timeout=1.0)
    if reply is None:
        raise DeviceError(
            "No matching bootloader reply. Check the USB cable and close other tools."
        )
    return reply[18 : 18 + size]


def _identify(channel: usb.Channel) -> None:
    product = int.from_bytes(_query(channel, IDENTIFY, 2), "little")
    if product == RECEIVER[1]:
        raise DeviceError(
            "The update interface belongs to the receiver. Connect only the controller."
        )
    if product != CONTROLLER_ID:
        raise DeviceError("Unrecognized bootloader identity. Cannot verify the controller.")


def _read(channel: usb.Channel, address: int, size: int) -> bytes:
    return _query(channel, boot_reports.read(address, size), size)


def verify_range(channel: usb.Channel, address: int, expected: bytes) -> None:
    for offset in range(0, len(expected), usb.CHUNK):
        block = expected[offset : offset + usb.CHUNK]
        if _read(channel, address + offset, len(block)) != block:
            raise DeviceError(f"Application readback failed at {address + offset:#x}.")


def check_identity(channel: usb.Channel, saved: bytes) -> None:
    _identify(channel)
    header = _read(channel, 0, 16)
    # A receiver wraps around to the start of flash at 128 KiB
    if header == _read(channel, RECEIVER_SIZE, 16):
        raise DeviceError("Possible receiver detected. Flash addresses repeat at 128 KiB.")
    if header != saved[:16]:
        raise DeviceError("The bootloader differs from the backup.")
    record = _read(channel, RECORD, 36)
    if firmware.pending_update(record):
        raise DeviceError("The controller has a pending update.")
    if record != saved[RECORD : RECORD + len(record)]:
        raise DeviceError("The update record differs from the backup.")


def verify(
    channel: usb.Channel,
    saved: bytes,
    progress: usb.Progress | None = None,
    *,
    allow_application_change: bool = False,
) -> bytes:
    if len(saved) != FLASH_SIZE:
        raise DeviceError("Expected a full controller image.")
    check_identity(channel, saved)
    actual = bytearray()
    for start in range(0, FLASH_SIZE, usb.CHUNK):
        end = min(start + usb.CHUNK, FLASH_SIZE)
        chunk = _read(channel, start, end - start)
        if not allow_application_change and chunk != saved[start:end]:
            raise DeviceError(f"Controller data differs from the expected image at {start:#x}.")
        actual.extend(chunk)
        if progress and (end % 16384 < usb.CHUNK or end == FLASH_SIZE):
            progress(end, FLASH_SIZE)
    _identify(channel)
    image = bytes(actual)
    if image[:BASE] != saved[:BASE] or image[END:] != saved[END:]:
        raise DeviceError("Protected controller data differs from the backup.")
    return image


def check(current: Path, progress: usb.Progress | None = None) -> dict[str, object]:
    saved = plan.checked_snapshot(current)
    with usb.interface(update_mode=True) as channel:
        _ = verify(channel, saved, progress)

    return {
        "mode": "update-mode",
        "identity": "controller",
        "backup": "matched",
        "verified_bytes": FLASH_SIZE,
        **firmware.snapshot_info(saved),
    }
