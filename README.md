# U2CDO

A Windows and Linux CLI for 8BitDo Ultimate 2C Wireless diagnostics, backups and firmware patching.

## Run

On Linux with Python 3.12+, run `python3 -m u2cdo devices` from this folder.
With Nix, use `nix run . -- devices` or `nix develop`.
BlueZ and `busctl` provide Bluetooth status.

On Windows x64, extract the portable ZIP and run `.\u2cdo.cmd devices` in PowerShell.
To build the ZIP locally, run `python tools/build_windows.py` on either OS.
To run from source on Windows, use `py -m pip install .` and `py -m u2cdo devices`.

## Commands

| Command                                   | Purpose                                                                         |
| ----------------------------------------- | ------------------------------------------------------------------------------- |
| `devices`                                 | List candidate interfaces                                                       |
| `inspect`                                 | Identify the application and known patches over USB                             |
| `backup create`                           | Compare two full USB reads and verify the saved backup                          |
| `backup verify FILE`                      | Check a backup against the adjacent `SHA256SUMS` or an explicit `--sha256 HASH` |
| `backup verify FILE --require-stock`      | Also require the original 1.09 firmware                                         |
| `backup verify FILE --against OTHER`      | Verify both files and compare bootloader and pairing-tolerant address markers   |
| `inspect --file FILE`                     | Identify a full backup offline without checking the file checksum               |
| `bootloader --check CURRENT`              | Compare a controller already in USB update mode with its current backup         |
| `plan --current FILE --profile NAME`      | Preview a Bluetooth profile from a verified backup                              |
| `restore --check ORIGINAL --current FILE` | Compare the original stock application with the current backup                  |
| `preflight`                               | Rehearse an install and return to stock with verified backups                   |
| `recover --check RECORD`                  | Verify recovery files or replay a saved simulation                              |
| `flash --profile NAME`                    | Write a reviewed controller application over USB (experimental)                 |
| `flash --recover RECORD`                  | Restore stock after an interrupted USB write (experimental)                     |
| `paddles`                                 | Check separate L4 and R4 presses and releases over Bluetooth                     |
| `battery`                                 | Read the connected Bluetooth controller's battery level                         |
| `battery --watch`                         | Poll for low battery and charging changes until Ctrl+C                          |
| `doctor`                                  | Check Bluetooth visibility and live input for eight seconds                     |
| `report [LOG ...]`                        | Analyze one or more monitor logs, defaulting to the latest                      |
| `monitor --scenario baseline`             | Record Bluetooth status, device presence and input activity until Ctrl+C        |

For USB reads, connect one running controller directly by data cable and unplug its receiver.
Backups, recovery records and logs stay in `./store/` at the root of this checkout. Run installed commands from inside the checkout.

## Offline comparison

`plan` and `restore --check` only read backup files. Add `--diff` to see changed addresses and lengths.

| Profile              | Bluetooth input  | Rumble | Timing request                |
| -------------------- | ---------------- | ------ | ----------------------------- |
| `stock`              | Generic HID      | Stock  | Stock                         |
| `xbox`               | Xbox             | Off    | Stock                         |
| `xbox-rumble`        | Xbox             | On     | Stock                         |
| `xbox-timing`        | Xbox             | Off    | 12.5 ms, peripheral latency 0 |
| `xbox-rumble-timing` | Xbox             | On     | 12.5 ms, peripheral latency 0 |
| `paddles`            | Elite BLE, L4/R4 | Off    | Stock                         |
| `paddles-rumble`     | Elite BLE, L4/R4 | Capped | Stock                         |

The CLI recognizes both paddle profiles in backups and can restore stock from either one. Installing a paddle profile is limited to simulation.

Keep each backup with its own `SHA256SUMS`. Backups contain pairing keys and calibration data.
By default, `plan` rebuilds from the verified stock 1.09 payload in bank B. Use `--original FILE` to supply an original backup instead.
Xbox profiles reuse components from the current application or a separate `--source-backup FILE` from the same controller.
The restore check always requires the original backup. If its checksum file is missing, supply an independent `--original-sha256 HASH`.

