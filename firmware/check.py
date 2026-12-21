"""Cross-check the linked TC32 output against the CLI's firmware layout"""

import sys
from pathlib import Path

from hidtools.hid import ReportDescriptor

from u2cdo import firmware, paddles, patches


def check_rumble(directory: Path, descriptor: ReportDescriptor) -> None:
    fields = [f for f in descriptor.output_reports[3].fields if not f.is_const]
    expected = [
        (0xF0097, 8, 4),
        *((0xF0070, bit, 8) for bit in (16, 24, 32, 40)),
        (0xF0050, 48, 8),
        (0xF00A7, 56, 8),
        (0xF007C, 64, 8),
    ]
    if [(f.usage, f.start, f.size) for f in fields] != expected:
        raise SystemExit("The HID effect fields do not match the rumble callback")

    samples = (directory / "output.samples").read_bytes()
    cases = [(mask, hold) for mask in range(16) for hold in (0, 10, 255)]
    if len(samples) != len(cases) * 11:
        raise SystemExit("Unexpected rumble sample count")
    for index, case in enumerate(cases):
        i = index * 11
        packet = [3, *samples[i : i + 8]]
        mask, _, _, left, right, hold, _, _ = (int(f.get_values(packet)[0]) for f in fields)
        if (mask, hold) != case:
            raise SystemExit(f"Unexpected rumble mask or duration in sample {index}")
        strong = (min(left, 100) * 255 + 50) // 100 if mask & 2 else 0
        weak = (min(right, 100) * 255 + 50) // 100 if mask & 1 else 0
        motors = (strong, weak, hold) if hold and (strong or weak) else (0, 0, 1)
        if samples[i + 8 : i + 11] != bytes(motors):
            raise SystemExit(f"Unexpected motor output for mask {mask} and duration {hold}")


def check_report_map(directory: Path) -> None:
    data = (directory / "report_map.bin").read_bytes()
    start, end = patches.REPORT_MAP
    if not 0 < len(data) <= end - start:
        raise SystemExit("The HID report map exceeds the 1.09 slot")

    descriptor = ReportDescriptor.from_bytes(data)
    if (
        set(descriptor.input_reports) != {1}
        or set(descriptor.output_reports) != {3}
        or descriptor.feature_reports
    ):
        raise SystemExit("Expected only input report 1 and output report 3")
    gamepad = descriptor.input_reports[1]
    if gamepad.size != 20 or descriptor.output_reports[3].size != 9:
        raise SystemExit("Unexpected HID report length including the report ID")
    check_rumble(directory, descriptor)

    # HID bit offsets include the report ID prepended by the host
    fields = {f.usage: (f.start, f.size) for f in gamepad.fields if not f.is_const}
    expected = {
        0x10030: (8, 16),
        0x10031: (24, 16),
        0x10032: (40, 16),
        0x10035: (56, 16),
        0x200C5: (72, 10),
        0x200C4: (88, 10),
        0x10039: (104, 4),
        0xC00B2: (128, 1),
        0xC0085: (136, 8),
        0xC0099: (144, 4),
    }
    for button, bit in enumerate((112, 113, 115, 116, 118, 119, 122, 123, 125, 126, 124), 1):
        expected[0x90000 + button] = (bit, 1)
    for paddle in range(4):
        expected[0x90015 + paddle] = (152 + paddle, 1)
    if fields != expected:
        raise SystemExit("The HID fields do not match the input packer")

    buttons = [f for f in gamepad.fields if f.usage >> 16 == 9 and not f.is_const]
    if any(f.application != 0x10005 for f in buttons):
        raise SystemExit("Buttons must belong to the gamepad collection")
    samples = (directory / "input.samples").read_bytes()
    # L4 is button 23, R4 is 21, and the chord includes A and LB
    presses = ((), (23,), (), (21,), (), (21, 23), (), (1, 5, 21, 23))
    if len(samples) != 19 * len(presses):
        raise SystemExit("Unexpected Bluetooth sample count from the input packer")
    packets: list[bytes] = []
    for i, wanted in enumerate(presses):
        packet = [1, *samples[19 * i : 19 * (i + 1)]]
        packets.append(bytes(packet))
        actual = tuple(f.usage & 0xFFFF for f in buttons if f.get_values(packet)[0])
        if actual != wanted:
            raise SystemExit(f"HID sample {i} decoded as {actual}, expected {wanted}")
    _ = paddles.check_reports(packets[:-1], lambda _: None)
    print(f"report_map uses {len(data)}/{end - start} bytes at {start:#x}")


def check_input(directory: Path) -> None:
    start, end = patches.INPUT_PACKER
    code = (directory / "input.bin").read_bytes()
    listing = (directory / "controller.dis").read_text()
    if not 0 < len(code) <= end - start or f"{start:08x} <send_input>:" not in listing:
        raise SystemExit("Input packer does not match the 1.09 slot")
    if "1458c <notify_input>" not in listing or "1abc <finish_input>" not in listing:
        raise SystemExit("Input packer must use the 1.09 Bluetooth notification routines")
    print(f"input uses {len(code)}/{end - start} bytes at {start:#x}")


def check_output(directory: Path) -> None:
    capacity = firmware.BASE + firmware.PAYLOAD_SIZE - patches.OUTPUT
    code = (directory / "rumble.bin").read_bytes()
    listing = (directory / "controller.dis").read_text()
    if not 0 < len(code) <= capacity or f"{patches.OUTPUT:08x} <rumble>:" not in listing:
        raise SystemExit("Rumble callback does not match the 1.09 slot")
    callback = listing.split("<rumble>:", 1)[1].split("\n\n", 1)[0]
    if "<game_motor>" not in callback or "<motor_set>" in callback:
        raise SystemExit("The rumble callback must use the USB settings")
    for address, name in (
        (0xA2DC, "two_sweeps"),
        (0xA480, "idle_task"),
        (0xA484, "rest_main_poll"),
        (0xA4AE, "stall_hook"),
        (0xB5C0, "battery_pct"),
        (0xDCE6, "game_motor"),
        (0xEAF4, "game_motor"),
    ):
        if not any(
            line.strip().startswith(f"{address:x}:") and f"<{name}>" in line
            for line in listing.splitlines()
        ):
            raise SystemExit(f"Missing {name} hook at {address:#x}")
    print(f"rumble uses {len(code)}/{capacity} bytes at {patches.OUTPUT:#x}")


if __name__ == "__main__":
    output = Path(sys.argv[1])
    check_input(output)
    check_report_map(output)
    check_output(output)
