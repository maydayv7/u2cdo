# U2CDO

A Windows and Linux CLI for 8BitDo Ultimate 2C Wireless diagnostics and firmware patching.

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
| `patches`                                 | List the features in custom firmware                                            |
| `settings list`                           | List USB settings and accepted values offline                                   |
| `settings show`                           | Read saved settings over USB or from a verified backup with `--file FILE`       |
| `settings set FIELD VALUE`                | Try a change over USB or add `--save` to save all current changes               |
| `settings save`                           | Save all current changes                                                        |
| `settings reset --confirm`                | Restore and save the default settings                                           |
| `inspect`                                 | Identify the application and known patches over USB                             |
| `backup create`                           | Compare two full USB reads and verify the saved backup                          |
| `backup verify FILE`                      | Check a backup against the adjacent `SHA256SUMS` or an explicit `--sha256 HASH` |
| `backup verify FILE --require-stock`      | Also require the original 1.09 firmware                                         |
| `backup verify FILE --against OTHER`      | Verify both files and compare bootloader and pairing-tolerant address markers   |
| `inspect --file FILE`                     | Identify a full backup offline without checking the file checksum               |
| `bootloader --check CURRENT`              | Compare a controller already in USB update mode with its current backup         |
| `plan --current FILE --profile NAME`      | Preview custom or stock firmware from a verified backup                         |
| `restore --check ORIGINAL --current FILE` | Compare the original stock application with the current backup                  |
| `preflight`                               | Rehearse an install and return to stock with verified backups                   |
| `recover --check RECORD`                  | Verify recovery files or replay a saved simulation                              |
| `flash --profile NAME`                    | Write a reviewed controller application over USB (experimental)                 |
| `flash --recover RECORD`                  | Restore stock after an interrupted USB write (experimental)                     |
| `paddles`                                 | Check separate L4 and R4 presses and releases over Bluetooth                    |
| `battery`                                 | Read the connected Bluetooth controller's battery level                         |
| `battery --watch`                         | Poll for low battery and charging changes until Ctrl+C                          |
| `doctor`                                  | Check Bluetooth visibility and live input for eight seconds                     |
| `report [LOG ...]`                        | Analyze one or more monitor logs, defaulting to the latest                      |
| `monitor --scenario baseline`             | Record Bluetooth status, device presence and input activity until Ctrl+C        |

For USB reads, connect one running controller directly by data cable and unplug its receiver.
Backups, recovery records and logs stay in `./store/` at the root of this checkout. Run installed commands from inside the checkout.

## Firmware

`stock` restores the original 1.09 application. `custom` builds from the same application using the patches in this checkout.

| Feature         | Behavior                                                                                                                              |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| Bluetooth input | Xbox Elite-style reports with separate L4 and R4 buttons and game rumble                                                              |
| Connection      | Counts stick movement as activity, gives a lost link the full reconnect window and restarts Bluetooth on USB unplug in Bluetooth mode |
| Updates         | Disables the Bluetooth firmware write handler                                                                                         |
| Power           | Rests the CPU between Bluetooth events on battery and restarts the controller if the main loop stalls for about three seconds         |
| Sticks          | Takes two scans and lowers the movement threshold from 20 to 14                                                                       |
| Battery         | Estimates charge from a measured discharge curve, flashes the ring at 6% and adds vibration at 1%                                     |
| Charging        | Signals the start and end of charging                                                                                                 |
| Home ring       | Offers normal brightness, 25%, 5%, 1%, 0.1% and off over USB                                                                          |
| Settings        | Adjusts sticks, triggers, button mappings, vibration, connection buzz and idle time over USB                                          |

## Offline comparison

`plan` and `restore --check` only read backup files. Add `--diff` to see changed addresses and lengths.

Keep each backup with its own `SHA256SUMS`. Backups contain pairing keys and calibration data.
By default, `plan` rebuilds from the verified stock 1.09 payload in bank B. Use `--original FILE` to supply an original backup instead.
The restore check always requires the original backup. If its checksum file is missing, supply an independent `--original-sha256 HASH`.

## Simulate an update

Add `--simulate` to `plan` or `restore --check` to rehearse an update in memory.

```sh
python -m u2cdo plan --current CURRENT.bin --profile custom --simulate
python -m u2cdo plan --current CURRENT.bin --profile custom --simulate after:write:10
python -m u2cdo restore --check ORIGINAL.bin --current CURRENT.bin --simulate
```

Use `before` or `after`, followed by `erase`, `write`, `verify` or `restart` and a step number starting at 1.
The second example stops after ten simulated writes and rehearses stock recovery on a fresh copy of the interrupted state.

