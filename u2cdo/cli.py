import argparse
import json
import sys
from pathlib import Path
from typing import cast

from . import DeviceError, backup, bootloader, linux, plan, recovery, settings, usb, windows
from .battery import battery
from .devices import devices
from .firmware import CUSTOM, TARGETS, snapshot_info
from .flash import flash
from .monitor import SCENARIOS, doctor, monitor
from .paddles import check_paddles
from .report import report


class Options(argparse.Namespace):
    command: str = ""
    operation: str = ""
    low: int = 20
    watch: bool = False
    battery: bool = False
    interval: int = 30
    file: Path | None = None
    sha256: str | None = None
    against: Path | None = None
    require_stock: bool = False
    duration: int | None = None
    scenario: str = "baseline"
    transport: str = "bluetooth"
    logs: list[Path] | None = None
    last: int | None = None
    current: Path | None = None
    original: Path | None = None
    profile: str = ""
    confirm_target: str = ""
    interrupt: str | None = None
    diff: bool = False
    simulate: str | None = None
    field: str = ""
    value: str = ""
    save: bool = False


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="u2cdo", description="8BitDo Ultimate 2C Wireless diagnostics and firmware updates"
    )
    sub = cli.add_subparsers(dest="command", required=True)
    _ = sub.add_parser("patches", help="list the custom firmware features")
    controls = sub.add_parser("settings", help="adjust custom firmware settings over USB")
    config = controls.add_subparsers(dest="operation", required=True)
    _ = config.add_parser("list", help="list supported settings offline")
    show = config.add_parser(
        "show", allow_abbrev=False, help="read saved settings or a verified backup"
    )
    _ = show.add_argument("--file", type=Path)
    adjust = config.add_parser("set", allow_abbrev=False, help="try a live change until power off")
    _ = adjust.add_argument("field", choices=settings.OPTIONS)
    _ = adjust.add_argument("value")
    _ = adjust.add_argument("--save", action="store_true", help="persist all live changes")
    _ = config.add_parser("save", help="persist all live changes")
    reset = config.add_parser("reset", allow_abbrev=False, help="restore and save defaults")
    _ = reset.add_argument("--confirm", action="store_true", required=True)
    _ = sub.add_parser("devices", help="list candidate interfaces without probing firmware")
    inspect = sub.add_parser(
        "inspect", help="identify the installed application or inspect a backup"
    )
    _ = inspect.add_argument(
        "--file", type=Path, help="inspect a full backup offline, without verifying its checksum"
    )
    boot = sub.add_parser(
        "bootloader", allow_abbrev=False, help="verify a controller already in USB update mode"
    )
    _ = boot.add_argument(
        "--check",
        dest="current",
        required=True,
        type=Path,
        metavar="CURRENT",
        help="compare the full controller memory with a verified current backup",
    )
    group = sub.add_parser("backup", help="save or verify a private 512 KiB controller backup")
    ops = group.add_subparsers(dest="operation", required=True)
    _ = ops.add_parser("create", help="read twice over USB and verify the saved file")
    check = ops.add_parser(
        "verify", help="verify a full backup against SHA256SUMS or an explicit digest"
    )
    _ = check.add_argument("file", type=Path)
    _ = check.add_argument(
        "--sha256", help="expected full-file SHA-256 instead of the adjacent SHA256SUMS"
    )
    _ = check.add_argument(
        "--require-stock", action="store_true", help="also require a stock 1.09 application"
    )
    _ = check.add_argument(
        "--against",
        type=Path,
        metavar="BACKUP",
        help="compare unit markers with another verified backup",
    )
    preview = sub.add_parser(
        "plan", allow_abbrev=False, help="compare custom or stock firmware offline"
    )
    _ = preview.add_argument(
        "--profile",
        choices=TARGETS,
        required=True,
        help="custom firmware or a stock 1.09 restore",
    )
    _ = preview.add_argument("--original", type=Path, help="stock backup instead of bank B")
    restore = sub.add_parser(
        "restore", allow_abbrev=False, help="check a stock restore offline without writing"
    )
    _ = restore.add_argument(
        "--check",
        dest="original",
        type=Path,
        required=True,
        metavar="ORIGINAL",
        help="verify the original stock backup and compare it with the current one",
    )
    preflight = sub.add_parser(
        "preflight",
        allow_abbrev=False,
        help="rehearse an install and return to stock offline",
    )
    _ = preflight.add_argument("--profile", choices=TARGETS, required=True)
    _ = preflight.add_argument(
        "--confirm-target",
        required=True,
        metavar="SHA256",
        help="reviewed target_app_sha256 from plan",
    )
    _ = preflight.add_argument(
        "--interrupt", help="simulate an interruption and save a private recovery record"
    )
    recover = sub.add_parser(
        "recover", allow_abbrev=False, help="check recovery files or a simulation offline"
    )
    _ = recover.add_argument("--check", dest="file", required=True, type=Path, metavar="RECORD")
    live = sub.add_parser(
        "flash", allow_abbrev=False, help="write a verified application in USB update mode"
    )
    mode = live.add_mutually_exclusive_group(required=True)
    _ = mode.add_argument(
        "--profile", choices=TARGETS, help="reviewed profile, including stock for a restore"
    )
    _ = mode.add_argument(
        "--recover",
        dest="file",
        type=Path,
        metavar="RECORD",
        help="restore stock from flash.record or flash.spare and the adjacent backups",
    )
    _ = live.add_argument(
        "--confirm-target",
        required=True,
        metavar="SHA256",
        help="full reviewed target hash, always stock for recovery",
    )
    for command in (preflight, recover, live):
        _ = command.add_argument(
            "--original",
            type=Path,
            required=command is preflight,
            help="original stock 1.09 backup",
        )
    for command in (preview, restore, preflight, recover, live):
        _ = command.add_argument(
            "--current",
            type=Path,
            required=command not in (recover, live),
            help="current backup with SHA256SUMS",
        )
        _ = command.add_argument(
            "--original-sha256", dest="sha256", help="original backup digest instead of SHA256SUMS"
        )
    for command in (preview, restore):
        _ = command.add_argument("--diff", action="store_true", help="list changed address ranges")
        _ = command.add_argument(
            "--simulate",
            nargs="?",
            const="complete",
            metavar="INTERRUPTION",
            help="rehearse in memory, optionally stopping at a step such as after:write:10",
        )
    paddles = sub.add_parser(
        "paddles", allow_abbrev=False, help="check independent L4 and R4 Bluetooth reports"
    )
    _ = paddles.add_argument(
        "--duration", type=int, default=30, help="seconds to complete the check"
    )
    power = sub.add_parser("battery", allow_abbrev=False, help="read the Bluetooth battery level")
    _ = power.add_argument(
        "--watch", action="store_true", help="poll until Ctrl+C and alert in this terminal"
    )
    _ = power.add_argument(
        "--low",
        type=int,
        default=20,
        metavar="PERCENT",
        help="low percentage threshold (default 20)",
    )
    _ = power.add_argument(
        "--interval",
        type=int,
        default=30,
        metavar="SECONDS",
        help="poll interval with --watch (default 30, minimum 5)",
    )
    diagnostic = sub.add_parser(
        "doctor", help="check link visibility and test live input without saving a log"
    )
    _ = diagnostic.add_argument(
        "--duration", type=int, default=8, metavar="SECONDS", help="test for 8 seconds by default"
    )
    _ = diagnostic.add_argument(
        "--transport", choices=("bluetooth", "usb", "receiver"), default="bluetooth"
    )
    summary = sub.add_parser(
        "report", help="analyze monitor logs offline, defaulting to the latest"
    )
    _ = summary.add_argument("logs", nargs="*", type=Path, metavar="LOG")
    _ = summary.add_argument(
        "--last", type=int, metavar="N", help="compare the latest N local sessions"
    )
    observe = sub.add_parser(
        "monitor", help="record connection and input changes, without firmware access"
    )
    _ = observe.add_argument(
        "--battery", action="store_true", help="sample Bluetooth battery every 30 seconds"
    )
    _ = observe.add_argument(
        "--duration", type=int, metavar="SECONDS", help="stop automatically after this many seconds"
    )
    _ = observe.add_argument(
        "--scenario",
        choices=SCENARIOS,
        default="baseline",
        help="label only, does not change settings",
    )
    return cli


