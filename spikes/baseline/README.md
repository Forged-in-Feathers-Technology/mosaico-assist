# spikes/baseline: the RAM baseline and the Vibe Mode check (plan 01-09)

This is not a spike project: there is no code here, only the decision record
([DECISION.md](DECISION.md)). The numbers belong to the **product build** (`main/` plus
`components/ma_memprobe`, GSP UI on, Bluetooth classic enabled), built from commit `86e395a` with
`tools/host/docker_build.sh` and installed on the board with `tools/board/guard.py iris-update`.

## How the numbers were taken

1. The device prints one `MAMEM` line per mark (`ma_mem_mark`, plan 01-21): sequence, time since the
   `esp_timer` clock started, label, and internal free and largest, DMA-capable internal free and
   largest (`MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL`), and PSRAM free. 16 marks are made per boot,
   from `boot` (first statement of `app_main`) to `healthy`.
2. 10 s after boot the probe prints its retained records again, because the Iris log buffer drops
   the first lines of a boot. Capture 1 lost mark 0 and capture 2 marks 0 and 1 from the live stream;
   the replay restored them.
3. The vendor's `iris logs --snapshot` was taken about 60 s after boot, scrubbed with
   `tools/ci/scrub.py --mode serial`, and the `MAMEM` lines were parsed with
   `tools/ci/parse_mem.py`. Two boots, two files in `docs/evidence/baseline/`.
4. `iris device-status` for the same boots gives an independent internal free number (higher by 680 bytes
   at about 60 s of uptime).

## Which build they belong to

The 01-21 probe plus the unmodified product: `Mosaico-Claw.bin` 6,913,472 bytes, release `0.8.1`,
`dependencies.lock` unchanged. The unmodified upstream image (`baseline-a`, 6,911,888 bytes) was
installed first and is the build the first Vibe Mode round trip was done on.

## The limit (Pitfall 13)

- The probe's 3,476 bytes of static RAM make every free number about 3.4 KB lower than without it.
- Numbers from a standalone spike (no display, no Bluetooth classic, no agent) are not comparable to
  these. A spike reports its before/after delta for the subsystem it adds; headroom is this baseline
  minus that delta.
- The baseline is one configuration on one board with Wi-Fi connected; it is repeatable (two boots, 20 bytes
  apart at `healthy`) but it is not a worst case: `min_free_internal` since boot was 59,828 bytes.
