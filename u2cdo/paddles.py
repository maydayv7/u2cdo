"""Read independent paddle presses from the Bluetooth gamepad collection"""

import os
import sys
import time
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager

from . import DeviceError
from .devices import devices, hid_module

L4 = 4
R4 = 1
STEPS = (
    (0, "Release all buttons and move a stick."),
    (L4, "Press L4 alone."),
    (0, "Release L4."),
    (R4, "Press R4 alone."),
    (0, "Release R4."),
    (L4 | R4, "Hold L4 and R4 together."),
    (0, "Release both paddles."),
)


def check_reports(reports: Iterable[bytes], prompt: Callable[[str], None]) -> dict[str, object]:
    step = 0
    count = 0
    prompt(STEPS[step][1])
    for data in reports:
        if len(data) != 20 or data[0] != 1:
            raise DeviceError("Expected Bluetooth input report 1 with a 19-byte payload.")
        count += 1
        if data[17]:
            raise DeviceError("An active onboard profile can hide independent paddle input.")
        if data[18] or data[19] & ~(L4 | R4):
            raise DeviceError("Unexpected trigger lock or paddle bits in the Bluetooth report.")
        if any(data[13:17]):
            raise DeviceError(
                "An ordinary button or D-pad press was detected. Check onboard remaps."
            )
        mask, wanted = data[19], STEPS[step][0]
        if mask != wanted:
            if wanted in (L4, R4) and mask:
                raise DeviceError(f"Unexpected paddle input. {STEPS[step][1]}")
            continue
        step += 1
        if step == len(STEPS):
            return {
                "transport": "bluetooth",
                "reports": count,
                "l4": True,
                "r4": True,
                "together": True,
                "released": True,
            }
        prompt(STEPS[step][1])
    raise DeviceError(f"Paddle check timed out after {count} reports. {STEPS[step][1]}")


@contextmanager
def _reader() -> Generator[Callable[[], bytes], None, None]:
    found = devices()
    pads = [device for device in found if device.paddle_input]
    if len(pads) != 1 or any(device.mode != "bluetooth-xbox-candidate" for device in found):
        raise DeviceError(
            "Connect one Ultimate 2C running custom firmware over Bluetooth and unplug USB and the receiver."
        )
    pad = pads[0]
    if pad.accessible is False:
        raise DeviceError("The Bluetooth HID interface is not readable. Check device permissions.")
    if sys.platform == "win32":
        device = hid_module().device()
        try:
            device.open_path(os.fsencode(pad.path))
            if device.set_nonblocking(1) != 0:
                raise DeviceError("Could not enable nonblocking gamepad reads.")
            yield lambda: bytes(device.read(64))
        finally:
            device.close()
    else:
        fd = os.open(pad.path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:

            def read() -> bytes:
                try:
                    data = os.read(fd, 64)
                except BlockingIOError:
                    return b""
                if not data:
                    raise DeviceError("The controller disconnected during the paddle check.")
                return data

            yield read
        finally:
            os.close(fd)


def _reports(read: Callable[[], bytes], duration: int) -> Generator[bytes, None, None]:
    end = time.monotonic() + duration
    while time.monotonic() < end:
        data = read()
        if data:
            yield data
        else:
            time.sleep(0.005)


def check_paddles(duration: int) -> dict[str, object]:
    def prompt(message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    try:
        with _reader() as read:
            return check_reports(_reports(read, duration), prompt)
    except OSError:
        raise DeviceError(
            "Could not read Bluetooth HID reports. Check the connection and close other controller tools."
        ) from None
