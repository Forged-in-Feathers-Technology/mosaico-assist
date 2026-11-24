# tools/board: the guarded board wrapper

Everything Claude does to the ESP-Mosaico board goes through `guard.py`. The board shares
a USB bus with other ESP boards, and `vibe_mode` (the recovery firmware at `0x20000`) cannot
be restored without the 16 MB dump and the user. The guard exists so that a wrong argument,
a renumbered port or a stale plan cannot reach either.

This is a guard against accidents, not a sandbox. The agent and the user share one Unix
account, so nothing here can stop a process that runs `esptool` directly. The rule is a
project rule: Claude writes only through `guard.py`, and the tests make that path hard to
get wrong.

## What it does

- Finds the board by USB identity (vendor `0x303a`, the app or ROM product id, USB serial
  equal to the MAC in `.local/board.json`) from sysfs, without opening any port. Zero
  matches and two matches are both refused. The port it hands to esptool is the
  `/dev/serial/by-id/...-if00` link that resolves to that device; a `ttyACM` or `ttyUSB`
  argument is refused.
- Asks `policy.py` about every argument and every range before it spawns anything. The
  partition geometry is parsed from `partitions_16MB.csv` and `sdkconfig.defaults`, never
  retyped.
- Requires the verified dump (D-13) before any write, Iris update or Vibe Mode
  transition: two reads with equal sha256, the MAC, and a decoded partition table equal to
  the CSV. The images are re-hashed on every use; the sentinel alone is not trusted.
- Takes a non-blocking lock on `.local/board.lock`. A second guard run is refused.
- Hands the esptool work to `session.py` as a JSON plan. The session re-validates the
  ranges with the real file sizes and hashes, re-checks the chip and the MAC inside the one
  open connection, writes, verifies and resets.

| Range | Tier | Rule |
| --- | --- | --- |
| wholly inside `main_app`, `ui_apps` or `system` | allow | after the dump gate |
| `nvs` | allow only with `--allow-nvs` | it holds the device's secrets |
| bootloader, partition table, `otadata` | ask | written only if byte-equal to the dump, or the user approved that exact file |
| `vibe_mode`, `sysmeta`, `phy_init`, `coredump`, gaps, offset 0, above 16 MiB, any range crossing two regions | refuse | no exception |

A partition table that differs from `partitions_16MB.csv`, or a bootloader that is not an
ESP32-S31 image, is refused even when approved.

## Running it

```
python3 tools/board/guard.py identify
python3 tools/board/guard.py enter-rom
python3 tools/board/guard.py dump --out ~/mosaico-board-backup/YYYYMMDD
python3 tools/board/guard.py gate
python3 tools/board/guard.py write-flash 0x210000 build/main.bin
python3 tools/board/guard.py verify-flash 0x210000 build/main.bin
python3 tools/board/guard.py iris-status
python3 tools/board/guard.py iris-update --bundle app.irisfw
python3 tools/board/guard.py enter-vibe | leave-vibe
python3 tools/board/guard.py check-manifest manifest.json
```

`write-flash`, `dump`, `verify-flash` and `enter-rom` run inside the board venv
(`.local/venv-board`). It is not installed until the package approval in 01-04; until then
the guard stops with exit 6 before spawning anything. The Iris commands run the vendor CLI,
which installs its own unhashed requirements on first use; the guard refuses them until the
user creates `.local/vendor-approved`.

A dump is read in ROM mode with the stub flasher (`read-flash` does not work without it),
twice in one session, into a new directory outside the repository with mode 700. An existing
dump is never overwritten.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | done |
| 1 | the esptool session or the vendor command failed |
| 3 | refused by policy |
| 4 | identity failure: no board, two boards, wrong serial, no by-id link |
| 5 | dump gate not satisfied |
| 6 | needs a step from the user: ROM mode, approval file, board venv, vendor approval, a verify after an interrupted write |
| 7 | another guard run holds the board lock |

## Files under `.local/` (never committed)

| File | Written by | Holds |
| --- | --- | --- |
| `board.json` | 01-08 | `mac`, `usb_serial`, `app_pid`, `rom_pid`, optionally `device_id` |
| `dump_gate.json` | `dump` | the sentinel: `mac`, `sha256_a`, `sha256_b`, `size`, `partition_table_sha256`, `dump_dir`, `created_at` |
| `ask-approved.json` | the user | `{"parts": [{"addr": 8192, "sha256": "<file sha256>"}]}`; consumed once |
| `vendor-approved` | the user | any text; allows the vendor CLI to run |
| `session.log.json` | `session.py` | `complete` is false from the first write until the last step succeeded |
| `board.lock`, `plan.json`, `staged/` | the guard | the lock, the last plan, the bundle copy the vendor CLI was given |

## An interrupted write

If a write session dies, `session.log.json` stays `complete: false`. The guard then refuses
every write, Iris update and Vibe Mode transition (exit 6) until a `verify-flash` of the same
offsets and files succeeds. For an interrupted `iris-update`, extract the components from the
`.irisfw` (it is a zip) and verify them at the offsets in the manifest.

## What it never does

- No erase of any kind, no `--force`, no argument file, no `--no-stub` dump, no port argument.
- No bypass flag or environment variable. A range is changed in `policy.py`, with a test.
- It never exposes `mosaico.py recover` or the native flash path, and it refuses Iris
  bundles that carry a recovery or bootloader component, a component at `vibe_mode`, or a
  partition table that differs from the dump.
- It never opens a serial port itself. Only `session.py` does, once, through esptool.

## Serial opens on the bench

Iris arms its download trigger on opposing DTR and RTS levels held for 40 ms to 1.5 s.
`pyserial` asserts both lines when a port is opened, and a script that toggles one of them
can reboot the board in the middle of a measurement. Any read-only monitor must open the
port with `dsrdtr=False` and `rtscts=False` and never set DTR or RTS. Do not run `esptool`
with its default reset against the app port.

## Tests

```
python3 -m unittest discover -s tools/board
```

No hardware, no esptool, no vendor CLI. Every external command is a recorder, and the
subprocess tests put stub executables first on `PATH` that fail the test if they run.
