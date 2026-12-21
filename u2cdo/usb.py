import os
import sys
import time
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager, nullcontext
from typing import Protocol, cast, final

from . import DeviceError
from .devices import Device, boot_target, devices, hid_module, usb_target
from .firmware import BASE, END, FLASH_SIZE, RECORD, FirmwareInfo, describe

CHUNK = 46
type Progress = Callable[[int, int], None]


class Channel(Protocol):
    def write(self, report: bytes, /) -> int: ...
    def read(self, size: int, timeout_ms: int, /) -> bytes | list[int]: ...


def exchange(
    channel: Channel,
    request: bytes,
    accept: Callable[[bytes], bool],
    *,
    timeout: float = 0.5,
) -> bytes | None:
    # Only running firmware reads and bootloader reads or identification can be retried
    running_read = len(request) == 64 and request[:4] == b"\x81\x05\x05\0"
    prefix = b"\0" if sys.platform == "win32" else b""
    boot_read = len(request) == 64 + len(prefix) and request.startswith(
        (prefix + b"\x05\x05\0", prefix + b"\x05\x08\0")
    )
    if not (running_read or boot_read):
        raise DeviceError("USB exchange only accepts read-only requests.")
    for _ in range(3):
        if channel.write(request) != len(request):
            raise DeviceError("Short USB request. Check the data cable.")
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            reply = bytes(channel.read(64, max(1, int(1000 * remaining))))
            if not reply:
                break
            if accept(reply):
                return reply
    return None


@final
class LinuxHID:
    def __init__(self, path: str):
        import fcntl

        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.close()
            raise DeviceError("USB interface is busy. Close other controller tools.") from None

    def write(self, report: bytes) -> int:
        return os.write(self.fd, report)

    def read(self, size: int, timeout_ms: int) -> bytes:
        import select

        if not select.select([self.fd], [], [], timeout_ms / 1000)[0]:
            return b""
        try:
            data = os.read(self.fd, size)
        except BlockingIOError:
            return b""
        if not data:
            raise DeviceError("Controller disconnected during read.")
        return data

    def close(self) -> None:
        os.close(self.fd)


@final
class Reader:
    def __init__(self, channel: Channel):
        self.channel = channel

    def _chunk(self, address: int, size: int) -> bytes:
        report = bytearray(64)
        report[:3] = b"\x81\x05\x05"
        report[6:8] = size.to_bytes(2, "little")
        report[14:18] = address.to_bytes(4, "little")
        request = bytes(report)

        def matches(reply: bytes) -> bool:
            return (
                len(reply) >= 18 + size
                and reply[:3] == b"\x02\x05\x00"
                and reply[4] == 5
                and reply[6:8] == request[6:8]
                and reply[14:18] == request[14:18]
            )

        reply = exchange(self.channel, request, matches)
        if reply is None:
            raise DeviceError(
                f"No valid USB read reply at {address:#x}. Check the cable and close other tools."
            )
        return reply[18 : 18 + size]

    def read(self, start: int, size: int, progress: Progress | None = None) -> bytes:
        if start < 0 or size < 1 or start + size > FLASH_SIZE:
            raise ValueError("Read outside controller flash.")
        data = bytearray()
        while len(data) < size:
            data.extend(self._chunk(start + len(data), min(CHUNK, size - len(data))))
            if progress and (len(data) % 16384 < CHUNK or len(data) == size):
                progress(len(data), size)
        return bytes(data)

    def check_controller(self) -> None:
        # A paired receiver can present the same VID/PID and vendor collection
        header = self.read(0x10000, 16)
        if header in (b"\xff" * 16, bytes(16)):
            raise DeviceError(
                "Possible paired receiver or blank firmware. Connect the controller directly."
            )

    def inspect(self, progress: Progress | None = None) -> FirmwareInfo:
        return describe(self.read(BASE, END - BASE, progress), self.read(RECORD, 52))


@contextmanager
def windows_lock() -> Generator[None, None, None]:
    import ctypes

    # Separate checkouts and portable copies must share one USB lock
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    create.restype = ctypes.c_void_p
    close = kernel.CloseHandle
    close.argtypes = [ctypes.c_void_p]
    close.restype = ctypes.c_int
    handle = cast(int | None, create(None, False, r"Global\U2CDO.USB"))
    if not handle:
        raise DeviceError(f"Windows could not lock USB (error {ctypes.get_last_error()}).")
    try:
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            raise DeviceError("Another U2CDO process is using USB.")
        yield
    finally:
        _ = cast(int, close(handle))


@contextmanager
def connection(*, update_mode: bool) -> Generator[tuple[Channel, Device], None, None]:
    with windows_lock() if os.name == "nt" else nullcontext():
        select_target = boot_target if update_mode else usb_target
        target = select_target(devices())
        if sys.platform == "win32":
            channel = hid_module().device()
            try:
                channel.open_path(os.fsencode(target.path))
            except OSError:
                channel.close()
                raise
        else:
            channel = LinuxHID(os.fsdecode(target.path))
        with closing(channel):
            if select_target(devices()) != target:
                raise DeviceError("The connected interfaces changed. Retry with one controller.")
            yield channel, target


def check_boot_target(target: Device) -> None:
    if boot_target(devices()) != target:
        raise DeviceError("The update interface changed during verification.")


@contextmanager
def interface(*, update_mode: bool = False) -> Generator[Channel, None, None]:
    with connection(update_mode=update_mode) as (channel, target):
        yield channel
        if update_mode:
            check_boot_target(target)


@contextmanager
def controller() -> Generator[Reader, None, None]:
    with interface() as channel:
        reader = Reader(channel)
        reader.check_controller()
        yield reader