def progress(label: str, done: int, total: int) -> None:
    print(
        f"\r{label} {done * 100 // total:3d}%",
        file=sys.stderr,
        end="\n" if done == total else "",
        flush=True,
    )


def run(args: Options) -> object:
    if args.command == "settings":
        if args.operation == "list":
            return settings.options()
        return settings.run(args.operation, args.field, args.value, args.save, args.file)
    if args.command == "paddles":
        if args.duration is None or args.duration < 1:
            raise DeviceError("Duration must be a positive number of seconds.")
        return check_paddles(args.duration)
    if args.command == "battery":
        if sys.platform not in ("linux", "win32"):
            raise DeviceError("Battery reporting is supported on Windows and Linux.")
        read = windows.read_battery if sys.platform == "win32" else linux.read_battery
        return battery(read, watch=args.watch, low=args.low, interval=args.interval)
    if args.command == "patches":
        return {"profile": "custom", "patches": CUSTOM}
    if args.command == "devices":
        return [d.public() for d in devices()]
    if args.command == "bootloader":
        if args.current is None:
            raise DeviceError("Provide a current controller backup.")
        return bootloader.check(
            args.current, lambda done, total: progress("Checking controller", done, total)
        )
    if args.command in ("plan", "restore"):
        if args.current is None or (args.command == "restore" and args.original is None):
            raise DeviceError("Missing backup for offline comparison.")
        return plan.preview(
            args.current,
            "stock" if args.command == "restore" else args.profile,
            original=args.original,
            original_sha256=args.sha256,
            diff=args.diff,
            simulate=args.simulate,
        )
    if args.command in ("preflight", "recover", "flash"):
        current, original = args.current, args.original
        if (
            args.file is not None
            and args.file.name in recovery.USB_RECORDS
            and current is None
            and original is None
            and args.sha256 is None
        ):
            current = args.file.parent / "current.bin"
            original = args.file.parent / "original.bin"
        if current is None or original is None:
            raise DeviceError("Both verified backups are required.")
        if args.command == "flash":
            return flash(
                current,
                original,
                "stock" if args.file is not None else args.profile,
                args.confirm_target,
                progress,
                original_sha256=args.sha256,
                record=args.file,
            )
        if args.command == "preflight":
            return recovery.preflight(
                current,
                original,
                args.profile,
                args.confirm_target,
                original_sha256=args.sha256,
                interrupt=args.interrupt,
            )
        if args.file is None:
            raise DeviceError("Missing recovery record.")
        return recovery.check(
            args.file,
            current,
            original,
            original_sha256=args.sha256,
        )
    if args.command == "report":
        return report(args.logs or [], args.last)
    if args.command in ("doctor", "monitor"):
        if args.duration is not None and args.duration <= 0:
            raise DeviceError("Duration must be a positive number of seconds.")
        if args.command == "doctor":
            return doctor(args.duration or 8, args.transport)
        if args.battery and args.scenario in ("usb", "receiver"):
            raise DeviceError("Battery monitoring requires a Bluetooth scenario.")
        read = windows.read_battery if sys.platform == "win32" else linux.read_battery
        return monitor(args.duration, args.scenario, read if args.battery else None)
    if args.command == "inspect" and args.file is not None:
        return {"checksum": "unchecked", **snapshot_info(backup.load(args.file))}
    if args.command == "backup" and args.operation == "verify":
        if args.file is None:
            raise DeviceError("Provide the backup file to verify.")
        info = backup.verify(args.file, args.sha256, args.against)
        if args.require_stock and info["patches"] != []:
            raise DeviceError("Checksum matched, but the running application is not stock 1.09.")
        return info
    with usb.controller() as reader:
        if args.command == "inspect":
            return reader.inspect(lambda done, total: progress("Reading application", done, total))
        if args.command == "backup" and args.operation == "create":
            return backup.create(
                reader, lambda p, done, total: progress(f"Reading pass {p}/2", done, total)
            )
        raise DeviceError("Unsupported operation.")


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv, namespace=Options())
    try:
        result = run(args)
        if result is not None:
            print(json.dumps(result, indent=2))
            if args.command == "doctor" and not cast(dict[str, object], result)["ready"]:
                return 1
        return 0
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130
    except (DeviceError, OSError, UnicodeError) as exc:
        print(f"u2cdo: {exc}", file=sys.stderr)
        return 1
