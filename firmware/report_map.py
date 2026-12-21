"""HID report map for the experimental Bluetooth paddle layout"""

import sys
from pathlib import Path

INPUT = (
    "05 01 09 05 a1 01 85 01",  # Gamepad, input report 1
    "15 00 27 ff ff 00 00 75 10 95 04 09 30 09 31 09 32 09 35 81 02",
    # Two 10-bit triggers in separate 16-bit words
    "05 02 26 ff 03 95 01",
    "09 c5 75 0a 81 02 75 06 81 03",
    "09 c4 75 0a 81 02 75 06 81 03",
    # Hat positions 1 through 8, with 0 reserved for neutral
    "05 01 09 39 15 01 25 08 46 3b 01 66 14 00 75 04 81 42",
    "45 00 65 00 15 00 25 01 81 03",
    # Keep the gaps in the Xbox bitmap without advertising unused buttons
    "05 09 75 01",
    "09 01 09 02 95 02 81 02 95 01 81 03",
    "09 03 09 04 95 02 81 02 95 01 81 03",
    "09 05 09 06 95 02 81 02 81 03",
    "09 07 09 08 09 0b 09 09 09 0a 95 05 81 02 95 01 81 03",
    # Share, active profile and trigger locks
    "05 0c 09 b2 81 02 75 07 81 03",
    "09 85 25 03 75 08 81 02",
    "09 99 25 0f 75 04 81 02 81 03",
    # Right, right lower, left, left lower
    "05 09 19 15 29 18 25 01 75 01 95 04 81 02 81 03",
)

OUTPUT = (
    "05 0f 09 21 85 03 a1 02",  # Effect parameters, output report 3
    "09 97 25 0f 75 04 95 01 91 02 91 03",  # Motor mask
    "09 70 25 64 75 08 95 04 91 02",  # Magnitudes
    "26 ff 00 95 01 66 01 10 55 0e",  # Time in 10 ms ticks
    "09 50 91 02 09 a7 91 02",
    "65 00 55 00 09 7c 91 02 c0 c0",  # Loop count
)

if __name__ == "__main__":
    _ = Path(sys.argv[1]).write_bytes(bytes.fromhex(" ".join(INPUT + OUTPUT)))
