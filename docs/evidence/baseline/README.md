# Baseline: the unmodified pinned build on the board (plan 01-09, FND-03)

Everything here was read from the board on 2026-11-25 through `tools/board/guard.py` (installs,
status, Vibe Mode transitions) and, for the log, the vendor CLI's read-only `iris logs --snapshot`.
Device ID, Boot ID, MAC, USB serial and addresses are not recorded in tracked files. Hash values
are the first 8 hex digits.

## Task 1: the unmodified upstream build, installed through the guard

Build: `baseline-a` of plan 01-04 (commit `ecb59355301c`, GSP on, no spike flag), bundle
`Mosaico-Claw-system-update.irisfw`, 6,182,394 bytes, manifest release `0.8.1`,
`minimum_recovery_version` `0.2.0`.

### Before the install (the dump gate, D-13, was open: `guard.py gate` exit 0)

| item | value |
| --- | --- |
| `guard.py identify` | one board, app mode |
| `project_name`, `app_version` | `Mosaico-Claw` 0.8.0 (the factory application) |
| `firmware_mode` | `normal` |
| `crash_count` | 0 |
| other ESP devices on the bus | their by-id names listed before and after (md5 equal); nothing held the Mosaico's two Iris ports |

### The bundle against the dump (T-01-31)

| check | result |
| --- | --- |
| components | four: `partition_table` at 0x8000, `application` at 0x210000, `data` at 0x9E0000 (ui_apps), `data` at 0xD00000 (system); nothing at the bootloader, otadata, nvs, vibe_mode, sysmeta, phy_init or coredump |
| the bundle's partition table sha256 | `637a8e4a`, equal to the dump sentinel's table hash and to the live inventory's |
| `policy.check_bundle_manifest` (inside `guard.py iris-update`) | accepted |

### The install

`guard.py iris-update --bundle .local/build/baseline-a/src/build-ci/Mosaico-Claw-system-update.irisfw`
exited **0** after 94 s. The vendor CLI accepted it, so the fallback (ROM mode and
`write-flash`) was **not** used. Its progress lines, in order: transfer, per-image readback
verification of `main_app`, `ui_apps` and `system`, "protected component already matches;
skipping write: id=1" for the partition table (the vendor skipped the write because the bytes
were already equal), commit, `succeeded 100.0%`, then "validation: target firmware and system
partitions are healthy". This plan issued no erase command; the vendor's on-device update erases
its own target data partitions (`ui_apps`, `system`) before receiving them, which the device log shows
("erasing data partition before receive"). Both are inside the allowed ranges.

### After the install (application mode)

