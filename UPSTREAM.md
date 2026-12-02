# UPSTREAM.md

This repository is a fork of `esp-mosaico/esp-mosaico-claw`, kept as a real git merge
history (decision D-09), not a snapshot. This file is the single record of what is
pinned, what must not be bumped, and which files owned by upstream carry a local edit.

`python3 tools/ci/check_fork.py` reads this file and fails on drift. Do not reformat the
two tables below: the check parses them by their header rows.

## Pins

Every row needs all three cells filled. Row order does not matter. A component may appear
once.

| component | pin | where enforced |
| --- | --- | --- |
| esp-mosaico-claw | 1074bac0b11b23c27d2b9953c7205b57122d62be | check_fork.py: base of `git diff --name-only PIN..HEAD`; project version 0.8.1 (`CMakeLists.txt`) |
| esp-claw | 50072775cfa20d7ce25a9b27591d9d7c8b9dbab5 | check_fork.py: gitlink `third-party/esp-claw` in HEAD |
| esp-mosaico-utils | be151ae047014e79a9c7ae0092dd203844499003 | check_fork.py: gitlink `third-party/esp-mosaico-utils` in HEAD |
| esp-mosaico-bsp (modules) | bf64ec0f2ca22acb5aaebe063ec4468565b6fe0a | check_fork.py: `version:` prefix in `components/mosaico_camera_service/idf_component.yml` and `components/mosaic_ui/idf_component.yml` |
| esp-mosaico-bsp (spi_nand_flash) | 841f6245850e84ec210ec1818db148e9c3172e4e | check_fork.py: `version:` prefix in `boards/esp_mosaico/board_devices.yaml` |
| esp-idf | 2b10d1278a547f5dc92efbe516144b4ae85f80cb | check_fork.py: Base-commit header of `tools/esp-idf-release-v6.2-spi2-sct-fix.patch`; build container and patch-applied assertion in 01-19 |
| container | sha256:0e714292d8b4e6e75cb42e25461716221448858e125d96dbfea09732964c412d | `tools/host/docker_build.sh` runs the image `espressif/idf` by this digest (text checked in `tools/ci/test_build_checks.py`); `tools/ci/build_inside.sh` exits 20 when the IDF commit inside is not the esp-idf row. The CI job `build` in `.github/workflows/ci.yml` uses the same digest (text checked in `tools/ci/test_ci_workflow.py`); the local container proved the IDF commit in 01-04, and CI proved the same IDF commit on GitHub (run 45662448886, 01-07) |
| spi2-sct-fix patch base | 2b10d1278a547f5dc92efbe516144b4ae85f80cb | check_fork.py: must equal the esp-idf row and the patch header |
| esp_board_manager | ~0.6.2 | not yet enforced: upstream manifest says `^0.6` (`main/idf_component.yml`). What holds the resolved version is the committed `dependencies.lock` (first written by 01-04), which `tools/ci/check_lock_unchanged.sh` guards; the `~0.6.2` tightening of the manifest itself is not made yet |
| esp-sr | 2.6.1 | not yet enforced: not in the product tree before Phase 2. Spike 01-12 resolved esp-sr 2.6.1 with human_face_detect 0.5.2 (esp-dl 3.3.15) on this IDF for esp32s31, and the product lock gained four entries with none changed (`spikes/01-resolver/DECISION.md`). Spike 01-15 found that WakeNet does not start under the fixed layout, so Phase 2 does not need esp-sr for a wake word in v1 (decision 06); keep 2.6.1 if it is added for another reason |
| esp_display_present | 1.2.2 | the exact pin `=1.2.2` in `main/idf_component.yml` (plan 04-19), held by the committed `dependencies.lock` (`check_lock_honoured.sh`, `check_lock_unchanged.sh`). Why: adding human_face_detect made the solver float it to 1.2.3. The display stack must stay what already runs on the board, and the same float was seen in Phase 3, so the lock entry stays byte-identical. Lift the pin only with a display re-test on the board. |
| human_face_detect | 0.5.2 | the committed `dependencies.lock`, guarded by `check_lock_honoured.sh` and `check_lock_unchanged.sh` (manifest entry in `main/idf_component.yml`, plan 04-19). Why: the presence detector approved in plan 04-01 (RESEARCH standard stack, spike 01-12); it resolves with esp-dl 3.3.15 and dl_fft 0.8.0 next to esp-sr 2.6.1, and the lock gained exactly those three entries. |

