---
spike: 06-wakeword
requirement: FND-04
status: NO-GO
decided: 2026-11-26
reason: three load routes on the board (path, packed with two models, packed with one) and none starts WakeNet under the fixed layout, so v1 uses push-to-talk
fallback: push-to-talk on the AI button behind the wake-source interface (D-03)
blocking: none
affects_phases: [2]
versions: {idf: 2b10d12, esp-sr: 2.6.1, fw: a6bfd73}
numbers:
  path_load_models_count: 2
  path_load_ms: 27
  packed_load_two_models_ms: 292
  packed_load_one_model_ms: 134
  wn10_hiesp_data_bytes: 523104
  wn10_mosaico_data_bytes: 803280
  packed_two_models_file_bytes: 1326709
  packed_one_model_file_bytes: 523266
  product_system_image_free_bytes: 86016
  product_plus_wn10_hiesp_short_bytes: 454656
  product_plus_wn10_mosaico_short_bytes: 737280
  product_plus_both_short_bytes: 1269760
  ui_font_bytes: 1182444
  vad_only_cpu_pct: 0.456
  wake_models_int_free_bytes: 370191
  wake_afe_int_free_bytes: 350591
  wake_afe_dma_largest_bytes: 278528
  wake_afe_psram_free_bytes: 32306976
  wake_models_one_model_int_largest_bytes: 294912
  afe_create_hang_boots_count: 3
  wake_events_count: 0
reference_only: {}
evidence:
  - spikes/06-wakeword/fixtures/wake-load.log
  - spikes/06-wakeword/fixtures/wake-cpu-dual-vad-only.txt
  - spikes/06-wakeword/fixtures/wake-mamem.log
  - spikes/06-wakeword/fixtures/system-image-report.json
  - spikes/06-wakeword/fixtures/wake-run2-packed-two-models.log
  - spikes/06-wakeword/fixtures/wake-run3-packed-one-model.log
  - spikes/06-wakeword/README.md
what_would_change_this: a model partition (needs Vibe Mode or layout cooperation from Espressif and Mosaico), or an Espressif answer that WakeNet10 can be loaded from a path or from RAM on the ESP32-S31; the flash-mmap alignment hypothesis is untested
---

## What was measured

FND-04, wake-word item: whether esp-sr 2.6.1 WakeNet10 (`wn10_hiesp`, `wn10_mosaico`) can run on the Mosaico without a `model`
partition, loading the models from the SYSTEM LittleFS image. The bench app is `spikes/06-wakeword/app`, one AFE on the real
microphone path (16 kHz mono, VAD on). Three builds ran on the board.

## How

Run 1 (wake-c): loose files, `esp_srmodel_init("/system/srmodel")`. Run 2 (wake-d): one packed `srmodels.bin` with both models,
`srmodel_host_init`. Run 3 (wake-e): packed, `wn10_hiesp` only, with stage logging, a 2 s heartbeat task and a panicking task watchdog.
Logs were read with the vendor `iris logs`; the user installed and restored the bundles. The human bench (plan 01-16) was not run.

## Result

| route | model load | what happened next |
| --- | --- | --- |
| path (wake-c) | 2 models listed in 27 ms | `E WAKENET10: can not find model ... in sr_models` for both; AFE runs VAD only, 0.456 % of one core, no `WAKE` line |
| packed, two models (wake-d) | `init_ok models=2` in 292 ms | silence after `AFE_CONFIG` for about 65 s, next boot Vibe Mode, crash_count 0 |
| packed, one model (wake-e) | `init_ok models=1` in 134 ms | every boot (3 in the fixture) ends at `WAKE_STAGE afe_create_from_config.before`; the heartbeat task stops too, so the chip resets; no panic text reaches the log; repeated resets end in Vibe Mode (crash_count 0, reset_reason 3) |

The path loader fills names only, never model data (reading of esp-sr 2.6.1 `model_path.c`). SYSTEM image: the product tree leaves
86,016 bytes free; `wn10_hiesp` alone is short by 454,656, `wn10_mosaico` alone by 737,280, both by 1,269,760; the 1.18 MB font alone
does not free enough for both. No detection number exists (no `WAKE` line in any run), so none is claimed. Resolver result for
esp-sr 2.6.1: see decision 01.

## Decision

NO-GO for wake word in v1 under the fixed retained layout. Fallback (D-03, user decision 2026-11-26, "push-to-talk"): push-to-talk
on the AI button, behind the same wake-source interface, so a wake engine can be added later without changing the voice path. Not a
boot failure or a lost Vibe Mode of the product, so `blocking` is none and the phase continues. Phase 2 designs the wake-source
interface with push-to-talk as its first implementation.

Cause not established. Hypothesis, untested: WakeNet needs model data with the alignment a flash-mmapped `model` partition gives;
Espressif's own board example uses one, and the retained layout cannot have it. Re-open only through the "what would change this" line.
