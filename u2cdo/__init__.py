import os
from pathlib import Path


class DeviceError(Exception):
    pass


def data_dir() -> Path:
    source = Path(__file__).resolve().parents[1]
    if source.name == "runtime" and (source.parent / "u2cdo.cmd").is_file():
        return source.parent / "store"

    # Nix installs the CLI outside the checkout
    cwd = Path.cwd()
    for root in (source, cwd, *cwd.parents):
        if (root / "pyproject.toml").is_file() and (root / "u2cdo" / "__init__.py").is_file():
            return root / "store"
    raise DeviceError("Run from the U2CDO checkout or the extracted Windows bundle to use store.")


def private_dir(root: Path, name: str) -> Path:
    for path in (root, root / name):
        if path.is_symlink() or path.is_junction():
            raise DeviceError(f"Refusing to store private data through a link at {path}.")
        path.mkdir(mode=0o700, exist_ok=True)
    return root / name


def write_private(path: Path, data: bytes) -> None:
    with path.open("xb") as stream:
        if os.name == "posix":
            os.fchmod(stream.fileno(), 0o600)
        _ = stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if path.read_bytes() != data:
        raise DeviceError(f"Could not verify the saved copy of {path.name}.")


def sync_directories(*paths: Path) -> None:
    if os.name != "posix":
        return
    for path in paths:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
