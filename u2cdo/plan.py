"""Build and compare application images without opening a device"""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from . import DeviceError, backup, firmware
from .firmware import BANK_B, BASE, END, PADDING, PAYLOAD_SIZE, PROFILES, TARGETS

# Only these parts of a known Xbox application belong to its input profile
INPUT_PACKER = (0xB908, 0xBAD4)
REPORT_MAP = (0x18274, 0x1838F)
XBOX_REGIONS = (
    (0xA214, 0xA216),  # scan response length
    INPUT_PACKER,
    (0x17254, 0x17271),  # advertised name
    (0x172C0, 0x172C2),  # gamepad appearance
    (0x172DC, 0x172F7),  # GATT name
    (0x173C0, 0x173C7),  # PnP identifier
    (0x17488, 0x1748C),  # GATT name length
    (0x17764, 0x17768),  # output handler pointer
    (0x177A0, 0x177A4),  # report map length
    (0x177A8, 0x177AC),  # report map pointer
    (0x18098, 0x1809A),  # output report reference
    REPORT_MAP,
)
OUTPUT = 0x18390
NO_RUMBLE = bytes.fromhex("00a07007")
TIMING = 0xA0DE
TIMING_12_5_MS = bytes.fromhex("0aa00aa100a2c8a3")


def build(stock: bytes, source: bytes, profile: str) -> bytes:
    """Build just bank A from verified stock and selected Bluetooth components"""
    if profile not in TARGETS:
        raise DeviceError("Unsupported target profile.")
    if firmware.identify(stock) != ():
        raise DeviceError("Expected a stock 1.09 application with intact padding.")
    available = firmware.identify(source)
    if available is None:
        raise DeviceError("Unknown application cannot provide Bluetooth components.")

    app = bytearray(stock)
    if profile != "stock":
        if "bt_xbox" not in available:
            raise DeviceError("Provide a verified Xbox backup with --source-backup.")
        for start, end in XBOX_REGIONS:
            app[start - BASE : end - BASE] = source[start - BASE : end - BASE]
        patches = PROFILES[TARGETS[profile]]
        if "bt_rumble" in patches:
            if "bt_rumble" not in available:
                raise DeviceError("Provide a verified rumble backup with --source-backup.")
            app[OUTPUT - BASE : OUTPUT - BASE + 0x70] = source[OUTPUT - BASE : OUTPUT - BASE + 0x70]
        else:
            app[OUTPUT - BASE : OUTPUT - BASE + len(NO_RUMBLE)] = NO_RUMBLE
        if "ble_interval" in patches:
            app[TIMING - BASE : TIMING - BASE + len(TIMING_12_5_MS)] = TIMING_12_5_MS

    if len(app) != END - BASE or sha256(app).hexdigest() != TARGETS[profile]:
        raise DeviceError("Rebuilt application does not match the expected target hash.")
    return bytes(app)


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
    original_hash: str | None
    details: dict[str, object]


def prepare(
    current: Path,
    profile: str,
    *,
    original: Path | None = None,
    original_sha256: str | None = None,
    source_backup: Path | None = None,
    diff: bool = False,
) -> Prepared:
    data = checked_snapshot(current)
    before = data[BASE:END]
    original_hash = None
    if original is not None:
        verified = checked_snapshot(original, original_sha256, against=data)
        stock = verified[BASE:END]
        original_hash = sha256(verified).hexdigest()
    else:
        if original_sha256 is not None:
            raise DeviceError("An original checksum requires --original.")
        payload = data[BANK_B : BANK_B + PAYLOAD_SIZE]
        if not firmware.stock_payload(payload):
            raise DeviceError("No stock 1.09 payload in bank B. Provide --original.")
        stock = payload + PADDING

    source = before
    if source_backup is not None:
        if profile == "stock":
            raise DeviceError("A stock plan does not use --source-backup.")
        source = checked_snapshot(source_backup, against=data)[BASE:END]
    after = build(stock, source, profile)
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
        "pairing_may_change": ("bt_xbox" in previous) != ("bt_xbox" in target),
        "application_start": hex(BASE),
        "application_end_exclusive": hex(END),
        "no_change": not runs,
        "changed_bytes": sum(length for _, length in runs),
    }
    if diff:
        result["changes"] = [
            {"address": hex(address), "length": length} for address, length in runs
        ]
    return Prepared(data, stock, after, original_hash, result)


def preview(
    current: Path,
    profile: str,
    *,
    original: Path | None = None,
    original_sha256: str | None = None,
    source_backup: Path | None = None,
    diff: bool = False,
    simulate: str | None = None,
) -> dict[str, object]:
    prepared = prepare(
        current,
        profile,
        original=original,
        original_sha256=original_sha256,
        source_backup=source_backup,
        diff=diff,
    )
    if simulate is not None:
        from .simulation import rehearse

        prepared.details["simulation"] = rehearse(
            prepared.saved, prepared.target, prepared.stock, simulate
        )
    return prepared.details
