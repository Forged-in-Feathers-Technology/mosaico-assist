# Spike S6: wake word, the bench app and the SYSTEM image (plan 01-15)

Question: can ESP-SR 2.6.1 load WakeNet models by filesystem path from the SYSTEM LittleFS
image, with no `model` partition (the retained layout has none), and what do two models cost
in space (A4, A11), CPU and memory? The scorer and prompt script are in `scripts/` (plan 01-24);
the human bench is plan 01-16. DECISION.md is written after the board runs, not here.

Status: **concluded 2026-11-26: NO-GO for wake word under the fixed layout; push-to-talk fallback (decision 06).**
Three load routes on the board, none started WakeNet: run 1 (wake-c, loose files by path) found both models and then WakeNet10
reported `can not find model ... in sr_models` (AFE with VAD only); run 2 (wake-d, packed `srmodels.bin`, two models) loaded and then went silent after
`AFE_CONFIG`; run 3 (wake-e, packed, one model) stops inside `afe create_from_config` on every boot. The human bench (plan 01-16) was not run.
Details under "Board results" and "Run 3 result and conclusion".

## What is here

| Path | Role |
| --- | --- |
| `app/` | the bench app on the `spikes/_template` skeleton: mounts `system` read-only at `/system`, calls `srmodel_host_init("/system/srmodels.bin")` (run 2; run 1 used `esp_srmodel_init("/system/srmodel")`), one AFE with both models (M channel, AEC off, VAD on, NS off, LOW_COST, mode 95), microphone from the BSP codec path (`bsp_audio_codec_microphone_init`, 16 kHz mono, 42 dB like the product), prints `WAKE`, `SPIKE_CPU` (every 10 s), `WAKE_LOAD`, `WAKE_RTS` (per-task run-time counters every 60 s) and MAMEM marks (`wake.start`, `wake.models`, `wake.afe`, `wake.t60`) |
| `scripts/make_system_image.py` | stages both models into a copy of the product's system tree in the layout of esp-sr's `movemodel.py` (`srmodel/<name>/wn10_data` and `_MODEL_INFO_`, the `p2` builds for esp32s31), builds the 3000K image the way the product build does, prints and records the fit |
| `fixtures/system-image-report.json`, `fixtures/host-build.json` | the numbers below, from plan 01-15's host run |

Logging rules: one `WAKE t_ms=.. model=.. idx=.. frame_ms=..` line per wake event and nothing else about
audio. Samples exist only in the buffer handed to the AFE; nothing is logged, stored or sent. If the microphone
cannot be opened the app says so (`WAKE_LOAD source=synthetic reason=..`) and feeds low-level pseudo-random
samples at the real frame rate, which tests the plumbing and the timing log but cannot wake a model.
`-DWAKE_VARIANT=mosaico` or `hiesp` builds the single-model variants for plan 01-15 task 2.

## The SYSTEM image (measured on the host, 2026-11-26)

The system partition is 3000K = 3,072,000 bytes = 750 LittleFS blocks of 4096. The product's own tree
(2,138,737 bytes) already uses **729 blocks**; rebuilt here with the product's recipe it reproduces that count
exactly, so the numbers below are on the product's scale. Free: 21 blocks = **86,016 bytes**.

| tree | fits | free bytes |
| --- | --- | --- |
| product tree alone | yes | 86,016 |
| product tree + wn10_mosaico (803,327 bytes) | **no** | short by 737,280 |
| product tree + wn10_hiesp (523,146 bytes) | **no** | short by 454,656 |
| product tree + both | **no** | short by 1,269,760 |
| spike tree (see below) + wn10_mosaico | yes | 573,440 |
| spike tree + wn10_hiesp | yes | 856,064 |
| spike tree + both | yes | **40,960 (10 blocks)** |

So the models do not fit next to the product's SYSTEM content: Phase 2 must free at least 1.27 MB there (the
Chinese UI font alone, 1.18 MB, is not enough for both models), move content, or ship one model.

### What the spike image drops, and who depends on it

The spike image is the product tree minus two entries: `fonts/NotoSansSC-Regular-sub.ttf` (1,182,444 bytes) and
`.recovery/music/Canon.mp3` (120,393 bytes), plus both models. It is the smallest cut that fits both models with
spare blocks (read from the numbers above: the font alone leaves it 20 blocks (81,920 bytes) short). Everything else is kept.

