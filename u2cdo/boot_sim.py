"""Rehearse controller update reports against a private copy of the application"""

from typing import final

from . import DeviceError
from .firmware import BASE, END, PAYLOAD_SIZE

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


@final
class VirtualBootloader:
    def __init__(self, application: bytes):
        if len(application) != SIZE:
            raise DeviceError("Invalid virtual application size.")
        self.app = bytearray(application)
        self.requests = 0
        self.erased = 0
        self.written = 0
        self.verified = 0
        self.restarted = False

    def receive(self, packet: bytes, *, sectors: int = SECTORS) -> bytes | None:
        if self.restarted or len(packet) != 64 or packet[0] != 5 or any(packet[3:5]):
            raise DeviceError("Invalid simulated bootloader report.")
        command = int.from_bytes(packet[1:3], "little")
        length = int.from_bytes(packet[5:7], "little")
        checksum = int.from_bytes(packet[7:9], "little")
        parameter = int.from_bytes(packet[9:13], "little")
        address = int.from_bytes(packet[13:17], "little")

        if command != WRITE and (checksum or any(packet[17:])):
            raise DeviceError("Unexpected simulated bootloader data.")
        self.requests += 1
        payload = b""
        if command == ERASE:
            if (
                self.erased
                or address != BASE
                or parameter != SIZE
                or length
                or not 1 <= sectors <= SECTORS
            ):
                raise DeviceError("Invalid simulated erase.")
            self.erased = sectors
            self.app[: sectors * SECTOR] = b"\xff" * (sectors * SECTOR)
            if sectors < SECTORS:
                return None
        elif command == WRITE:
            if (
                self.erased != SECTORS
                or address != BASE + self.written
                or parameter != PAYLOAD_SIZE
                or not length
                or length != min(BLOCK, PAYLOAD_SIZE - self.written)
                or any(packet[17 + length :])
            ):
                raise DeviceError("Invalid simulated write.")
            data = packet[17 : 17 + length]
            if checksum != crc16(data):
                raise DeviceError("Simulated write checksum mismatch.")
            for i, byte in enumerate(data, self.written):
                self.app[i] &= byte
            self.written += length
        elif command == READ:
            if (
                self.written != PAYLOAD_SIZE
                or address != BASE + self.verified
                or not length
                or length != parameter
                or length != min(BLOCK, SIZE - self.verified)
            ):
                raise DeviceError("Invalid simulated verification read.")
            payload = bytes(self.app[self.verified : self.verified + length])
            self.verified += length
        elif command == RESTART:
            if self.verified != SIZE or address or length or parameter:
                raise DeviceError("Invalid simulated restart.")
            self.restarted = True
            return None
        else:
            raise DeviceError("Unknown simulated bootloader command.")
        header = b"\0\x05\0\0" + packet[1:3] + packet[5:17]
        return (header + payload).ljust(64, b"\0")


def _expect(device: VirtualBootloader, packet: bytes, expected: bytes = b"") -> None:
    reply = device.receive(packet)
    if (
        reply is None
        or len(reply) != 64
        or reply[:4] != b"\0\x05\0\0"
        or reply[4:6] != packet[1:3]
        or reply[6:18] != packet[5:17]
    ):
        raise DeviceError("Missing or invalid simulated bootloader reply.")
    if reply[18 : 18 + len(expected)] != expected:
        raise DeviceError("Simulated bootloader readback failed. Restart blocked.")


def replay(application: bytes, target: bytes, completed: int) -> VirtualBootloader:
    device = VirtualBootloader(application)
    if len(target) != SIZE or completed < 0:
        raise DeviceError("Invalid simulated bootloader replay.")
    if not completed:
        return device

    # The bootloader receives one erase request even when power fails mid-erase
    erase = _report(ERASE, BASE, SIZE)
    if completed < SECTORS:
        _ = device.receive(erase, sectors=completed)
        return device
    _expect(device, erase)
    completed -= SECTORS

    for offset in range(0, PAYLOAD_SIZE, BLOCK):
        if not completed:
            return device
        data = target[offset : min(offset + BLOCK, PAYLOAD_SIZE)]
        _expect(device, _report(WRITE, BASE + offset, PAYLOAD_SIZE, data))
        completed -= 1
    for offset in range(0, SIZE, BLOCK):
        if not completed:
            return device
        expected = target[offset : offset + BLOCK]
        _expect(device, _report(READ, BASE + offset, len(expected)), expected)
        completed -= 1
    if completed == 1:
        _ = device.receive(_report(RESTART, 0, 0))
    elif completed:
        raise DeviceError("Unexpected step after simulated restart.")
    return device