How the pins were checked on 2026-11-24: the esp-idf SHA is the tip of `release/v6.2` at
that date (no `v6.2` tag exists); both esp-mosaico-bsp SHAs were fetched by full SHA from
`github.com/esp-mosaico/esp-mosaico-bsp` and resolve to commits (the tree names them with
7-character prefixes `bf64ec0` and `841f624`); the esp-claw and utils SHAs are the gitlinks
of the pinned upstream commit.

### Build path: /work

The pinned build must run at `/work`. The component manager writes the absolute path of the
tree into `dependencies.lock` (`manifest_hash`), because the generated
`components/gen_bmgr_codes/idf_component.yml` holds absolute `path:` entries. The same
commit 3882ce2 gave `manifest_hash` 3c94cfe6... at `/work` (every local build, and the
committed lock) and 4d6a1348... at `/__w/mosaico-assist/mosaico-assist`, the path of the
GitHub runner checkout; the lock check failed CI run 45657492298 on exactly that line. So
`tools/ci/build_inside.sh` exits 25 when the tree is not at `/work`, `tools/host/docker_build.sh`
mounts its clone at `/work`, and the CI `build` job copies its checkout (with `.git` and the
submodules) to `/work` before running the script. Nothing was re-locked, and the lock check
and every other gate are unchanged. `MA_BUILD_ROOT_FOR_TESTS` exists only for the unit tests
of the script; `tools/ci/test_build_checks.py` and `tools/ci/test_ci_workflow.py` check that
the workflow and `docker_build.sh` never set it.

## Do not bump

| component | stays at | reason |
| --- | --- | --- |
| esp-mosaico-utils | be151ae | C3: upstream HEAD `f58f4f9` moved `esp_mosaico_app_recovery` and `esp_mosaico_boot` from `esp-mosaico-vibe-mode/components/` to `mosaico-tools/components/` and added `firmware/recovery/`. `main/idf_component.yml` points at the old paths, so a bump breaks the build. |
| esp-mosaico-bsp | bf64ec0 and 841f624, not `d1eef04` | C2: the `d1eef04` display fix lives in `components/esp-mosaico-bsp/onboard/display.c`, which this tree does not use (`CONFIG_BSP_DISPLAY_ENABLE=n` in `boards/esp_mosaico/sdkconfig.defaults.board`). The panel is configured in `boards/esp_mosaico/board_devices.yaml` with `psram_dma_direct: true`. |
| esp-sr | 2.6.1, not 2.6.2 | 2.6.2 pins `esp-dl ==3.3.13` exactly, which clashes with the `~3.3.14` model packages. Unverified until `idf.py reconfigure` runs with both. |
| esp_board_manager | ~0.6.2, not 0.7.x | 0.7.x requires `esp_codec_dev ^2.0.0-beta*`, which conflicts with the BSP and esp-claw (`~1.6`). |

## Local edits to upstream-owned files

An "upstream-owned" file is one that exists at the esp-mosaico-claw pin. Any such file that
differs from the pin, or is deleted, must be listed here with a reason and the plan that
did it. New files in our own paths (see `tools/ci/fork_allowlist.txt`) do not belong here.