- The spike app reads `/system/srmodel` and nothing else on that partition.
- ESP-Iris, `esp_mosaico_boot`, `esp_mosaico_app_recovery` and the Vibe Mode firmware never open or read the
  `system` partition: their partition lookups are `otadata`, `phy_init`, `sysmeta`, `coredump`, application
  slots and the partition names the System Update plan carries; the update only writes it (grep over
  `third-party/esp-mosaico-utils/{ESP-Iris,esp-mosaico-vibe-mode}`, 2026-11-26). Vibe Mode's own LittleFS is
  on the SPI NAND (`app_storage`), not on this partition.
- The product's `main_app` is not running while the spike is installed, so the font (used by its UI) and the
  demo track (seeded from `.recovery`, UNKNOWN licence) are not needed. Restoring the product bundle rewrites the
  whole partition, so both come back. The data in `/nand` is never touched.

## Build, bundle, install

```
tools/host/docker_build.sh LABEL --project spikes/06-wakeword/app          # LABEL is new each time
python3 spikes/06-wakeword/scripts/make_system_image.py --out .local/build/LABEL/system.bin --report .local/system-image.json
python3 spikes/_template/tools/package_spike_irisfw.py --build-dir .local/build/LABEL/src/build-ci --system-image .local/build/LABEL/system.bin --output .local/build/LABEL/spike-wake.irisfw
python3 tools/board/guard.py check-manifest .local/build/LABEL/spike-wake.irisfw
python3 tools/board/guard.py iris-update --bundle .local/build/LABEL/spike-wake.irisfw
```

(`make_system_image.py` finds the esp-sr 2.6.1 component in the newest build under `.local/build` by itself; `--esp-sr DIR` names it.)