| item | value |
| --- | --- |
| `project_name`, `app_version` | `Mosaico-Claw` **0.8.1** |
| `firmware_mode` | `normal` (this board's name for application mode; it never reports `application`) |
| Device ID | the same as before (compared, not printed) |
| Boot ID | new (the board restarted into the installed image) |
| `crash_count`, `crash_loop_triggered`, `crash_recovery_pending` | 0, false, false |
| `reset_reason` | 3 (software reset after the update) |
| partition table, bootloader sha256 | `637a8e4a`, `46ebaa95`: unchanged |
| 92 s uptime, a second read | still 0.8.1, `normal`, `crash_count` 0 (no rollback to the old image) |

The vendor log snapshot after the boot shows no `panic`, `abort`, `Guru`, `backtrace`, `rollback`
or crash line. The only `E (...)` line is `gpio_install_isr_service ... already installed` (a benign
duplicate-install message; not compared with the factory image). The app logged `Returned from app_main()` and the Wi-Fi station
came up. There is no explicit "mark healthy" log line in this build; "boots" here means the
status above (right version, `normal`, crash counters zero, still running after 90 s).

One log fact for later plans: the retained Iris log buffer printed `ESP-Iris: log buffer overflow;
2850 bytes lost` between the update and the new application's boot, and the new boot's first
2.5 s are missing from the snapshot. A mark printed in the first seconds of `app_main` can be
lost from the live stream, which is what the probe's 10 s replay (plan 01-21) is for.

### FND-03: Vibe Mode by software, after the install

`guard.py enter-vibe` (vendor `iris test enter-recovery`), then `guard.py leave-vibe`
(vendor `iris restart`), each exit 0 and each checked by the guard against `firmware_mode`.
The guard checks only the mode; Device ID and Boot ID were compared here from two status reads.

| step | `firmware_mode` | `project_name` | `app_version` | Device ID | Boot ID |
| --- | --- | --- | --- | --- | --- |
| before | `normal` | `Mosaico-Claw` | 0.8.1 | (reference) | (reference) |
| after `enter-vibe` | `recovery` | `vibe-mode` | 0.4.1 | same | new |
| after `leave-vibe` | `normal` | `Mosaico-Claw` | 0.8.1 | same | new |

`vibe_mode_version`: **0.4.1** (the `app_version` of the `vibe-mode` project; the requirement is
0.2.0 or newer). Layout `mosaico-retained-test-2m-v2`, version 5, equal in both modes; table and
bootloader hashes equal in both modes; `crash_count` 0 in both.

Vibe Mode capability list as the device reports it (`capability_names`, mask 2080639):
`log`, `events`, `status`, `time_sync`, `screen`, `ota`, `crash`, `rpc`, `jobs`, `image`,
`audio`, `mirror`, `files`, `system_update`, `system_inventory`, `task_memory`, `restart`,
`input`. `required_features` is 0.

Not seen: the board did not enter Vibe Mode on its own after the update or after `leave-vibe`
(it did once after the ROM-mode dump in plan 01-08; that sequence was not repeated here).
The AI-button hardware route to Vibe Mode is recorded by plan 01-17.

## Task 2: the probe build, installed through the guard, RAM baseline from the board

Build: `baseline-probe-a`, a fresh clone of commit `86e395a` (the 01-21 probe plus the Task 1
evidence commit; `ma_memprobe` linked, 42 map entries), built once to completion with
`tools/host/docker_build.sh` in the digest-pinned image. The first attempt (same commit) stopped
at the component manager with a connection reset from the registry before any compile; nothing
was installed or changed, the label was replaced and the same build re-run, and it passed.
`dependencies.lock` is byte-identical before and after (sha256 `49a02eef...`, equal in the working
tree and in the clone), so no lock commit and no `UPSTREAM.md` change were needed. Patch `spi2_sct_fix` applied. The
build's `sdkconfig` has `CONFIG_APP_CLAW_MOSAIC_GSP_ENABLE=y`, `CONFIG_BT_ENABLED=y` and
`CONFIG_BT_CLASSIC_ENABLED=y` (A2DP on, NimBLE off): **the numbers below are from the product
build with the GSP UI on and Bluetooth classic enabled (Pitfall 13), not from a spike.**

| item | value |
| --- | --- |
| app image `Mosaico-Claw.bin` | 6,913,472 bytes (84.4% of `main_app`, 8,192,000); 1,584 more than `baseline-a` (6,911,888) |
| `.irisfw` | 6,183,065 bytes; release `0.8.1`; four components; its partition table sha256 `637a8e4a` equals the dump's; same `ui_apps` (`12d9c953`) and `system` (`42e3b651`) members as `baseline-a` |
| install | `guard.py iris-update`, exit 0 after 92 s; the vendor CLI accepted it, no fallback used |
| device ID across the install | same |

### Boot baseline (printed by the device, parsed from its log)

Two captures on two boots: capture 1 is the first boot after the install, capture 2 the boot
after a `enter-vibe` / `leave-vibe` round trip (below). Each is a snapshot of the vendor's retained
log 60 to 70 s after boot (status uptime 66.9 s and 68.7 s), scrubbed with
`tools/ci/scrub.py --mode serial` (`--check` clean) and reduced to its `MAMEM` lines:
`boot.mamem.txt` (capture 1, 31 lines) and `boot.capture2.mamem.txt` (capture 2, 30 lines);
`python3 tools/ci/parse_mem.py <file>` exits 0 on each, 16 rows, no missing sequence number.
They are two files because the parser refuses one log that spans two boots. The label `boot`
is the first mark in `app_main`; the plan's `board`, `fs`, `ui`, `wifi`, `audio` and `claw`
each have a `.pre` and `.post` mark (Wi-Fi has four), and the last mark is `healthy`.

Values are bytes; a range `lo..hi` is the minimum and maximum over the two captures, a single
number means the two captures agree exactly.

| label | t_us (cap 1 / cap 2) | int_free | int_largest | dma_free | dma_largest | psram_free |
| --- | --- | --- | --- | --- | --- | --- |
| `boot` | 76,260 / 76,260 | 278,707 | 196,608 | 246,871 | 196,608 | 26,710,224 |
| `board.pre` | 415,710 / 415,436 | 268,855 | 196,608 | 237,019 | 196,608 | 26,658,096 |
| `board.post` | 668,372 / 668,334 | 254,991 | 188,416 | 223,155 | 188,416 | 26,652,268 |
| `fs.pre` | 692,840 / 692,806 | 253,015 | 188,416 | 221,179 | 188,416 | 26,652,016 |
| `fs.post` | 766,961 / 766,879 | 248,371 | 180,224 | 216,535 | 180,224 | 26,642,240 |
| `ui.pre` | 799,014 / 799,024 | 247,699 | 180,224 | 215,863 | 180,224 | 26,625,792 |
| `ui.post` | 1,709,353 / 1,709,665 | 211,855..211,859 | 147,456 | 180,019..180,023 | 147,456 | 22,418,160..22,418,176 |
| `wifi.pre` | 1,722,536 / 1,722,848 | 211,855..211,859 | 147,456 | 180,019..180,023 | 147,456 | 22,418,160..22,418,176 |
| `wifi.init.post` | 1,849,058 / 1,849,396 | 147,487..147,491 | 81,920 | 115,651..115,655 | 81,920 | 22,351,064..22,351,080 |
| `wifi.start.pre` | 1,877,293 / 1,880,135 | 147,487..147,491 | 81,920 | 115,651..115,655 | 81,920 | 22,351,064..22,351,080 |
| `wifi.post` | 2,171,812 / 2,232,347 | 144,911..145,159 | 77,824 | 113,075..113,079 | 77,824 | 22,346,832..22,347,028 |
| `audio.pre` | 4,266,959 / 4,313,945 | 135,339..141,599 | 61,440..73,728 | 103,503..109,763 | 61,440..73,728 | 22,341,964..22,343,604 |
| `audio.post` | 4,390,294 / 4,437,284 | 122,919..129,179 | 57,344..63,488 | 91,083..97,343 | 57,344..63,488 | 22,339,528..22,341,180 |
| `claw.pre` | 4,403,570 / 4,450,560 | 122,919..129,179 | 57,344..63,488 | 91,083..97,343 | 57,344..63,488 | 22,339,528..22,341,180 |
| `claw.post` | 6,138,929 / 6,183,997 | 109,927..109,947 | 43,008..45,056 | 78,091..78,111 | 43,008..45,056 | 22,184,372..22,184,828 |
| `healthy` | 6,208,195 / 6,215,929 | 92,187..92,207 | 31,744 | 60,351..60,371 | 31,744 | 22,059,596..22,060,056 |

Change from the previous mark, in bytes (range over the two captures):

| label | d_int_free | d_int_largest | d_dma_free | d_dma_largest | d_psram_free |
| --- | --- | --- | --- | --- | --- |
| `board.pre` | -9,852 | 0 | -9,852 | 0 | -52,128 |
| `board.post` | -13,864 | -8,192 | -13,864 | -8,192 | -5,828 |
| `fs.pre` | -1,976 | 0 | -1,976 | 0 | -252 |
| `fs.post` | -4,644 | -8,192 | -4,644 | -8,192 | -9,776 |
| `ui.pre` | -672 | 0 | -672 | 0 | -16,448 |
| `ui.post` | -35,844..-35,840 | -32,768 | -35,844..-35,840 | -32,768 | -4,207,632..-4,207,616 |
| `wifi.pre` | 0 | 0 | 0 | 0 | 0 |
| `wifi.init.post` | -64,368 | -65,536 | -64,368 | -65,536 | -67,112..-67,080 |
| `wifi.start.pre` | 0 | 0 | 0 | 0 | 0 |
| `wifi.post` | -2,576..-2,332 | -4,096 | -2,576 | -4,096 | -4,232..-4,052 |
| `audio.pre` | -9,572..-3,560 | -16,384..-4,096 | -9,572..-3,316 | -16,384..-4,096 | -4,868..-3,424 |
| `audio.post` | -12,420 | -10,240..-4,096 | -12,420 | -10,240..-4,096 | -2,436..-2,424 |
| `claw.pre` | 0 | 0 | 0 | 0 | 0 |
| `claw.post` | -19,232..-12,992 | -18,432..-14,336 | -19,232..-12,992 | -18,432..-14,336 | -156,808..-154,700 |
| `healthy` | -17,740 | -13,312..-11,264 | -17,740 | -13,312..-11,264 | -124,776..-124,772 |

- Boot to `healthy`: internal free falls by 186,500 and 186,520 bytes (278,707 to 92,207 and 92,187),
  the largest internal block from 196,608 to **31,744 bytes** in both captures, and PSRAM free by about 4.65 MB.
  Internal and DMA-capable numbers differ by a constant 31,836 bytes (free) in every row and are equal
  for the largest block: on this board the largest internal block is always DMA-capable.
- The biggest steps in internal free: the UI (`ui.pre` to `ui.post`: -35.8 KB and -4.2 MB of PSRAM),
  Wi-Fi init (`wifi.pre` to `wifi.init.post`: -64.4 KB, with the largest block falling by 64 KB),
  and the agent (`claw.pre` to `claw.post`: -13.0 to -19.2 KB, plus about 155 KB of PSRAM).
- Spread between the two captures: at `healthy` 20 bytes of internal free and none in the largest
  block; the spread appears from `wifi.post` onwards and is up to 6,260 bytes of internal free at
  `audio.pre` (about 2 s after Wi-Fi start, where background tasks race), 12,288 bytes in its largest block.
- Time to `healthy`: 6,208,195 and 6,215,929 us on the device's `esp_timer` clock (the clock starts
  after the second-stage bootloader, so ROM and bootloader time is not in it). The `boot` mark sits at 76,260 us in both.

