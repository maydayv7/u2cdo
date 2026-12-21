"""Rehearse controller update reports against a private copy of the application"""

from typing import final

from . import DeviceError, boot_reports
from .boot_reports import BLOCK, ERASE, READ, RESTART, SECTOR, SECTORS, SIZE, WRITE, crc16
from .firmware import BASE, PAYLOAD_SIZE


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
    if reply is None or not boot_reports.acknowledged(packet, reply):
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
    erase = boot_reports.erase()
    if completed < SECTORS:
        _ = device.receive(erase, sectors=completed)
        return device
    _expect(device, erase)
    completed -= SECTORS

    for offset in range(0, PAYLOAD_SIZE, BLOCK):
        if not completed:
            return device
        data = target[offset : min(offset + BLOCK, PAYLOAD_SIZE)]
        _expect(device, boot_reports.write_block(offset, data))
        completed -= 1
    for offset in range(0, SIZE, BLOCK):
        if not completed:
            return device
        expected = target[offset : offset + BLOCK]
        _expect(device, boot_reports.read(BASE + offset, len(expected)), expected)
        completed -= 1
    if completed == 1:
        _ = device.receive(boot_reports.restart())
    elif completed:
        raise DeviceError("Unexpected step after simulated restart.")
    return device
