import os
import sys
from pathlib import Path


class DeviceError(Exception):
    pass


def data_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "u2cdo"
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "u2cdo"