### Cross-check against the vendor's device-status memory snapshot

Read from `iris device-status` for the same boots, at the status uptimes above:
`free_internal` 92,887 (capture 1) and 92,867 (capture 2); `min_free_internal` 59,828 and 59,808
(the lowest internal free since boot); `free_spiram` 22,074,888 and 22,075,468. The `healthy` mark's
`int_free` is 92,207 and 92,187: the status number is 680 bytes higher in both, read about 60 s later.
It confirms the internal free number's scale (the plan asked for exactly this). The status has no
largest-block field. For the probe's own cost: `baseline-a` (no probe) read `free_internal` 96,443 and
`min_free_internal` 63,384 at 19 s of uptime; the probe build reads 3,556 bytes lower on `min_free_internal`
(59,828), the size of the probe's static RAM, though the two reads are 48 s apart in uptime and so not an exact subtraction.

### Limits of these numbers

- **The probe moves the number it measures.** Its static RAM is 3,476 bytes (01-21), so every
  `int_free` and `dma_free` here is about 3.4 KB lower than the same build without the probe.
  The largest-block columns are not affected by that bias in the same way, but a fixed 3.4 KB
  placement can change which block is largest.
- Both captures are of the same image on the same board after a restart: they show repeatability
  of a boot, not variation across Wi-Fi networks or settings. Wi-Fi was connected in both.