## Simulate an update

Add `--simulate` to `plan` or `restore --check` to rehearse an update in memory.

```sh
python -m u2cdo plan --current CURRENT.bin --profile paddles --simulate
python -m u2cdo plan --current CURRENT.bin --profile paddles-rumble --simulate after:write:10
python -m u2cdo restore --check ORIGINAL.bin --current CURRENT.bin --simulate
```

Use `before` or `after`, followed by `erase`, `write`, `verify` or `restart` and a step number starting at 1.
The second example stops after ten simulated writes and rehearses stock recovery on a fresh copy of the interrupted state.

To rehearse an install and return to stock, substitute the plan's full `target_app_sha256` for `HASH`.
Check `simulation` for the install and `stock_restore` for the return to stock. Both run in memory.

```sh
python -m u2cdo preflight --current CURRENT.bin --original ORIGINAL.bin --profile paddles --confirm-target HASH
```

To test recovery across CLI runs, add `--interrupt` and use the printed `recovery_record` path for `RECORD`. Supply the same backups for both commands.

```sh
python -m u2cdo preflight --current CURRENT.bin --original ORIGINAL.bin --profile paddles --confirm-target HASH --interrupt after:write:10
python -m u2cdo recover --check RECORD --current CURRENT.bin --original ORIGINAL.bin
```

Use `--interrupt after:erase:19` to stop with a blank application. Recovery should report zero `recovery_erase_sectors`.

## USB flashing

**Experimental.** A power loss can still prevent normal startup. There is no automatic rollback or guarantee of recovery. Keep the PC awake, use a direct USB data cable and unplug the receiver. Never disconnect during a write.

Start with a fresh `backup create` in normal USB mode and the original stock 1.09 backup from the same controller. Review the stock restore before trying other profiles.

```sh
python -m u2cdo restore --check ORIGINAL.bin --current CURRENT.bin --simulate
```

With the controller off, hold LB and RB while connecting USB to enter update mode. Check the backup against the bootloader first.

```sh
python -m u2cdo bootloader --check CURRENT.bin
```

Only `flash` writes to the device. For a stock restore, replace `STOCK_HASH` with the full `target_app_sha256` from the restore check. Review the range and type the requested phrase in the terminal.

```sh
python -m u2cdo flash --profile stock --current CURRENT.bin --original ORIGINAL.bin --confirm-target STOCK_HASH
```

The writer checks all 512 KiB before and after confirmation, erases and checks only the application area (`0x6000` through `0x18fff`), then programs it. It verifies all 512 KiB before requesting a restart. Check normal startup and run `inspect` afterward. An unchanged application stays in update mode without erasing or restarting.

For an Xbox profile supported by `flash`, use a fresh backup and review `plan --profile NAME` first. Use that profile and its hash for `flash`, with the same `--source-backup` if needed.

Before erasing, the CLI verifies private copies of both backups and two recovery records in `store/recovery/`. Keep the whole folder together. If a write stops before verification, leave the controller in update mode. Use the printed `flash.record` path for `RECORD`. If that file is missing or damaged, use `flash.spare` in the same folder.

Check the files offline and review the **stock** hash before recovery. The controller must respond in update mode and match the pre-write backup outside the application. Recovery skips the erase when the entire application is already blank.

```sh
python -m u2cdo recover --check RECORD
python -m u2cdo flash --recover RECORD --confirm-target STOCK_HASH
```

For older records or missing backup copies, pass `--current CURRENT.bin --original ORIGINAL.bin` to both commands using the exact pre-write backups.

If verification succeeded but restart was unconfirmed, check normal startup before doing anything else. Do not repeat the flash.

## Paddle input

