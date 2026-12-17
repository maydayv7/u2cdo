import argparse
import json
import sys
from pathlib import Path

from . import DeviceError, backup, usb
from .devices import devices
from .firmware import snapshot_info
from .monitor import monitor


class Options(argparse.Namespace):
    command: str = ""
    operation: str = ""
    file: Path | None = None
    sha256: str | None = None
    against: Path | None = None
    require_stock: bool = False
    duration: int | None = None
    scenario: str = "baseline"


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="u2cdo", description="Read-only 8BitDo Ultimate 2C Wireless diagnostics"
    )
    sub = cli.add_subparsers(dest="command", required=True)
    _ = sub.add_parser("devices", help="list candidate interfaces without probing firmware")
    inspect = sub.add_parser(
        "inspect", help="identify the installed application or inspect a backup"
    )
    _ = inspect.add_argument(
        "--file", type=Path, help="inspect a full backup offline, without verifying its checksum"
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
    observe = sub.add_parser(
        "monitor", help="record connection and input changes, without firmware access"
    )
    _ = observe.add_argument(
        "--duration", type=int, metavar="SECONDS", help="stop automatically after this many seconds"
    )
    _ = observe.add_argument(
        "--scenario",
        choices=("baseline", "no-rumble", "steam-on", "steam-off", "native", "usb", "receiver"),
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
    if args.command == "devices":
        return [d.public() for d in devices()]
    if args.command == "monitor":
        if args.duration is not None and args.duration <= 0:
            raise DeviceError("Duration must be a positive number of seconds.")
        return monitor(args.duration, args.scenario)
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
        return 0
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130
    except (DeviceError, OSError, UnicodeError) as exc:
        print(f"u2cdo: {exc}", file=sys.stderr)
        return 1