| path | reason | plan |
| --- | --- | --- |
| .gitignore | C6: removed the `dependencies.lock` line so the lock can be committed; added `/.local/` and `components/gen_bmgr_codes/`; un-ignored `tools/ci/build_inside.sh` and `tools/ci/build_manifest.py`, which the upstream `build_*` rule would hide, and `docs/evidence/build/`, which the upstream `build` rule would hide | 01-02, 01-19, 01-04 |
| .github/workflows/build.yml | deleted: upstream job `Upload firmware` posts build output to a vendor firmware API with `FIRMWARE_API_URL` and `FIRMWARE_API_KEY` (Pitfall 9, T-01-07). Our own CI is `.github/workflows/ci.yml` | 01-02 |
| tools/upload_firmware.py | deleted: the script that job ran | 01-02 |
| main/main.c | FND-05 memory probe, single inserted lines only (nothing upstream is changed or removed): `#include "ma_memprobe.h"`; `ma_mem_mark("boot")` first in `app_main`; `.pre`/`.post` marks around `esp_board_manager_init` (board), `app_fs_init` (fs), the UI start `#if` block (ui), `wifi_manager_init` (wifi.pre, wifi.init.post), `wifi_manager_start` (wifi.start.pre, wifi.post), the two audio device inits (audio), `app_claw_start` (claw); `ma_mem_mark("healthy")` after each of the two `app_recovery_mark_healthy` calls; `ma_mem_replay()` once on each of the two paths that reach the end of the healthy check. Plan 02-04, single inserted lines: `#include "ma_face.h"`; `#if !CONFIG_MA_FACE_SKIP_VENDOR_UI` / `#endif` around the unchanged `ESP_ERROR_CHECK(mosaic_ui_start());` (D-07, D-08 is the Kconfig flip) followed by `ESP_ERROR_CHECK_WITHOUT_ABORT(ma_face_start());` inside the GSP branch, before the `ui.post` mark; `#if !CONFIG_MA_FACE_OWN_AI_BUTTON` / `#endif` around each of the two `mosaic_button_platform_init` blocks (D-05) Plan 02-10, single inserted lines: `#include "ma_voice.h"`; `ESP_ERROR_CHECK_WITHOUT_ABORT(ma_voice_service_start(s_app_settings));` right after the `app_settings_service_restore_audio` block (after `wifi_manager_init` and `ma_face_start`) Plan 03-10 (SAFE-01, D-17): the `.persist = main_wechat_binding_persist,` initializer line wrapped in `#if CONFIG_APP_CLAW_CAP_IM_WECHAT` / `#endif`, because that function only exists with WeChat on and the service is now created against the stub otherwise Plan 03-06 (RTR-05), single inserted lines: `#include "ma_ha_tools.h"`; one `ESP_ERROR_CHECK(app_capabilities_register_external_group(...))` block with `.group_id = MA_HA_TOOLS_GROUP_ID` directly before the `ma_mem_mark("claw.pre")` line, outside every `#if`. Review WR-02 (03-review): one inserted line `#include "ma_agent.h"`, and the `.reg` line of that 03-06 block names `ma_agent_register_ha_tools` instead of `ma_ha_tools_app_register` (it installs the per-channel LLM authorizer, then registers the group, inside `app_claw_start`, so the policy no longer depends on `ma_voice_service_start` succeeding) Plan 04-13 (HA-03), single inserted lines: `#include "ma_wyoming.h"`; `#if CONFIG_MA_WYOMING_ENABLE` / `ma_mem_mark("wyo.pre")` / `ESP_ERROR_CHECK_WITHOUT_ABORT(ma_wyoming_start(NULL));` / `ma_mem_mark("wyo.post")` / `#endif` directly after the `ma_voice_service_start` line Plan 04-13 (HA-03, HA-04 status), one added static function `main_ha_status` (GET /api/ha status: `satellite_state` from `ma_wyoming_state`, presence off) before `app_main`, with `#include "ma_ha_web.h"`, `ma_ha_web_set_status_provider(main_ha_status, NULL);` right after the wyoming block, and `ma_mem_soak_start();` after the last `ma_mem_replay();` of the normal path Plan 04-14 (HA-04, HA-05): inside the existing `#if CONFIG_MA_WYOMING_ENABLE` block of 04-13, the `ma_wyoming_start(NULL)` line becomes `ma_wyoming_start(&wyo_cbs)` and is preceded by two static const initialisers (`wyo_src`, `wyo_cbs`) and `ma_voice_set_announce_source(&wyo_src);`; one added `#if CONFIG_MA_WYOMING_ENABLE` block of three static callbacks (`main_wyo_on_timer`, `main_wyo_on_announce_ready`, `main_wyo_on_announce_cancel`) before `app_main` Plan 04-15 (HA-04, D-22): inserted `#include "ma_ha_link_sat.h"`; `ma_ha_link_set_satellite_name(ma_wyoming_device_name());` right after the `ma_wyoming_start(&wyo_cbs)` line; `main_ha_status` fills `satellite_discovered` through `ma_ha_link_satellite_discovered` (an `if` replaces the one assignment line) Plan 04-17 (UI-04), inserted only: three static callbacks (`main_screen_show`, `main_screen_hide`, `main_screen_box_start`) before `app_main`; one `app_capabilities_register_external_group(...)` block with `.group_id = MA_SCREEN_GROUP_ID` and `.reg = ma_agent_register_screen` right after the cap_ha_tools block; a `static const ma_voice_screen_sink_t screen_sink`, `ma_voice_set_screen_sink(&screen_sink);` and `ma_agent_set_screen_handler(ma_voice_screen_request);` right after the `ma_voice_service_start` line Plan 04-19 (PRES-01 to PRES-04), inserted only: `#include "ma_ha_cfg.h"` and `#include "ma_presence.h"`; an `#if CONFIG_MA_PRESENCE_ENABLE` branch in `main_ha_status` that fills `presence_state` from `ma_presence_state_name`; a block of presence glue before the Wyoming callbacks (`main_pres_on_stream`, `_on_publish`, `_on_wake`, `_on_clear`, `_control`, `_turn`, `_settings`, `_cfg_changed`); `ma_ha_link_set_control_hook(main_pres_control, NULL)` before `ma_voice_service_start`; and, after the status provider, `ma_presence_start`, `ma_ha_cfg_add_change_cb(main_pres_cfg_changed, NULL)` and `ma_voice_set_turn_hook(main_pres_turn, NULL)` with `pres.start.pre/post` memory marks Plan 05-09 (D-13, D-14), inserted only, inside the `#if CONFIG_MA_PRESENCE_ENABLE` blocks of 04-19: one static callback `main_pres_on_consent` (posts `ma_voice_post_consent_ask`) before `main_pres_control`; in the `pres_cbs` initialiser one `.on_consent = main_pres_on_consent,` line, then a `static const ma_voice_consent_hook_t consent_hook` initialiser and `ma_voice_set_consent_hook(&consent_hook);` before `ma_presence_start` | 01-21, 02-04, 02-10, 03-06, 03-10, 03-review, 04-13, 04-14, 04-15, 04-17, 04-19, 05-09 |
| main/CMakeLists.txt | `ma_memprobe` added to PRIV_REQUIRES of `main`; `ma_face` added to PRIV_REQUIRES of `main`; `ma_voice` added to PRIV_REQUIRES of `main` (plan 02-10); `ma_ha_tools` added to PRIV_REQUIRES of `main` (plan 03-06); `ma_agent` added to PRIV_REQUIRES of `main` (review WR-02); `ma_wyoming` and `ma_ha_web` added to PRIV_REQUIRES of `main` (plan 04-13); `ma_ha_link` added to PRIV_REQUIRES of `main` (plan 04-15) ; `ma_ha_cfg` and `ma_presence` added to PRIV_REQUIRES of `main` (plan 04-19) | 01-21, 02-04, 02-10, 03-06, 03-review, 04-13, 04-15, 04-19 |
| main/idf_component.yml | plan 04-19 (PRES-01): dependency `espressif/human_face_detect` 0.5.2 added (the approved presence detector; esp-dl 3.3.15 and dl_fft 0.8.0 come with it), and `espressif/esp_display_present` pinned to `=1.2.2` so the new solve cannot float it; inserted lines only | 04-19 |
| sdkconfig.defaults | `CONFIG_LV_FONT_MONTSERRAT_20`, `_24` and `_32` set to y (face captions and error lines, UI-SPEC type scale), appended at the end; `CONFIG_AUDIO_DECODER_PCM_SUPPORT` changed from n to y so WAV from Piper decodes (plan 02-10, Research Pitfall 2), with one comment line above it; `CONFIG_ESP_WS_CLIENT_REDIRECT_SAME_HOST_ONLY` changed from n to y with a three-line comment above it (review WR-02; the symbol does not exist in the pinned esp_websocket_client 1.8.0, so the line is a no-op today and the redirect guard in `ma_ha_link.c` and `ma_ha_link_test.c` is the real protection); plan 03-10: nine `=n` lines appended at the end under one comment block (SAFE-01, SAFE-04, D-14, D-17): `CONFIG_APP_CLAW_CAP_IM_QQ`, `_IM_FEISHU`, `_IM_TG`, `_IM_WECHAT`, `_CAP_LLM_INSPECT`, `_CAP_HTTP_REQUEST`, `CONFIG_APP_CLAW_LUA_MODULE_CAMERA`, `_VISION` and `_IMAGE`, checked on the resolved sdkconfig by `tools/ci/check_sdkconfig_safe.py`; plan 04-19: `CONFIG_COMPILER_OPTIMIZATION_SIZE=y` appended at the end under a comment (the whole firmware moves from -Og to -Os so the image fits main_app with the presence packages; the partition layout is fixed); plan 05-04 (D-03): `# CONFIG_ESP_PLAYER_ENABLE_HLS_IO is not set` and `# CONFIG_ESP_PLAYER_ENABLE_VIDEO is not set` appended under a comment (the player is audio-only here; esp_hls_stream has proprietary source headers), so `dependencies.lock` drops esp_hls_stream, esp_video_codec, esp_video_render and gmf_video | 02-04, 02-10, 02-review, 03-10, 04-19, 05-04 |
| CMakeLists.txt | plan 04-19: `idf_build_set_property(COMPILE_OPTIONS "-Wno-error=format-truncation" APPEND)` after the `project.cmake` include, with a comment; the -Os build (sdkconfig.defaults, same plan) makes GCC flag the bounded `snprintf("%s")` copies in `components/mosaic_ui/apps/music/music_controller.c` as errors under the IDF `-Werror=all` default, and the truncation is the intended behaviour there | 04-19 |
| components/app_claw/app_claw.c | plan 03-10 (SAFE-04): `supports_vision` is the constant `false` at both places where the LLM config is filled (the `claw_memory` LLM block in `init_memory` and `app_claw_fill_core_config`), each with a one-line comment; it replaces `app_claw_bool_is_true(config->llm_supports_vision)`, so neither NVS nor the LLM page can turn vision on. plan 03-07 (RTR-03, D-06): a voice context hook, additive only: one `#if CONFIG_APP_CLAW_CAP_CORE` block before the Lua UI block (a hook pointer, `app_claw_set_voice_context_hook`, a collect function that returns `ESP_ERR_NOT_FOUND` when no hook is installed or the hook has nothing, and the const provider `MA Voice` with the request-start-only flag) and one added line `s_app_claw_ma_voice_provider,` at the end of `base_providers` (needed because the root core is created full and started inside `app_claw_start`, so `claw_core_add_context_provider` cannot be used afterwards). Nothing else in the file changes | 03-07, 03-10 |
| boards/esp_mosaico/sdkconfig.defaults.board | plan 03-10 (SAFE-04): `CONFIG_APP_CLAW_LUA_MODULE_CAMERA` changed from y to n with a two-line comment above it; board_manager.defaults takes precedence over the root `sdkconfig.defaults`, so the root lock-in line alone left the camera Lua module on in the resolved sdkconfig (found by `tools/ci/check_sdkconfig_safe.py`) Plan 04-19 (image size, user decision 2026-11-30): the Bluetooth block (Bluedroid, BR/EDR-only controller, classic, A2DP, AVRCP, `CONFIG_AUDIO_DECODER_SBC_SUPPORT`, `CONFIG_MOSAIC_UI_BLUETOOTH_AUDIO`) replaced by `# CONFIG_BT_ENABLED is not set` and `# CONFIG_MOSAIC_UI_BLUETOOTH_AUDIO is not set`; the AAC and MP3 decoder lines are kept. The Bluetooth speaker App is unreachable under D-07 (no vendor launcher) and nothing else in the tree uses Bluetooth | 03-10, 04-19 |
| main/Kconfig.projbuild | plan 03-10 (SAFE-01, D-17): one line removed, `depends on APP_CLAW_CAP_IM_WECHAT` of `APP_CLAW_MOSAIC_GSP_ENABLE`, so the Mosaic UI (and Phase 2's face started in its branch of `main.c`) stays on with WeChat compiled out | 03-10 |
| components/wechat_binding_service/CMakeLists.txt | plan 03-10: when `CONFIG_APP_CLAW_CAP_IM_WECHAT` is off, register `wechat_binding_service_stub.c` instead of the real service (no `cap_im_wechat`, no `claw_core`) | 03-10 |
| components/wechat_binding_service/wechat_binding_service_stub.c | plan 03-10: new file, a no-op `wechat_binding_service` (create returns a static handle, start returns `ESP_ERR_NOT_SUPPORTED`, status idle and unconfigured) built only when WeChat is compiled out | 03-10 |
| components/mosaic_ui/apps/camera/camera_vision.c | plan 03-10 (SAFE-04, D-17): the whole recognition implementation wrapped in `#if CONFIG_APP_CLAW_LUA_MODULE_VISION` (plus `#include "sdkconfig.h"` and a comment); the `#else` branch holds stubs (`camera_vision_init` returns `ESP_ERR_NOT_SUPPORTED`, so `mosaic_camera_set_recognition_mode` fails and the Camera app keeps recognition OFF; the other three are no-ops). The file links against the Lua vision module (`motion_detect_*`, `lua_vision_core_runtime_*`), which the safe build compiles out. Viewfinder and photo capture are unaffected; the QR / colour / motion menu is inert | 03-10 |
| components/mosaic_ui/apps/bluetooth/bluetooth_avrcp_compat.c | plan 04-19 (image size): `#include "sdkconfig.h"` and one `#if CONFIG_MOSAIC_UI_BLUETOOTH_AUDIO` / `#endif` around the whole body. The file includes `esp_avrc_api.h` and defines `--wrap` handlers that exist only while the Bluetooth speaker App is built; with Bluetooth off (board defaults) it would not compile. Every caller is already inside `CONFIG_MOSAIC_UI_BLUETOOTH_AUDIO` in `bluetooth_audio_runtime.c` | 04-19 |
| README.md | replaced (D-12): the upstream ESP-MOSAICO-CLAW text is now a short mosaico-assist README (what it is, install through Vibe Mode as a Mosaico Ideas item, push-to-talk, privacy, limits, licences, links) | 05-13 |
| mosaico-ideas.json | replaced: the upstream listing (title ESP-MOSAICO-CLAW, readme `README.md`) is now the mosaico-assist Mosaico Ideas listing (schema `mosaico-ideas/project-release/1`, readme `docs/ideas/README.md`, English and machine-assisted zh-CN presentations) | 05-14 |
| fatfs_image/system/.recovery/music/Canon.mp3 | deleted (D-01): recording with no licence or credit, unused by the face build (only the vendor music app, unreachable with `CONFIG_MA_FACE_SKIP_VENDOR_UI`, reads a DATA `music` directory); licence question not worth asking Espressif for an asset we do not use | 05-04 |
| fatfs_image/system/.recovery/music/HAPPY MUSIC - Simon More - Happy Vibes.mp3 | deleted (D-01): track with no licence text, same reason as Canon.mp3 | 05-04 |
| fatfs_image/system/.recovery/photos/demo_picture.jpg | deleted (D-01): picture with no provenance, unused (only the vendor album app reads photos) | 05-04 |
| fatfs_image/system/.recovery/photos/self-portrait-with-straw-hat.jpg | deleted (D-01): reproduction of a painting with no stated source or licence, same reason | 05-04 |
| fatfs_image/system/apps/flappybird/launcher.json | deleted (D-01): demo app manifest; no file outside its own directory names it (grep recorded in the 05-04 summary), its icon has no licence | 05-04 |
| fatfs_image/system/apps/flappybird/assets/icon.jpg | deleted (D-01): icon with no provenance, part of the flappybird demo app | 05-04 |
| fatfs_image/system/apps/flappybird/scripts/flappybird.lua | deleted (D-01): demo game script, part of the flappybird demo app | 05-04 |
| components/mosaic_ui/common/mosaic_app_modules.cmake | plan 05-04 (D-01): new cache variable `MA_MOSAIC_UI_APPS` (default empty) and `MOSAIC_APP_SHIP_NAMES` (exported by `mosaic_collect_app_modules`: the apps whose directory name is listed). Inserted lines only; the module table still holds every app because mosaic_ui.c, mosaic_loader.c, mosaic_demo.c and mosaic_camera.c include the hub, tof and camera headers | 05-04 |
| components/mosaic_ui/CMakeLists.txt | plan 05-04 (D-01): the staging loops for the ui_apps image skip every bundle (and Lua logic file) whose app is not in `MOSAIC_APP_SHIP_NAMES`, except the common font catalog, so the vendor launcher apps and their artwork are not flashed (the vendor UI is not started with `CONFIG_MA_FACE_SKIP_VENDOR_UI`); two inserted `if(...) continue()` blocks | 05-04 |
| components/http_server/http_server_core.c | one inserted include, `#include "ma_ha_web.h"`, and one inserted line after the log routes, `ESP_RETURN_ON_ERROR(ma_ha_web_register(s_ctx.server), TAG, "Failed to register HA routes");` (a direct call, not a weak symbol: GNU ld does not pull an archive member to satisfy a weak reference). Nothing upstream is changed or removed | 02-06 |
| components/http_server/CMakeLists.txt | `ma_ha_web` appended to `http_server_requires` | 02-06 |
| components/http_server/frontend_source/src/App.tsx | `HaPage` lazy import and a `<Show when={currentTab() === 'ha'}>` block, inserted lines only | 02-07 |
| components/http_server/frontend_source/src/components/layout/Sidebar.tsx | `House` icon import, `IconHa`, `'navHa'` in the `LeafNode` label union and one `ha` leaf under System Settings in `NAV_TREE`; inserted lines only | 02-07 |
| components/http_server/frontend_source/src/state/dirty.ts | `'ha'` added to `TabId` and to the initial dirty map | 02-07 |
| components/http_server/frontend_source/src/i18n/en.ts | `navHa` and the `ha*` keys for the Home Assistant page, inserted after `navLogs`; plan 03-11 adds the `haBrain*` and `haSafety*` keys (Fallback brain and Agent safety blocks), inserted after `haCauseUnknown`; review IN-05 rewords `haBrainHint`, `haBrainAutoHint` and `haBrainOffHint` for the amended D-01 (text only) Plan 05-03 (D-13): presence states ask and denied (`haPresenceStAsk`, `haPresenceStDenied`) and the consent dialog sentence `haPresenceModalDevice`. | 02-07, 03-11, 03-review, 05-03 |
| components/http_server/frontend_source/src/i18n/zh-cn.ts | the same keys with Chinese translations (the typed `Dict` requires both), including the plan 03-11 `haBrain*` and `haSafety*` keys and the review IN-05 rewording of the same three hints Plan 05-03 (D-13): the same two keys plus `haPresenceModalDevice`, zh-cn proposed and awaiting a native check. | 02-07, 03-11, 03-review, 05-03 |
| components/http_server/frontend_source/src/components/ui/Banner.tsx | `kind: 'warning'` (orange text and tint) for the admin-token and no-pipeline notices | 02-07 |
| components/http_server/frontend_source/src/components/ui/SavePanel.tsx | two optional props, `discardLabel` (Discard button text, defaults to the shared `discardBtn` copy) and `saveDisabled` (blocks Save while the page shows a field error); pages that pass neither render as before | 04-10 |
| components/http_server/frontend_source/src/pages/LlmPage.tsx | plan 03-11 (D-10): a `visiblePresets` memo filters the provider preset buttons so `trial` is offered only while `llm_endpoint_provider` is `trial`; the `trial` preset object, its i18n key and `applyPreset` branch stay compiled; one use of `PRESET_BUTTONS.map` changed to `visiblePresets().map` | 03-11 |
| components/http_server/frontend_source/dist/index.html.gz | rebuilt with `pnpm build` from the sources above; no dependency change; rebuilt again by plan 03-11 for the Fallback brain and Agent safety blocks, and by review IN-05 for the reworded brain hints Rebuilt again by plan 05-03 (D-13): presence states ask and denied and the consent dialog sentence. | 02-07, 03-11, 03-review, 05-03 |

`.gitlab-ci.yml` and `.gitlab/` are left in place on purpose: GitHub ignores them and
keeping them reduces merge conflicts. They contain no upload job.

`.planning/` and `.claude/` are not part of the repository. They are excluded locally
through `.git/info/exclude` (D-11), and check_fork.py fails if any tracked path starts with
`.planning/` or `.local/`.

## Update procedure

Reversibility: costly. D-09 chose a merge-based fork; switching to a snapshot or a GitHub
fork later rewrites shared history.

1. Make sure the working tree is clean and CI is green on the current head.
2. `git fetch upstream`. The `upstream` remote is fetch-only; its push URL is `DISABLED`.
3. Choose one full 40-character SHA on upstream `master`. Never merge a branch name, so the
   result is reproducible: `git merge <full-sha>`.
4. Resolve conflicts in the files listed under "Local edits" first. Keep upstream's change
   unless it removes one of our edits.
5. Update every row in "Pins" that changed: the esp-mosaico-claw row, both gitlinks (check
   `git submodule status`), the BSP SHAs and the patch Base-commit if upstream moved them.
   Re-read "Do not bump" before accepting any dependency move.
6. Run `git submodule update --init --recursive`, rebuild in the pinned container, and run
   `python3 tools/ci/check_fork.py`. It must exit 0. Because the diff base is the
   esp-mosaico-claw row, step 5 is what moves that base.
7. Commit the table update together with the merge, or immediately after it.

## Upstream behaviours to review in Phase 2

Recorded now so they are not forgotten; none is changed in Phase 1.

- `components/region_service`: looks up the country over HTTPS at
  `https://gspe1-ssl.ls.apple.com/pep/gcc` (`CONFIG_REGION_SERVICE_GEOIP_URL`). A voice
  satellite should not call a third-party geolocation service on its own.
- `components/trial_provider`: contacts the vendor trial servers
  `https://as.esp-claw.com` and `https://mosaico-asr.espressif.com.cn`
  (`CONFIG_TRIAL_SERVER_URL_INTL`, `CONFIG_TRIAL_SERVER_URL_CN`) to obtain trial
  credentials.
- `sdkconfig.defaults`: `CONFIG_ESP_WS_CLIENT_REDIRECT_SAME_HOST_ONLY=n` was meant to let the
  WebSocket client follow a redirect to another host. A client that sends a bearer token
  must not do that. Resolved in the Phase 2 review fix (WR-02): the line is now `=y`, but
  the pinned esp_websocket_client 1.8.0 has no such symbol and follows any 3xx upgrade
  answer on its own, so the device code ends the session on a second BEFORE_CONNECT before
  it sends the token.

## Facts found while planning

- `project_identity.cmake` does not exist at utils pin `be151ae`; it appears only at utils
  HEAD `f58f4f9`. There is nothing to patch for project identity at the pin.
- `esp_mosaico_app_recovery` and `esp_mosaico_boot` are under
  `esp-mosaico-vibe-mode/components/` at the pin, not under `mosaico-tools/components/`.
