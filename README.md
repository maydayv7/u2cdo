# U2CDO

A CLI tool for backing up, patching and restoring 8BitDo Ultimate 2C Wireless firmware on Windows and Linux.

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
| `monitor --scenario baseline`             | Record Bluetooth status, device presence and input activity until Ctrl+C        |

For USB reads, connect one running controller directly by data cable and unplug its receiver.
The CLI stores backups and logs under `%LOCALAPPDATA%\u2cdo` or `$XDG_DATA_HOME/u2cdo`.

## Offline comparison

`plan` and `restore --check` only read backup files. Add `--diff` to see changed addresses and lengths.

| Profile              | Bluetooth input | Rumble | Timing request                |
| -------------------- | --------------- | ------ | ----------------------------- |
| `stock`              | Generic HID     | Stock  | Stock                         |
| `xbox`               | Xbox            | Off    | Stock                         |
| `xbox-rumble`        | Xbox            | On     | Stock                         |
| `xbox-timing`        | Xbox            | Off    | 12.5 ms, peripheral latency 0 |
| `xbox-rumble-timing` | Xbox            | On     | 12.5 ms, peripheral latency 0 |

Keep each backup with its own `SHA256SUMS`. Backups contain pairing keys and calibration data.
By default, `plan` rebuilds from the verified stock 1.09 payload in bank B. Use `--original FILE` to supply an original backup instead.
Xbox profiles reuse components from the current application or a separate `--source-backup FILE` from the same controller.
The restore check always requires the original backup. If its checksum file is missing, supply an independent `--original-sha256 HASH`.

## Simulate an update

Add `--simulate` to `plan` or `restore --check` to rehearse an update in memory.

```sh
python -m u2cdo plan --current CURRENT.bin --profile xbox-rumble --simulate
python -m u2cdo plan --current CURRENT.bin --profile xbox-rumble --simulate after:write:10
python -m u2cdo restore --check ORIGINAL.bin --current CURRENT.bin --simulate
```

Use `before` or `after`, followed by `erase`, `write`, `verify` or `restart` and a step number starting at 1.
The second example stops after ten simulated writes and rehearses stock recovery on a fresh copy of the interrupted state.

## Investigation

```powershell
.\u2cdo.cmd monitor --scenario baseline
```

Press F8 when a drop occurs, or Enter in the terminal on Linux.
Repeat with vibration disabled in the game and `--scenario no-rumble`.
Use `--duration 600` for a ten-minute run.

## Development

Run `nix flake check` to check formatting, lint, run BasedPyright and run the hardware-free tests.

Use `nix develop` for the individual tools. To run just the tests, use `python -m unittest discover -s tests`.

## Credits

- [U2C Firmware Toolkit](https://github.com/arithon-f/8bitdo-ultimate-2c-toolkit) by Carlos Browne F. and contributors for firmware patches, Linux support and recovery tools
- [juliazero’s toolkit fork](https://github.com/juliazero/8bitdo-ultimate-2c-toolkit) for Windows USB support and simulation
- [Pad8Lab](https://github.com/JehuAlv/Pad8Lab) by JehuAlv and contributors for Xbox-compatible Bluetooth input and rumble on Windows
- [8BitDo 2C reverse engineering](https://github.com/jgus-org/8bitdo-2c-re-flake) by Joshua Gustafson for the flash layout and USB protocols
- [xpadneo](https://github.com/atar-axis/xpadneo) and [SDL](https://github.com/libsdl-org/SDL) for input and paddle mapping references
