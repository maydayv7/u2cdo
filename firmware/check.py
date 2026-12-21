"""Cross-check the linked TC32 output against the CLI's firmware layout"""

import sys
from pathlib import Path

from u2cdo import firmware, plan


def check(directory: Path) -> None:
    capacity = firmware.BASE + firmware.PAYLOAD_SIZE - plan.OUTPUT
    for name in ("ignore_output", "bounded_rumble"):
        code = (directory / f"{name}.bin").read_bytes()
        listing = (directory / f"{name}.dis").read_text()
        if not 0 < len(code) <= capacity:
            raise SystemExit(f"{name} does not fit the {capacity}-byte output slot")
        if f"{plan.OUTPUT:08x} <{name}>:" not in listing:
            raise SystemExit(f"{name} must start at {plan.OUTPUT:#x}")
        if name == "ignore_output" and code != plan.NO_RUMBLE:
            raise SystemExit("The input-only callback differs from the CLI profile")
        if name == "bounded_rumble" and "fa68 <motor_set>" not in listing:
            raise SystemExit("The rumble callback must call the stock 1.09 motor setter")
        print(f"{name} uses {len(code)}/{capacity} bytes at {plan.OUTPUT:#x}")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
