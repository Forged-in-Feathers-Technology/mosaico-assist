---
spike: 02-ui-stack
requirement: FND-04
status: GO-WITH-FALLBACK
decided: 2026-11-25
reason: neither GSP-off variant compiles from the pinned tree; keep GSP on and draw our own LVGL screens through the existing presenter (the fallback is not built yet)
fallback: native ma_* LVGL screens through the existing presenter with GSP enabled
blocking: none
affects_phases: [2]
versions: {idf: 2b10d12, product: 86e395a, fw: 40b9236, esp-claw: 5007277, app: 0.8.1}
numbers:
  variants_tried_count: 2
  variants_compiled_count: 0
  variants_booted_count: 0
  board_writes_count: 0
  build_attempts_count: 4
  variant1_failed_targets_count: 2
  variant1_compile_errors_count: 7
  variant2_failed_targets_count: 5
  variant2_missing_headers_count: 4
  variant1_lock_components_added_count: 1
  variant1_lock_components_removed_count: 3
  variant2_lock_components_removed_count: 3
  product_app_size_bytes: 6913472
  ui_apps_image_size_bytes: 3272464
  ui_apps_image_delta_bytes: 0
  system_image_size_bytes: 3072000
  system_image_delta_bytes: 0
  libmosaic_ui_delta_bytes: 230020
  product_healthy_int_free_bytes: 92207
  product_healthy_int_largest_bytes: 31744
  product_ui_step_int_free_cost_bytes: 35844
  product_ui_step_int_largest_cost_bytes: 32768
  product_ui_step_psram_cost_bytes: 4207632
reference_only: {}
evidence:
  - spikes/02-ui-stack/README.md
  - spikes/02-ui-stack/fixtures/attempt3-compile.log
  - spikes/02-ui-stack/fixtures/ninja-k0.log
  - spikes/02-ui-stack/fixtures/sdkconfig.diff.log
  - spikes/02-ui-stack/fixtures/images.log
  - spikes/02-ui-stack/fixtures/lock.log
  - spikes/02-ui-stack/fixtures/native-compile.log
  - spikes/02-ui-stack/fixtures/native-sdkconfig.diff.log
  - spikes/02-ui-stack/fixtures/native-images.log
  - spikes/02-ui-stack/fixtures/native-lock.log
  - spikes/02-ui-stack/fixtures/packaging.log
  - docs/evidence/baseline/README.md
what_would_change_this: a GSP-off variant that links and boots (product edits so main builds without the GSP components) and a measured internal RAM saving, or a Phase 2 finding that the Mosaic UI start cannot be skipped with GSP compiled in
---

## What was measured

Whether the product tree builds, packages and boots with the esp-gsp Mosaic UI off (FND-04, LVGL
versus GSP). Two variants, both through a build profile outside the product tree
(`spikes/02-ui-stack/profile*.cmake`, no upstream file edited, product defaults unchanged):
variant 1 is GSP off with the vendor system UI on (the plan's literal list); variant 2 is GSP off
with the vendor system UI off (the planned stack, added on the coordinator's order).

## Result

- **Neither variant compiles.** Variant 1: 2 targets, 7 errors. `components/app_claw/app_claw.c` uses a
  callback (`on_app_exit_swipe`) the pinned esp-claw `system_ui` lacks, and `system_ui.c` needs the
  add/remove touch-observer API that the product's own `display_service` does not have.
  Variant 2: 5 targets, all in `main`, 4 missing headers: `main/CMakeLists.txt` compiles every file
  under `main/platform`, and `main.c` includes `mosaic_settings_platform.h` unguarded, but their
  headers come from components that exist only when GSP is on. All other components build in
  variant 2, LVGL, `display_service` and `esp_lvgl_present` among them.
- **Both are closed routes** for a build-profile-only approach. Variant 1 is closed for the vendor
  system UI; variant 2 is closed until `main` is edited. Whether `main` also fails in variant 1 was
  **not measured** (it was never reached); the same four headers are expected.
- The configuration really was GSP off: against the product build of the same sources only the
  GSP symbols (and the Bluetooth-audio option that depends on GSP) differ, target esp32s31.
- A `ui_apps` image is still produced with GSP off, byte-identical to the product's, so packaging
  would not have needed an empty `ui_apps` image. `package_irisfw.py` without the entry stops with a
  KeyError; the vendor stage refuses a 0-byte image and accepts 4,096 bytes (host only, no bundle
  built, the board's acceptance is untested).
- **Numbers that do not exist, and why:** the variant app image size and its delta, boot time,
  RAM at `healthy`, the static internal RAM from a link map and the `.irisfw` size. No variant
  links, so there is no image, no map and nothing to install. The numbers above are the product's
  own (plan 01-09) and the image comparisons that were possible. Nothing is estimated.

## What this does not decide, and what Phase 2 inherits

- **The fallback has not been built or booted.** "Native `ma_*` LVGL screens through the existing
  presenter with GSP enabled" is a choice made because the other routes are closed, not a tested
  design.
- **The roadmap and STACK.md assumed GSP off** (`CONFIG_APP_CLAW_MOSAIC_GSP_ENABLE=n`, LVGL through
  `display_service`). That assumption is wrong for this tree and must be corrected in Phase 2
  planning.
- **Internal RAM is tight.** At `healthy` the product leaves 92,207 bytes of internal heap with a
  largest block of 31,744 bytes (probe build); the UI start alone takes 35,844 bytes of internal
  heap and 32,768 bytes of the largest block, plus about 4.2 MB of PSRAM.
- **Phase 2 must resolve whether the Mosaic UI start can be skipped with GSP compiled in**
  (`mosaic_ui_start()` in `main.c`), which is the only way to get the RAM back without editing `main`
  to build with GSP off, and what the panel shows then. Not tried here.
- Vibe Mode after a restore: not applicable and not run. No variant was installed, so nothing was
  restored. The last Vibe Mode evidence is plan 01-09 (`docs/evidence/baseline/README.md`).
  A read-only `identify` and `iris-status` on 2026-11-25 showed application mode, `Mosaico-Claw`
  0.8.1, `normal`, crash count 0, with free internal heap 92,867 bytes (the second probe-build capture in 01-09 read 92,867).
