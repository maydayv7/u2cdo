import os
import re
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired

from . import DeviceError
from .firmware import BASE, FLASH_SIZE, SnapshotInfo, snapshot_info

if TYPE_CHECKING:
    from .usb import Reader


class Verification(SnapshotInfo):
    checksum: str
    unit_check: NotRequired[str]


class SavedBackup(Verification):
    backup: str
    passes: int


def data_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "u2cdo"
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "u2cdo"


def checksum(path: Path) -> str:
    ledger = path.with_name("SHA256SUMS")
    if not ledger.is_file():
        raise DeviceError(
            "Missing SHA256SUMS. Supply an independent --sha256 or use inspect --file."
        )
    hashes: list[str] = []
    for line in ledger.read_text(encoding="utf-8-sig").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line)
        if match and match[2] == path.name:
            hashes.append(match[1].lower())
    if len(set(hashes)) != 1:
        raise DeviceError("Missing or conflicting SHA256SUMS entries for this backup.")
    return hashes[0]


def load(path: Path) -> bytes:
    with path.open("rb") as source:
        data = source.read(FLASH_SIZE + 1)
    if len(data) != FLASH_SIZE or len(set(data)) == 1:
        raise DeviceError("Expected a non-blank, 524288-byte full controller backup.")
    return data


def verified_bytes(path: Path, expected: str | None = None) -> bytes:
    data = load(path)
    digest = checksum(path) if expected is None else expected.lower()
    if not re.fullmatch("[0-9a-f]{64}", digest) or sha256(data).hexdigest() != digest:
        raise DeviceError("Full backup checksum mismatch. Preserve the original file.")
    return data


def has_unit_markers(data: bytes) -> bool:
    return (
        len(data) == FLASH_SIZE
        and len(set(data[:BASE])) > 1
        and data[0x76000:0x76006] not in (bytes(6), b"\xff" * 6)
    )


def unit_matches(first: bytes, second: bytes) -> bool:
    if not has_unit_markers(first) or not has_unit_markers(second):
        return False
    # Pairing advances the low 24 address bits and can initialize the rest of the sector
    a = first[0x76000:0x77000]
    b = second[0x76000:0x77000]
    delta = (int.from_bytes(a[:3], "little") - int.from_bytes(b[:3], "little")) % (1 << 24)
    return (
        first[:BASE] == second[:BASE]
        and a[3:6] == b[3:6]
        and min(delta, (1 << 24) - delta) <= 0x1000
        and (a[7:] == b[7:] or all(x == 255 for x in a[7:]) or all(x == 255 for x in b[7:]))
    )


def validate_for_plan(data: bytes) -> None:
    info = snapshot_info(data)
    if info["pending_update"]:
        raise DeviceError("A backup has a pending update. Cannot plan a change.")
    if info["record_version"] != "1.09" or info["patches"] is None:
        raise DeviceError("Expected a recognized 1.09 controller application and update record.")
    if not has_unit_markers(data):
        raise DeviceError("Missing bootloader or controller address markers.")


def verify(path: Path, expected: str | None = None, against: Path | None = None) -> Verification:
    data = verified_bytes(path, expected)
    result: Verification = {"checksum": "matched", **snapshot_info(data)}
    if against is not None:
        if not unit_matches(data, verified_bytes(against)):
            raise DeviceError("The backups do not have matching controller identifiers.")
        result["unit_check"] = "consistent"
    return result


def create(
    reader: "Reader",
    progress: Callable[[int, int, int], None] | None = None,
    root: Path | None = None,
) -> SavedBackup:
    root = (root or data_dir()) / "backups"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    passes: list[bytes] = []
    for number in (1, 2):

        def update(done: int, size: int, number: int = number) -> None:
            if progress:
                progress(number, done, size)

        passes.append(reader.read(0, FLASH_SIZE, update))
    data, second = passes
    if len(data) != FLASH_SIZE or len(set(data)) == 1 or data != second:
        raise DeviceError("Full flash reads were incomplete or differed. No backup saved.")
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    # Keep partial backups hidden until the saved copy passes verification
    with tempfile.TemporaryDirectory(dir=root, prefix=".partial-") as tmp:
        path = Path(tmp) / f"controller-{stamp}.bin"
        digest = sha256(data).hexdigest()
        for file, content in [
            (path, data),
            (path.with_name("SHA256SUMS"), f"{digest}  {path.name}\n".encode()),
        ]:
            with file.open("xb") as stream:
                if os.name == "posix":
                    os.fchmod(stream.fileno(), 0o600)
                _ = stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
        info = verify(path)
        dest = root / f"{stamp}-{path.parent.name.removeprefix('.partial-')}"
        _ = path.parent.rename(dest)
    return {"backup": str(dest / path.name), "passes": 2, **info}