With a paddle profile connected over Bluetooth, run `paddles` and follow the prompts. Unplug the USB cable and receiver first. The test checks L4, R4, both together and their release. Use `--duration 60` for a longer test.

This checks the HID reports visible to the OS. Check bindings separately in Steam Input or your game. Stock firmware does not send these reports.

## Battery

Run `battery` for one reading or `battery --watch --low 20 --interval 30` for terminal alerts.

Use `monitor --battery` to check battery status every 30 seconds during Bluetooth testing. The terminal warns at 20% or a low battery level. The report includes the last available reading before a disconnect if it was sampled within 60 seconds on the same connection.

`sampled_utc` records when the CLI checked the OS. The controller's measurement time may be unknown.
A delayed reading shows `pending`. If a reading disappears during watch mode, `stale` shows the seconds since the last successful sample in `last_seen_s`.

## Investigation

Keep the current pairing and unplug the receiver and cable. Move the sticks and press buttons during `doctor`.
If `ready` is false, `doctor` exits with code 1. Check the reported issues before recording.

```powershell
.\u2cdo.cmd doctor
.\u2cdo.cmd monitor --scenario baseline
.\u2cdo.cmd report
```

Press F8 when a drop occurs, or Enter in the terminal on Linux. Keep playing through recovery, then press Ctrl+C.
Repeat with vibration disabled in the game and `--scenario no-rumble`. This flag labels the session only.
Run `report --last 2` to compare the latest two sessions, or `report BASELINE.jsonl NO-RUMBLE.jsonl` on either OS.

Each loss shows the time since the last observed input change. `ble_losses_with_recent_input` counts Bluetooth losses with input on the same connection in the preceding three seconds and no sampling gap in that window. A deliberate disconnect can still count. Stop recording before turning off the controller.

## Development

Run `nix flake check` for formatting, lint, BasedPyright, CLI tests and firmware checks.
Use `nix develop` for individual tools and `python -m unittest discover -s tests` for the CLI tests.

### Controller firmware

On x86-64 Linux, `nix build .#firmware` builds and checks the TC32 code and HID report map for firmware 1.09.
For local builds, `nix develop -c make -C firmware check` writes binaries, ELF files and disassembly to `build/firmware/`.
Both commands run the C tests on the host, decode the report map and check the linked bytes without a controller or backup.
They also compare the build with the components in `u2cdo/_tc32.py`. Run `make -C firmware bundle` in the dev shell to refresh that file after reviewing the new checksums in `firmware/outputs.sha256`.

The experimental input packer reads the physical buttons before onboard remapping.
It sends L4 and R4 independently in a 19-byte Bluetooth payload. The host adds report ID 1.

`ignore_output` reproduces the four bytes used by the input-only Xbox profiles.
`bounded_rumble` is an offline experiment. It caps each motor at 100 out of 255 and each request at 250 ms.
Repeated requests can extend vibration. The CLI cannot flash this experiment.

## Credits

- [U2C Firmware Toolkit](https://github.com/arithon-f/8bitdo-ultimate-2c-toolkit) by Carlos Browne F. and contributors for firmware patches, Linux support and recovery tools
- [juliazero’s toolkit fork](https://github.com/juliazero/8bitdo-ultimate-2c-toolkit) for Windows USB support and simulation
- [Pad8Lab](https://github.com/JehuAlv/Pad8Lab) by JehuAlv and contributors for Xbox-compatible Bluetooth input and rumble on Windows
- [8BitDo 2C reverse engineering](https://github.com/jgus-org/8bitdo-2c-re-flake) by Joshua Gustafson for the flash layout and USB protocols
- [TC32 toolchain](https://github.com/flyskywhy/tc32/tree/8ec375bb95ef63b6d0a4b18008913c03e7928710) mirrored by flyskywhy for the Linux compiler and binutils
- [xpadneo](https://github.com/atar-axis/xpadneo) and [SDL](https://github.com/libsdl-org/SDL) for input and paddle mapping references
