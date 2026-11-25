# Bench facts for the user's ESP-Mosaico board (plan 01-08)

Everything here was read from the board on 2026-11-25 through `tools/board/guard.py`
(identity from sysfs, then the vendor CLI's read-only `iris device-status --inventory`).
Nothing was written to the board. USB serial, MAC and device id are not recorded in tracked
files: they live in `.local/board.json` (mode 600, ignored by git). In this file the MAC
appears as `<mac>`. Hash values are the first 8 hex digits.

## Identity (observed on the board on 2026-11-25)

| item | value |
| --- | --- |
| USB identity in app mode | vendor `303a`, product `4002`, product string `ESP-Iris Mosaico Claw` |
| by-id nodes | `usb-Espressif_ESP-Iris_Mosaico_Claw_<mac>-if00` (Iris console) and `...-if02` (Iris data) |
| USB serial equals the hardware MAC | yes (12 hex digits, same value in `hardware_mac` of the device status) |
| other ESP devices on the bus | three `303a:1001` USB Serial/JTAG units, one `1a86:7523` and one `1a86:55d3` serial adapter; none was opened, reset or probed |
| by-id list before and after the status reads | identical |

The vendor CLI's `iris list` is passive: it listed every serial endpoint (including the other
boards) as `state: discovered` with no ownership and opened none of them. Automatic admission
only considers Iris descriptors (`303a:4002`), and the ROM and USB Serial/JTAG ids are refused
by `iris_usb_allowed`. The status reads opened the board's own two Iris CDC interfaces and nothing else.

## Live status (read-only, `guard.py iris-status`)

| field | value | note |
| --- | --- | --- |
| `firmware_mode` | `normal` | the guard's `leave-vibe` waits for `application`, which this firmware never reports (see below) |
| firmware (`project_name`, `app_version`) | `Mosaico-Claw` 0.8.0 | the factory Mosaico Claw application; the fork's upstream pin is 0.8.1 |
| `mode` | `develop` | |
| `chip_target`, `board_id` | `esp32s31`, `esp-mosaico` | |
| `product_contract` | `esp-mosaico/v2` | |
| `layout_id` | `mosaico-retained-test-2m-v2` | equals the layout research Pattern 3 assumed |
| `layout_version` | 5 | |
| partition table sha256 (live inventory) | `637a8e4a...` | the 4 KiB table sector as the vendor hashes it |
| bootloader sha256 (live inventory) | `46ebaa95...` | |
| running app ELF sha256 (`firmware_sha256`) | `ce9f5d16...` | |
| `recovery_abi` | 2 | the only recovery field the normal-mode status carries |
| Iris transport | USB, `transport` 1, `link_count` 2 (control on `-if00`, data on `-if02`) | |
| `crash_count`, `crash_loop_triggered` | 0, false | |

### Vibe Mode (recovery) version: observed later, see below

In normal mode the status has no recovery version field, so it was not known when this table
was read. It was observed after the dump (section "State after the dump").

## ROM mode and the full flash dump (D-13), 2026-11-25

