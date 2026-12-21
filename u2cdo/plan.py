"""Build and compare application images without opening a device"""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from . import DeviceError, backup, firmware, patches
from .firmware import BANK_B, BASE, END, PADDING, PAYLOAD_SIZE, TARGETS


def build(stock: bytes, profile: str) -> bytes:
    if profile not in TARGETS:
        raise DeviceError("Unsupported target profile.")
    if firmware.identify(stock) != () or sha256(stock).hexdigest() != TARGETS["stock"]:
        raise DeviceError("Expected a stock 1.09 application with intact padding.")
    if profile == "stock":
        return stock
    app = patches.assemble(stock)
    if sha256(app).hexdigest() != TARGETS[profile]:
        raise DeviceError("Rebuilt application does not match the expected target hash.")
    return app


def differences(before: bytes, after: bytes) -> list[tuple[int, int]]:
    """Return the flash address and length of each run of changed bytes"""
    if len(before) != END - BASE or len(after) != END - BASE:
        raise DeviceError("Expected two complete controller applications.")
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for address, (old, new) in enumerate(zip(before, after, strict=True), BASE):
        if old != new:
            if start is None:
                start = address
        elif start is not None:
            runs.append((start, address - start))
            start = None
    if start is not None:
        runs.append((start, END - start))
    return runs


def checked_snapshot(
    path: Path, expected: str | None = None, *, against: bytes | None = None
) -> bytes:
    data = backup.verified_bytes(path, expected)
    backup.validate_for_plan(data)
    if against is not None and not backup.unit_matches(data, against):
        raise DeviceError("The backups do not have matching controller identifiers.")
    return data


@dataclass(frozen=True, repr=False)
class Prepared:
    saved: bytes
    stock: bytes
    target: bytes
    original: bytes | None
    details: dict[str, object]

    @property
    def original_hash(self) -> str | None:
        return sha256(self.original).hexdigest() if self.original is not None else None


def prepare(
    current: Path,
    profile: str,
    *,
    original: Path | None = None,
    original_sha256: str | None = None,
    diff: bool = False,
) -> Prepared:
    data = checked_snapshot(current)
    before = data[BASE:END]
    verified = None
    if original is not None:
        verified = checked_snapshot(original, original_sha256, against=data)
        stock = verified[BASE:END]
    else:
        if original_sha256 is not None:
            raise DeviceError("An original checksum requires --original.")
        payload = data[BANK_B : BANK_B + PAYLOAD_SIZE]
        if not firmware.stock_payload(payload):
            raise DeviceError("No stock 1.09 payload in bank B. Provide --original.")
        stock = payload + PADDING

    after = build(stock, profile)
    runs = differences(before, after)
    previous = firmware.identify(before)
    target = firmware.identify(after)
    if previous is None or target is None:
        raise DeviceError("Unsupported controller application.")
    result: dict[str, object] = {
        "offline": True,
        "profile": profile,
        "stock_source": "original" if original is not None else "bank_b",
        "original_checked": original is not None,
        "current_app_sha256": sha256(before).hexdigest(),
        "target_app_sha256": sha256(after).hexdigest(),
        "current_patches": list(previous),
        "target_patches": list(target),
        "pairing_may_change": previous != target,
        "application_start": hex(BASE),
        "application_end_exclusive": hex(END),
        "no_change": not runs,
        "changed_bytes": sum(length for _, length in runs),
    }
    if diff:
        result["changes"] = [
            {"address": hex(address), "length": length} for address, length in runs
        ]
    return Prepared(data, stock, after, verified, result)


def preview(
    current: Path,
    profile: str,
    *,
    original: Path | None = None,
    original_sha256: str | None = None,
    diff: bool = False,
    simulate: str | None = None,
) -> dict[str, object]:
    prepared = prepare(
        current,
        profile,
        original=original,
        original_sha256=original_sha256,
        diff=diff,
    )
    if simulate is not None:
        from .simulation import rehearse

        prepared.details["simulation"] = rehearse(
            prepared.saved, prepared.target, prepared.stock, simulate
        )
    return prepared.details