To rehearse an install and return to stock, substitute the plan's full `target_app_sha256` for `HASH`.
Check `simulation` for the install and `stock_restore` for the return to stock. Both run in memory.

```sh
python -m u2cdo preflight --current CURRENT.bin --original ORIGINAL.bin --profile custom --confirm-target HASH
```

To test recovery across CLI runs, add `--interrupt` and use the printed `recovery_record` path for `RECORD`. Supply the same backups for both commands.

```sh
python -m u2cdo preflight --current CURRENT.bin --original ORIGINAL.bin --profile custom --confirm-target HASH --interrupt after:write:10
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

Only `flash` writes firmware. For a stock restore, replace `STOCK_HASH` with the full `target_app_sha256` from the restore check.

```sh
python -m u2cdo flash --profile stock --current CURRENT.bin --original ORIGINAL.bin --confirm-target STOCK_HASH
```

The writer checks all 512 KiB before and after confirmation, erases and checks only the application area (`0x6000` through `0x18fff`), then programs it. It verifies all 512 KiB before requesting a restart. Check normal startup and run `inspect` afterward. An unchanged application stays in update mode without erasing or restarting.

To install `custom`, use a fresh backup, review `plan --profile custom` and run the preflight above. Use `--profile custom` and its full target hash for `flash`. Changing the Bluetooth identity may require pairing again.

Before erasing, the CLI verifies private copies of both backups and two recovery records in `store/recovery/`. Keep the whole folder together. If a write stops before verification, leave the controller in update mode. Use the printed `flash.record` path for `RECORD`. If that file is missing or damaged, use `flash.spare` in the same folder.

Check the files offline and review the **stock** hash before recovery. The controller must respond in update mode and match the pre-write backup outside the application. Recovery skips the erase when the entire application is already blank.

```sh
python -m u2cdo recover --check RECORD
python -m u2cdo flash --recover RECORD --confirm-target STOCK_HASH
```

For missing backup copies, pass `--current CURRENT.bin --original ORIGINAL.bin` to both commands using the exact pre-write backups.

If verification succeeded but restart was unconfirmed, check normal startup before doing anything else. Do not repeat the flash.

## USB settings

Connect a running controller with `custom` firmware by USB data cable. Leave the receiver unplugged.
Use `settings list` to see the accepted values. Changes apply in memory until power off. `settings show` reads saved values.

```sh
python -m u2cdo settings set vibration 75
python -m u2cdo settings set rumble-ms 500
python -m u2cdo settings set ring 5
python -m u2cdo settings save
python -m u2cdo settings show
```

- `vibration` scales both game motors from 0 to 100%. The default is 100%.
- `rumble-ms` limits each Bluetooth request to 10–2550 ms in 10 ms steps. The default is 2550 ms. Games can send repeated requests to keep the motors running.
- `invert` uses a bit mask. Add 1 for left X, 2 for left Y, 4 for right X and 8 for right Y.
- `remap-a b` makes A send B. Use `none` to disable a button. L4 and R4 stay independent.

`settings save`, `settings set FIELD VALUE --save` and `settings reset --confirm` write controller configuration. Keep USB connected during a save.

## Paddle input

With `custom` firmware connected over Bluetooth, run `paddles` and follow the prompts. Unplug the USB cable and receiver first. The test checks L4, R4, both together and their release. Use `--duration 60` for a longer test.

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

The controller code lives in `firmware/controller/`. The input packer reads the physical buttons before onboard mapping and applies the custom button remaps.
The rumble handler translates percentage magnitudes to the full motor range and passes the game duration to the settings code.

## License

U2CDO is licensed under the [GNU General Public License](LICENSE), version 3 or later, and comes without warranty.

## Credits

- [U2C Firmware Toolkit](https://github.com/arithon-f/8bitdo-ultimate-2c-toolkit/tree/v1.3.1/firmware-src) by Carlos Browne F. and contributors for the controller code, Linux support and recovery tools.
- [juliazero’s toolkit fork](https://github.com/juliazero/8bitdo-ultimate-2c-toolkit) for Windows USB support and simulation
- [8BitDo 2C reverse engineering](https://github.com/jgus-org/8bitdo-2c-re-flake) by Joshua Gustafson for the flash layout and USB protocols
- [TC32 toolchain](https://github.com/flyskywhy/tc32/tree/8ec375bb95ef63b6d0a4b18008913c03e7928710) mirrored by flyskywhy for the Linux compiler and binutils
- [xpadneo](https://github.com/atar-axis/xpadneo) and [SDL](https://github.com/libsdl-org/SDL) for input and paddle mapping references