| item | value |
| --- | --- |
| ROM entry | software, `guard.py enter-rom` (esptool's own `UnixTightReset` on the app `-if00` port); first attempt succeeded, no BOOT+POWER needed |
| ROM USB identity | vendor `303a`, product `0020`, product string `ESP32-S31`, same USB port path as the app mode device |
| ROM USB serial | the MAC in colon form (`xx:xx:...`), so the guard's match on the stored MAC holds in ROM mode too |
| ROM by-id name | `usb-Espressif_ESP32-S31_<mac>-if00` (one interface; the app mode `-if02` node is absent) |
| esptool | 5.6.0 from the board venv (the plan says 5.7.0; superseded by the approved 14-day cooldown re-lock in 01-04); the S31 stub flasher loaded and ran |
| reads | two reads of `0x1000000` bytes (16 MiB) from offset 0, in one session with the stub |
| read speed (A16) | 321.8 s (417 kbit/s) and 305.0 s (440 kbit/s); the whole `dump` took about 10.5 min |
| size | 16777216 bytes each, equal to the NOR size |
| sha256 prefixes | `a.bin` `4fee7af2`, `b.bin` `4fee7af2`: equal (the guard also compares the files byte for byte) |
| files outside the repo | `~/mosaico-assist-backup/20261125-dump/{a.bin,b.bin}`, directory mode 700, files mode 600 |
| partition table | the 4 KiB table sector of the dump (sha256 starts `637a8e4a`) decodes and **equals `partitions_16MB.csv`: true**; its hash equals the live `partition_table_sha256` from the vendor inventory read before the dump |
| decoder used | `policy.decode_partition_table` in the guard (pure Python, checked against IDF's `gen_esp32part.py` output in 01-03). The plan's decode in the network-less container was **not** used; no container was started and the dump was not handed to any other tool |
| sentinel | `.local/dump_gate.json` (mode 600) written only after equal hashes, size and table equality; `guard.py gate` exits 0 and re-hashes both images |
| other ESP devices | the three `303a:1001` units and two `1a86` adapters were not opened; their by-id names are unchanged |

The dump is treated as secret. NVS may hold Wi-Fi credentials and tokens, and the flash is not
encrypted. Nothing opened, listed, searched, copied or uploaded the images; only the partition
table sector and the hashes were read by the guard. Later dumps are secret too. The SPI NAND is
**not** covered by this dump (D-13).

No write or erase of any kind was issued by this plan.

### The write refusal rests on offline tests only

The plan asked for a live `guard.py write-flash` refusal, once with no sentinel. That live probe
was **not run**: the user ruled that no `write-flash` may be issued against the board in any form.
The refusal criterion is covered by the offline suite only (`python3 -m unittest discover -s
tools/board`, 253 tests, no hardware): the no-sentinel, unequal-hash, other-MAC and missing-image
cases of the dump gate each exit 5 with an empty spawn recorder, and 46 mutations of the guard
and session code were caught in 01-03. The live gate itself (`guard.py gate` exit 0 after the
dump) was exercised for real.

## State after the dump

The guard's `dump` uses no reset, and the dump session ended with the board in ROM mode. Shortly
after the session closed, the board left ROM mode on its own and enumerated again as
`303a:4002`, product string `ESP-Iris Mosaico Vibe Mode` (by-id `usb-Espressif_ESP-Iris_Mosaico_Vibe_Mode_<mac>-if00`
and `-if02`), running **Vibe Mode**, not the Mosaico Claw it ran before. `guard.py identify` finds
one board in app mode. No reset was issued by the guard or by Claude.

Read-only vendor status in that state (`guard.py iris-status`):

| field | value |
| --- | --- |
| `project_name` | `vibe-mode` |
| `app_version` | **0.4.1**: this is the Vibe Mode version (0.2.0 or newer holds) |
| `firmware_mode` | `recovery` |
| `layout_id`, `layout_version` | `mosaico-retained-test-2m-v2`, 5 (same as in normal mode) |
| partition table / bootloader sha256 | `637a8e4a...` / `46ebaa95...`: identical to the values read in normal mode |
| `reset_reason` | 3 (software reset) |
| `firmware_sha256` (Vibe Mode ELF) | `6c526a66...` |
| `crash_count` | 0 |

The Mosaico Claw application was not touched: the dump read flash only, and the bootloader and
table hashes are unchanged.

### Open question: why did the board leave ROM mode by itself and boot Vibe Mode?

Evidence: `guard.py dump` ends its session with `reset: no-reset` (no `reset_chip` call), and
nothing else (guard, vendor CLI, Claude) touched the board between the end of the dump and the
next read. By the time the next command ran, the board had re-enumerated as `303a:4002` and was
running Vibe Mode (`firmware_mode` `recovery`, `reset_reason` 3, uptime a few seconds), not the
Mosaico Claw it ran before the ROM entry. The bootloader and partition-table hashes were the same
before and after, and no write was issued, so the selection came from a boot flag, not from flash
content. Not established: whether the trigger is the software ROM entry (`UnixTightReset` on the
Iris port), the end of the esptool session (port close), or the ROM/USB behaviour of the S31
after a stub session. It was not repeated, to avoid a second unrequested mode change.

Consequence for later plans (01-09 and anything using mode transitions): after a software
`enter-rom` plus a stub session, expect the board to come back in **Vibe Mode**, not the
application, and plan for it (`leave-vibe` now waits for `normal`). A power cycle returned it to
the application (below).

## Final state after the power cycle (observed 2026-11-25)

The user powered the board off and on without holding BOOT. Read-only `guard.py identify` and
`guard.py iris-status` then showed the pre-dump state exactly:

| check | before the dump | after the power cycle |
| --- | --- | --- |
| `guard.py identify` | one board, app mode | one board, app mode, product string `ESP-Iris Mosaico Claw` |
| `project_name`, `app_version` | `Mosaico-Claw` 0.8.0 | `Mosaico-Claw` 0.8.0 |
| `firmware_mode` | `normal` | `normal` |
| partition table sha256 | `637a8e4a...` | equal |
| bootloader sha256 | `46ebaa95...` | equal |
| running app ELF sha256 | `ce9f5d16...` | equal |
| `layout_id`, `recovery_abi`, `crash_count` | `mosaico-retained-test-2m-v2`, 2, 0 | equal |
| `reset_reason` | 1 (power on) | 1 (power on) |
| other by-id names (three `303a:1001`, two `1a86`) | present | identical list |

## Backup directory

`~/mosaico-assist-backup/20261125-dump/` (mode 700, outside the repo) holds `a.bin`, `b.bin`,
`SHA256SUMS` (from the full hashes in the sentinel; `sha256sum -c` passes) and `dump-meta.json`
(non-secret facts, no MAC or serial), all mode 600. The guard writes only the images and the
sentinel; the other two were added by hand after the dump.
