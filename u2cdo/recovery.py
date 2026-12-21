"""Keep live recovery records separate from offline rehearsals"""

import json
import os
import tempfile
from hashlib import sha256
from pathlib import Path
from typing import cast

from . import DeviceError, data_dir, plan, simulation
from .firmware import BASE, END, TARGETS

FORMAT = "u2cdo-offline-recovery-v1"


def _encode(prepared: plan.Prepared, cut: str, checkpoint: simulation.Checkpoint) -> bytes:
    fields: dict[str, object] = {
        "format": FORMAT,
        "profile": prepared.details["profile"],
        "target_app_sha256": prepared.details["target_app_sha256"],
        "current_sha256": checkpoint.backup_hash.hex(),
        "original_sha256": prepared.original_hash,
        "interruption": cut,
        "completed_steps": checkpoint.completed,
        "interrupted_sha256": checkpoint.interrupted_hash.hex(),
    }
    return _pack(fields)


def _pack(fields: dict[str, object]) -> bytes:
    body = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    return sha256(body).hexdigest().encode() + b"\n" + body + b"\n"


def _sync_directory(path: Path) -> None:
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _save(record: bytes, *, hardware: bool = False) -> Path:
    root = data_dir() / "recovery"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix=".partial-") as tmp:
        path = Path(tmp) / ("flash.record" if hardware else "simulation.record")
        with path.open("xb") as stream:
            if os.name == "posix":
                os.fchmod(stream.fileno(), 0o600)
            _ = stream.write(record)
            stream.flush()
            os.fsync(stream.fileno())
        if path.read_bytes() != record:
            raise DeviceError("Could not verify the saved recovery record.")
        dest = root / path.parent.name.removeprefix(".partial-")
        _ = path.parent.rename(dest)
        if hardware:
            _sync_directory(dest)
            _sync_directory(root)
            _sync_directory(root.parent)
    return dest / path.name


def _load(path: Path) -> tuple[bytes, dict[str, object]]:
    with path.open("rb") as stream:
        record = stream.read(4097)
    digest, _, body = record.partition(b"\n")
    body = body.removesuffix(b"\n")
    if len(record) > 4096 or sha256(body).hexdigest().encode() != digest:
        raise DeviceError("Missing or damaged recovery record.")
    try:
        fields = cast(object, json.loads(body))
    except (ValueError, RecursionError):
        raise DeviceError("Invalid recovery record.") from None
    if not isinstance(fields, dict):
        raise DeviceError("Expected a recovery record.")
    return record, cast(dict[str, object], fields)


def _read(path: Path) -> tuple[bytes, str, str]:
    record, info = _load(path)
    profile, cut = info.get("profile"), info.get("interruption")
    if (
        info.get("format") != FORMAT
        or not isinstance(profile, str)
        or profile not in plan.PLAN_PROFILES
        or not isinstance(cut, str)
    ):
        raise DeviceError("Unsupported recovery record.")
    return record, profile, cut


def _interrupt(prepared: plan.Prepared, cut: str) -> tuple[bytes, simulation.Checkpoint, int]:
    sim, checkpoint, device = simulation.simulate(
        prepared.saved, prepared.target, cut, stock=prepared.stock
    )
    if checkpoint is None or not sim.completed or sim.restarted:
        raise DeviceError("Choose an interruption after the first erase and before restart.")
    return bytes(sim.memory), checkpoint, device.requests


def reviewed(
    current: Path,
    original: Path,
    profile: str,
    confirm_target: str,
    original_sha256: str | None,
    source_backup: Path | None,
) -> plan.Prepared:
    prepared = plan.prepare(
        current,
        profile,
        original=original,
        original_sha256=original_sha256,
        source_backup=source_backup,
    )
    if prepared.original_hash is None or sha256(prepared.stock).hexdigest() != TARGETS["stock"]:
        raise DeviceError("Expected a verified original stock 1.09 backup.")
    if confirm_target.lower() != sha256(prepared.target).hexdigest():
        raise DeviceError(
            "Target hash mismatch. Review the plan and confirm the full target SHA-256."
        )
    return prepared


def _hardware_record(prepared: plan.Prepared, profile: str) -> bytes:
    return _pack(
        {
            "format": "u2cdo-usb-recovery-v1",
            "current_sha256": sha256(prepared.saved).hexdigest(),
            "original_sha256": prepared.original_hash,
            "profile": profile,
            "target_app_sha256": TARGETS[profile],
        }
    )


def begin(prepared: plan.Prepared, profile: str) -> Path:
    return _save(_hardware_record(prepared, profile), hardware=True)


def pending(record: Path, prepared: plan.Prepared) -> str:
    if record.with_suffix(".verified").exists():
        raise DeviceError("This USB update already passed verification.")
    encoded, fields = _load(record)
    profile = fields.get("profile")
    if (
        record.name != "flash.record"
        or not isinstance(profile, str)
        or profile not in TARGETS
        or _hardware_record(prepared, profile) != encoded
    ):
        raise DeviceError("Expected a USB recovery record matching these exact backups.")
    return profile


def finish(record: Path) -> None:
    # Retire the record before restart, even if the controller disappears immediately
    verified = record.with_suffix(".verified")
    if verified.exists():
        raise DeviceError("This USB update already passed verification.")
    _ = record.rename(verified)
    _sync_directory(record.parent)


def preflight(
    current: Path,
    original: Path,
    profile: str,
    confirm_target: str,
    *,
    original_sha256: str | None = None,
    source_backup: Path | None = None,
    interrupt: str | None = None,
) -> dict[str, object]:
    prepared = reviewed(current, original, profile, confirm_target, original_sha256, source_backup)
    result = {
        **prepared.details,
        "target_confirmed": True,
        "hardware_checked": False,
        "erase_bytes": 0 if prepared.details["no_change"] else END - BASE,
    }
    if interrupt is None:
        result["simulation"] = simulation.rehearse(
            prepared.saved, prepared.target, prepared.stock, "complete"
        )
    else:
        _, checkpoint, requests = _interrupt(prepared, interrupt)
        path = _save(_encode(prepared, interrupt, checkpoint))
        result["simulation"] = {
            "outcome": "interrupted",
            "interruption": interrupt,
            "completed_steps": checkpoint.completed,
            "bootloader_requests": requests,
            "restart_sent": False,
            "recovery_record": str(path),
        }
    return result


def check(
    record: Path,
    current: Path,
    original: Path,
    *,
    original_sha256: str | None = None,
    source_backup: Path | None = None,
) -> dict[str, object]:
    encoded, profile, cut = _read(record)
    prepared = plan.prepare(
        current,
        profile,
        original=original,
        original_sha256=original_sha256,
        source_backup=source_backup,
    )
    # Reconstruct the interrupted application from verified backups, never from record data
    interrupted, checkpoint, _ = _interrupt(prepared, cut)
    if _encode(prepared, cut, checkpoint) != encoded:
        raise DeviceError("The recovery record does not match the backups or interrupted state.")
    restored = simulation.recover_stock(interrupted, prepared.saved, prepared.stock, checkpoint)
    return {
        "offline": True,
        "profile": profile,
        "interruption": cut,
        "recovery": "stock-verified",
        "stock_app_sha256": sha256(restored.app).hexdigest(),
        "protected_memory_unchanged": True,
        "recovery_requests": restored.requests,
        "restart_sent": restored.restarted,
    }