The bundle has three components: the partition table (byte-identical to the board's, the vendor skips that
write), `main_app` at 0x210000 and `system` at 0xd00000. `ui_apps` is not in it. Run 1 was label `wake-c` (loose files); run 2 is label `wake-d` (one packed `/srmodels.bin` made by esp-sr's `pack_model.py`, loaded by `srmodel_host_init` into PSRAM): spike tree + both leaves 65,536 bytes (16 blocks) free, bundle 2,268,234 bytes, `check-manifest` accepts it. Run 1 bundle: 2,268,641 bytes, `guard.py check-manifest` says `bundle manifest accepted`.

## Run 2 and run 3

Run 2 (wake-d, `srmodel_host_init` on the packed `/system/srmodels.bin`, both models): `MODEL_LOADER: Successfully load srmodels`,
`init_ok models=2` in 292 ms, `wake.models` int_free 376,455. The AFE then logged `Set WakeNet Model: wn10_hiesp` and
`Set Second WakeNet Model: wn10_mosaico`, and nothing more for about 65 s (the log ring dropped 13,823 bytes). The next boot was
Vibe Mode with crash_count 0, so a hang (maybe a watchdog reset), not a counted panic. No `WAKE` line, no CPU figure.

Run 3 (user decision 2026-11-26: try one model) is label `wake-e`: `-DWAKE_VARIANT=hiesp` (wn10_hiesp only,
`wakenet_model_name_2` NULL) and `make_system_image.py --models wn10_hiesp` (packed file with that one model; spike tree 213 blocks free).
To locate a hang: `WAKE_STAGE <stage> up_ms=` lines before and after `esp_afe_handle_from_config` and `create_from_config`,
and a `WAKE_HB up_ms= stage=` line every 2 s for the first 90 s from a priority-1 task. Task watchdog: it was on (5 s, idle tasks of both
cores, no panic); now `CONFIG_ESP_TASK_WDT_PANIC=y`, 10 s, and the main task subscribes itself during startup (a blocked main task
does not starve the idle tasks, so only its own subscription catches it). Bundle 1,465,185 bytes, `check-manifest` accepts it.

```
python3 tools/board/guard.py iris-update --bundle .local/build/wake-e/spike-wake.irisfw
```

## Restore the product

The full product bundle of the memory-probe build (main_app, ui_apps, system; release 0.8.1; accepted by
`check-manifest`) is the restore:

```
python3 tools/board/guard.py iris-update --bundle .local/build/baseline-probe-a/src/build-ci/Mosaico-Claw-system-update.irisfw
python3 tools/board/guard.py iris-status      # expect Mosaico-Claw 0.8.1, firmware_mode normal, crash_count 0
```

If the spike does not come up: `guard.py enter-vibe` (or AI button plus Reset, hardware), then the restore command
above (the System Update runs from Vibe Mode).

## Board results (2026-11-26, build wake-c, one boot, fixtures in `fixtures/`)

| Question | Answer, from `fixtures/wake-load.log` |
| --- | --- |
| `esp_srmodel_init("/system/srmodel")` returns models by path? | **Yes**: `init_ok models=2 init_ms=27`; `wn10_hiesp` (`wn10_data` 523,104 bytes) and `wn10_mosaico` (803,280 bytes) with their `_MODEL_INFO_` strings read from the LittleFS |
| System image on the board | mounted total=3,072,000 used=3,031,040 free=40,960 (matches the host fit) |
| Both models in one AFE | AFE object created (`create_ms=41`, chunk 512 samples = 32 ms, 1 channel) **but WakeNet10 data creation failed for both models**: `E WAKENET10: can not find model wn10_mosaico in sr_models`, `E AFE: Failed to create WakeNet model data`; pipeline printed as `[input] -> VAD(WebRTC) -> [output]` |
| Microphone | real: `WAKE_LOAD source=mic rate=16000 gain_db=42` (no synthetic fallback) |
| `WAKE t_ms=` lines | **none**. The user said "Hi ESP" and "Mosaico" once each at about 1 m, but WakeNet was not in the pipeline; the early log lines were also overwritten in the 3000-row ring |
| CPU (VAD only, quiet) | 35 windows of 10 s, `detect_us_avg` 145.5 to 146.6 us = 0.455 to 0.458 % of one core of the 32 ms frame; `vTaskGetRunTimeStats` over 300 s: wake_fetch 0.474 %, wake_feed 0.193 % (`fixtures/wake-cpu-dual-vad-only.txt`). **This is not the WakeNet cost.** |
| Memory (MAMEM, `fixtures/wake-mamem.log`) | boot int_free 385,095; after models 370,191 (largest 294,912, dma largest 294,912); after AFE 350,591 (largest 278,528, dma largest 278,528), psram_free 32,306,976. The `wake.t60` mark was not captured (ring) |

Cause, not yet established: `esp_srmodel_init` on a directory returns the list (esp-sr's SD-card style loader,
`srmodel_sdcard_init`, which keeps it in a static), and `esp_srmodel_filter` finds both names, yet the WakeNet10 library
reports the names missing from `sr_models`. The next step in the plan's own words is exactly one documented alternative
(for instance `srmodel_host_init` on a packed `srmodels.bin`, which keeps the file in RAM), which needs a rebuild and a
flash write. Not measured here: single-model variants and steady-audio windows (a flash write is blocked for agents,
and no speaker run was made).

## Run 3 result and conclusion (2026-11-26)

Fixtures (scrubbed with `scrub.py --mode serial`, only `WAKE*`, `AFE_CONFIG`, `MODEL_LOADER` and `wake.*` MAMEM lines, read in full):
`fixtures/wake-run2-packed-two-models.log` (two boots), `fixtures/wake-run3-packed-one-model.log` (three boots).

| | Run 2 (wake-d, two models, packed 1,326,709 bytes) | Run 3 (wake-e, `wn10_hiesp` only, packed 523,266 bytes) |
| --- | --- | --- |
| SYSTEM image free on the board | 65,536 | 872,448 |
| `srmodel_host_init` | ok, 292 to 294 ms | ok, 134 ms |
| `wake.models` int_free / largest | 370,191 to 376,455 / 303,104 | 366,999 to 373,263 / 294,912 to 303,104 |
| Last line before silence | `AFE_CONFIG: Set Second WakeNet Model: wn10_mosaico` | `WAKE_STAGE afe_create_from_config.before up_ms=2813..2855` |
| What follows | nothing for about 65 s, then Vibe Mode on the next boot (crash_count 0) | nothing; the 2 s heartbeat task stops too, so the whole chip resets; no panic text reaches the Iris log (the USB console dies with the chip); after repeated resets the board went to Vibe Mode (recovery, crash_count 0, reset_reason 3) |

In run 3 the task watchdog was set to panic after 10 s with the main task subscribed, and the heartbeat task (priority 1) stopped as
well: this is a chip reset inside `esp_afe_*_create_from_config`, not a blocked task. The three boots in the fixture show the same last line.

Conclusion: no route started WakeNet on this board with this layout. Run 1 (path loader) fills only names, never model data (reading
of esp-sr 2.6.1 `model_path.c`); runs 2 and 3 (RAM-resident packed file from the filesystem) load the file and then the chip resets in the AFE.
Hypothesis, **untested**: WakeNet needs model data with the alignment a flash-mmapped `model` partition gives; Espressif's own board
example uses such a partition, which the fixed retained layout cannot have. Separately, the product SYSTEM image has 86,016 bytes free, and
either model alone does not fit without cutting the 1.18 MB font. User decision 2026-11-26 (verbatim "push-to-talk"): wake word NO-GO
for v1, push-to-talk on the AI button behind the same wake-source interface (D-03); the plan 01-16 human bench was not run. No detection
number exists for either model.
