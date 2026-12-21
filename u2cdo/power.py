"""Keep the host awake during USB programming and readback"""

import os
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from typing import cast

from . import DeviceError


@contextmanager
def awake() -> Generator[None, None, None]:
    if os.name == "nt":
        import ctypes

        execution_state = ctypes.WinDLL("kernel32").SetThreadExecutionState
        execution_state.argtypes = [ctypes.c_uint32]
        execution_state.restype = ctypes.c_uint32
        continuous = 0x80000000
        previous = cast(int, execution_state(continuous | 1))
        if not previous:
            raise DeviceError("Windows could not prevent automatic sleep.")
        try:
            yield
        finally:
            _ = cast(int, execution_state(continuous | previous))
        return

    import select

    # The helper exits on EOF even if the flasher is killed
    command = [
        "systemd-inhibit",
        "--what=sleep",
        "--mode=block",
        "--no-ask-password",
        "--who=U2CDO",
        "--why=Updating controller firmware",
        sys.executable,
        "-I",
        "-S",
        "-c",
        "import sys\nprint('ready', flush=True)\nsys.stdin.buffer.read(1)",
    ]
    try:
        child = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
    except FileNotFoundError:
        print("systemd-inhibit unavailable. Keep the computer awake manually.", file=sys.stderr)
        yield
        return
    with child:
        if child.stdout is None or not select.select([child.stdout], [], [], 5)[0]:
            child.terminate()
            raise DeviceError("Timed out waiting for sleep prevention.")
        if child.stdout.readline() != b"ready\n":
            raise DeviceError("The system refused sleep prevention. No update started.")
        yield
