"""Supervised application updates on an already connected USB bootloader"""

import sys
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from . import DeviceError, boot_reports, bootloader, firmware, plan, power, recovery, usb
from .devices import Device
from .firmware import BASE, END, FLASH_SIZE, PAYLOAD_SIZE, TARGETS

type Progress = Callable[[str, int, int], None]
ERASED = b"\xff" * (END - BASE)


def _send(channel: usb.Channel, packet: bytes) -> None:
    output = bootloader.output_report(packet)
    if channel.write(output) != len(output):
        raise DeviceError("Short bootloader write.")


def _command(channel: usb.Channel, packet: bytes, expected: bytes, timeout_ms: int) -> None:
    # A lost reply can mean the command already took effect
    _send(channel, packet)
    reply = bytes(channel.read(64, timeout_ms))
    address = int.from_bytes(packet[13:17], "little")
    if not boot_reports.matches_command(packet, reply):
        details = (
            f"{len(reply)} bytes, status and command {reply[:6].hex()}" if reply else "no reply"
        )
        raise DeviceError(f"Invalid bootloader acknowledgement at {address:#x} ({details}).")
    # Check every erased byte and any block whose reply didn't echo the write parameters
    if packet[1] == boot_reports.ERASE or not boot_reports.acknowledged(packet, reply):
        bootloader.verify_range(channel, address, expected)


def _program(channel: usb.Channel, target: bytes, progress: Progress, already_erased: bool) -> None:
    if (
        len(target) != END - BASE
        or target[PAYLOAD_SIZE:] != firmware.PADDING
        or sha256(target).hexdigest() not in TARGETS.values()
    ):
        raise DeviceError("Refusing an unrecognized application.")
    if not already_erased:
        progress("Erasing application", 0, 1)
        _command(channel, boot_reports.erase(), ERASED, 10_000)
        progress("Erasing application", 1, 1)
    for offset in range(0, PAYLOAD_SIZE, boot_reports.BLOCK):
        end = min(offset + boot_reports.BLOCK, PAYLOAD_SIZE)
        block = target[offset:end]
        _command(channel, boot_reports.write_block(offset, block), block, 1_000)
        if end % 4096 < boot_reports.BLOCK or end == PAYLOAD_SIZE:
            progress("Writing application", end, PAYLOAD_SIZE)


def _confirm(
    profile: str, prepared: plan.Prepared, current: bytes, recovering: bool, already_erased: bool
) -> None:
    if not sys.stdin.isatty():
        raise DeviceError("A live update requires an interactive terminal.")
    changes = sum(length for _, length in plan.differences(current, prepared.target))
    patches = prepared.details["target_patches"]
    print(
        "Ultimate 2C Wireless 1.09 over USB",
        f"Target {profile}  {sha256(prepared.target).hexdigest()}",
        f"Patches {patches}",
        "Application already erased. Programming stock without another erase."
        if already_erased
        else f"Erase {BASE:#x} through {END - 1:#x} ({changes} changed bytes)",
        "Experimental firmware write. An interruption may leave the controller unbootable.",
        "Keep the cable connected and the computer awake until verification finishes.",
        sep="\n",
        file=sys.stderr,
    )
    if recovering or prepared.details["pairing_may_change"]:
        print("You may need to pair Bluetooth again.", file=sys.stderr)
    phrase = "RECOVER stock" if recovering else f"FLASH {profile}"
    print(f"Type {phrase} to proceed: ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().rstrip("\r\n") != phrase:
        raise DeviceError("Confirmation cancelled. Nothing was written.")


def _install(
    channel: usb.Channel,
    device: Device,
    prepared: plan.Prepared,
    record: Path,
    progress: Progress,
    already_erased: bool,
) -> None:
    expected = prepared.saved[:BASE] + prepared.target + prepared.saved[END:]
    print(f"Private recovery record: {record}", file=sys.stderr, flush=True)
    try:
        bootloader.check_identity(channel, prepared.saved)
        usb.check_boot_target(device)
        _program(channel, prepared.target, progress, already_erased)
        _ = bootloader.verify(
            channel, expected, lambda n, size: progress("Verifying controller", n, size)
        )
        usb.check_boot_target(device)
        recovery.finish(record)
    except (DeviceError, OSError, KeyboardInterrupt) as exc:
        reason = str(exc) or "Interrupted"
        raise DeviceError(
            f"{reason} Update stopped without restart. Keep the original backups and recovery record {record}."
        ) from exc
    try:
        _send(channel, boot_reports.restart())
    except (OSError, DeviceError, KeyboardInterrupt) as exc:
        raise DeviceError(
            "Readback verified. Restart unconfirmed. Do not repeat the flash."
        ) from exc


def flash(
    current: Path,
    original: Path,
    profile: str,
    confirm_target: str,
    progress: Progress,
    *,
    original_sha256: str | None = None,
    source_backup: Path | None = None,
    record: Path | None = None,
) -> dict[str, object]:
    if profile not in TARGETS:
        raise DeviceError("This profile is unavailable for USB flashing.")
    if record is not None and profile != "stock":
        raise DeviceError("Recovery can only restore stock firmware.")
    prepared = recovery.reviewed(
        current, original, profile, confirm_target, original_sha256, source_backup
    )
    prior = recovery.pending(record, prepared) if record is not None else None
    result: dict[str, object] = {
        "profile": profile,
        "target_app_sha256": sha256(prepared.target).hexdigest(),
        "verified_bytes": FLASH_SIZE,
        "recovery": record is not None,
    }
    with usb.connection(update_mode=True) as (channel, device):
        actual = bootloader.verify(
            channel,
            prepared.saved,
            lambda n, size: progress("Checking controller", n, size),
            allow_application_change=record is not None,
        )
        usb.check_boot_target(device)
        app = actual[BASE:END]
        if app == prepared.target:
            if record is not None:
                recovery.finish(record)
            return {**result, "outcome": "unchanged", "restart_sent": False}
        if prior is not None and (
            app != prepared.saved[BASE:END]
            and sha256(app).hexdigest() != TARGETS[prior]
            and firmware.identify(app) is not None
        ):
            raise DeviceError("A different recognized application is installed. Recovery refused.")
        already_erased = record is not None and app == ERASED
        _confirm(profile, prepared, app, record is not None, already_erased)
        with power.awake():
            # A prompt can stay open indefinitely, so repeat the comparison after confirmation
            _ = bootloader.verify(
                channel, actual, lambda n, size: progress("Rechecking controller", n, size)
            )
            usb.check_boot_target(device)
            if record is None:
                record = recovery.begin(prepared, profile)
            if recovery.pending(record, prepared) != (prior or profile):
                raise DeviceError("The recovery record changed during confirmation.")
            _install(channel, device, prepared, record, progress, already_erased)
    return {**result, "outcome": "verified", "restart_sent": True}
