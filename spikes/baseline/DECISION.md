---
spike: baseline
requirement: FND-03, FND-05
status: GO
decided: 2026-11-25
reason: both builds boot, Vibe Mode is entered and left by software, the RAM baseline is printed by the device twice (92 KB free, 31.7 KB largest block)
fallback: none
blocking: none
affects_phases: [2, 3, 4, 5]
versions: {idf: 2b10d12, fw: 86e395a, app: 0.8.1, vibe_mode: 0.4.1}
numbers:
  firmware_installs_count: 2
  vibe_mode_round_trips_count: 2
  captures_count: 2
  replay_lines_count: 16
  app_size_bytes: 6913472
  boot_time_ms: 6208
  boot_int_free_bytes: 278707
  boot_int_largest_bytes: 196608
  boot_dma_free_bytes: 246871
  boot_dma_largest_bytes: 196608
  boot_psram_free_bytes: 26710224
  healthy_int_free_bytes: 92207
  healthy_int_largest_bytes: 31744
  healthy_dma_free_bytes: 60371
  healthy_dma_largest_bytes: 31744
  healthy_psram_free_bytes: 22059596
  healthy_int_free_spread_bytes: 20
  probe_static_ram_bytes: 3476
reference_only: {}
evidence:
  - docs/evidence/baseline/README.md
  - docs/evidence/baseline/boot.mamem.txt
  - docs/evidence/baseline/boot.capture2.mamem.txt
what_would_change_this: a failed display check on the probe build (corrupted bands, no touch), a rollback or crash record on a later install of the same image, or a baseline taken with a different configuration (GSP off, Bluetooth classic off)
---

## What was measured

FND-03: that a build installed through the guard boots on the user's board and that Vibe Mode
(`vibe_mode` at 0x20000) can still be entered by software afterwards. FND-05: the internal RAM
the unmodified product leaves free at boot and after each subsystem start, printed by the device.

## How

Two installs through `guard.py iris-update`: the unmodified upstream build (`baseline-a`) and the
probe build (`baseline-probe-a`, commit `86e395a`), each followed by `iris-status`, a log snapshot
and an `enter-vibe` / `leave-vibe` round trip checked for `firmware_mode`, the same Device ID and
a new Boot ID. The numbers are the `MAMEM` lines of two boots, scrubbed and parsed with
`tools/ci/parse_mem.py`; `boot.mamem.txt` (capture 1) is the source of every `boot_` and `healthy_`
value above. Details, the full table and the cross-check against `device-status` are in
`docs/evidence/baseline/README.md`.

## Result

- Both installs exited 0 with no fallback; 0.8.0 became 0.8.1, no crash record, no panic or rollback line.
- Vibe Mode 0.4.1 was entered (`recovery`) and left (`normal`) after each install, with the same Device ID
  and a new Boot ID each time. The AI-button route is recorded by plan 01-17, not here.
- At `healthy` (6,208 ms after the `esp_timer` clock starts) the product build with the GSP UI on and
  Bluetooth classic enabled has 92,207 bytes of internal heap free, of which the largest block is
  31,744 bytes (`dma_largest` equals `int_largest` in every row). Capture 2 differs by 20 bytes of free
  internal heap and not at all in the largest block.
- `boot_time_ms` is the `healthy` mark's `t_us` divided by 1000 and excludes ROM and bootloader time.
- Limit (Pitfall 13): the probe's 3,476 bytes of static RAM lower every `int_free` and `dma_free` by
  about 3.4 KB. Later spikes report their own before/after delta against this baseline, not their absolute numbers.
- The live log stream lost the first marks in both captures; the probe's replay (16 records) restored them.

## Decision

GO. The retained layout and Vibe Mode survive a System Update of this build, and the headroom for the
Phase 2 spikes is what the table in the evidence README shows: about 31 KB for the largest contiguous
internal block is the number to watch. The plan's human display check (stock UI, touch, no corrupted
bands) on the probe build is a separate user confirmation recorded in the plan summary.

Human display check, done: the user confirmed the panel on the probe build on 2026-11-25, verbatim "screen ok" (asked: stock UI, tap and swipe, no corrupted bands).
