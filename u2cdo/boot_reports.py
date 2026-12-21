"""Unnumbered 64-byte controller bootloader reports"""

from collections.abc import Iterator

from . import DeviceError
from .firmware import BASE, END, FLASH_SIZE, PAYLOAD_SIZE

SECTOR = 4096
BLOCK = 46
SIZE = END - BASE
SECTORS = SIZE // SECTOR
WRITE, ERASE, READ, RESTART = 3, 4, 5, 7


def crc16(data: bytes) -> int:
    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return value


def _report(command: int, address: int, parameter: int, data: bytes = b"") -> bytes:
    length = parameter if command == READ else len(data)
    checksum = crc16(data) if data else 0
    header = (
        b"\x05"
        + command.to_bytes(2, "little")
        + bytes(2)
        + length.to_bytes(2, "little")
        + checksum.to_bytes(2, "little")
        + parameter.to_bytes(4, "little")
        + address.to_bytes(4, "little")
    )
    return (header + data).ljust(64, b"\0")


def erase() -> bytes:
    return _report(ERASE, BASE, SIZE)


def write_ranges(target: bytes) -> Iterator[tuple[int, int]]:
    if len(target) != SIZE:
        raise DeviceError("Invalid application size.")
    # The bootloader expects the original payload length even for code in the last sector
    for offset in range(0, PAYLOAD_SIZE, BLOCK):
        yield offset, min(offset + BLOCK, PAYLOAD_SIZE)
    for offset in range(PAYLOAD_SIZE, SIZE, BLOCK):
        end = min(offset + BLOCK, SIZE)
        if target[offset:end] != b"\xff" * (end - offset):
            yield offset, end


def write_block(offset: int, data: bytes) -> bytes:
    start, end = (0, PAYLOAD_SIZE) if offset < PAYLOAD_SIZE else (PAYLOAD_SIZE, SIZE)
    if (
        not start <= offset < end
        or (offset - start) % BLOCK
        or len(data) != min(BLOCK, end - offset)
    ):
        raise DeviceError("Invalid application write block.")
    return _report(WRITE, BASE + offset, PAYLOAD_SIZE, data)


def read(address: int, length: int) -> bytes:
    if not 1 <= length <= BLOCK or address < 0 or address + length > FLASH_SIZE:
        raise ValueError("Invalid bootloader read range.")
    return _report(READ, address, length)


def restart() -> bytes:
    return _report(RESTART, 0, 0)


def matches_command(request: bytes, reply: bytes) -> bool:
    return (
        len(reply) == 64
        and reply[:4] == b"\0\x05\0\0"
        and reply[4:6] == request[1:3]
        and reply[14:18] == request[13:17]
    )


def acknowledged(request: bytes, reply: bytes) -> bool:
    return matches_command(request, reply) and reply[6:14] == request[5:13]