- Internal free after boot keeps changing (weather fetch, UI updates); `healthy` is the mark at
  6.2 s, not a steady state.

### The replay and the log buffer

The live log stream is lossy: the Iris log buffer overflowed during boot in both captures
(`ESP-Iris: log buffer overflow; ... bytes lost`) and the live stream lost mark 0 (capture 1) and marks 0 and 1
(capture 2). The probe's replay, 10 s after boot, printed all **16** records it holds
(sequence 0 to 15, the number of marks this configuration makes; the ring has 48 slots) and the
parser took the missing rows from it. The replay is complete in both captures: no gap, no `unnamed` label,
and the replayed lines are byte-identical to the originals that did arrive (the parser dropped 15 and 14 repeats).

### Vibe Mode again, with the probe build installed (FND-03)

`guard.py enter-vibe` (exit 0, `firmware_mode` `recovery`, `vibe-mode` 0.4.1, same Device ID, new Boot ID),
then `guard.py leave-vibe` (exit 0, `firmware_mode` `normal`, `Mosaico-Claw` 0.8.1, same Device ID, new Boot ID).
After the install and before the round trip: `crash_count` 0, `crash_loop_triggered` false, no panic, abort
or rollback line in either log. The board did not enter Vibe Mode on its own.

## Human display check

The user confirmed the panel on the probe build on 2026-11-25, verbatim "screen ok" (asked: stock UI, tap and swipe, no corrupted bands).
