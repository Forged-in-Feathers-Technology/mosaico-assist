# 02-ui-stack

FND-04, item "LVGL without GSP": can the product tree build, package and boot with the esp-gsp
Mosaic UI off? Host-side result (plan 01-23, Task 1), two variants, **neither compiles**.
Nothing was written to the board. The board half (boot, Vibe Mode, restore) has nothing to run
on, see "What is left".

| variant | overrides | profile | result |
| --- | --- | --- | --- |
| 1: vendor system UI on (the plan's literal list) | GSP=n, SYSTEM_UI=y | `profile.cmake` | closed route: 2 files, 7 errors (below) |
| 2: native, no vendor UI (the planned stack: own screens through display_service) | GSP=n, SYSTEM_UI=n | `profile-native.cmake` | 5 targets in `main` fail on missing headers (section "Variant 2") |

Variant 2 goes beyond the plan's literal override list (deviation, ordered by the coordinator):
`APP_CLAW_SYSTEM_UI_ENABLE` is an independent option, and the vendor system UI is not part of the
planned stack, so variant 2 is the configuration that answers the question. Variant 1 stays
recorded as a closed route.

Files:

- `profile.cmake`, `sdkconfig.gsp-off`: the build profile of variant 1 (`profile-native.cmake` and
  `sdkconfig.gsp-off-system-ui-off` are variant 2; same mechanism, other override file).
  The profile of variant 1: It appends two lines
  (`CONFIG_APP_CLAW_MOSAIC_GSP_ENABLE=n`, `CONFIG_APP_CLAW_SYSTEM_UI_ENABLE=y`) to
  `SDKCONFIG_DEFAULTS` after the board manager's defaults, and edits no other file. Used as
  `tools/host/docker_build.sh ui-lvgl --profile spikes/02-ui-stack/profile.cmake`
  (variant 2: label `ui-native-off`, `profile-native.cmake`).
- `package_probe.sh`: runs the real `tools/package_irisfw.py` on three copies of a finished
  build's metadata (no `ui_apps` entry, a 0-byte `ui_apps.bin`, a 4,096-byte one). Host only.
- `fixtures/`: scrubbed logs (`scrub.py --mode serial`, `check_scrub.py` clean).

## The build, in the order it went

| attempt | what happened | fixture |
| --- | --- | --- |
| 1 | `idf.py -DESP_MOSAICO_BUILD_PROFILE=... bmgr` on a fresh clone: "esp_board_manager is missing or failed to load" (the 01-12 trap, again). The board manager bootstrap refuses to run when idf.py has any `-D` option. | `attempt1.log` |
| 2 | bmgr fixed (below); the build step then died in CMake: with a `-D` option idf.py runs CMake once before it loads the board manager extension, so `SDKCONFIG_DEFAULTS` was empty and my own guard in `profile.cmake` stopped the run (without the guard this run configures target esp32, as in 01-12). | `attempt2.log` |
| 3 | profile rebuilds the defaults list for that early run (same list the extension injects later: `sdkconfig.defaults`, then `board_manager.defaults`). Configure succeeded for `esp32s31`; compile stopped on two files. | `attempt3-configure.log`, `attempt3-compile.log` |
| 3b | `ninja -k 0` in the same tree, to see every failure, not only the first. Two failed targets, seven errors, nothing else. | `ninja-k0.log` |

Fixes made for this (no upstream file touched):

- `tools/ci/build_inside.sh` now passes the extra idf.py options to the build step only, not to
  `idf.py bmgr` (test: `test_extra_idf_options_reach_the_build_but_not_the_board_manager_step`,
  mutation-checked). A build without extra options runs the same commands as before.
- `profile.cmake` rebuilds the board defaults list when it is empty, and stops if
  `board_manager.defaults` is not part of it.

## Result of the GSP-off build: compile failure in two files

1. `components/app_claw/app_claw.c:597`: `'system_ui_callbacks_t' has no member named
   'on_app_exit_swipe'`. The product's own `app_claw` copy uses a callback that the pinned
   `esp-claw` `system_ui` (`50072775`) does not have. This code is behind
   `CONFIG_APP_CLAW_SYSTEM_UI_ENABLE`, so the product never compiled it.
2. `third-party/esp-claw/components/common/system_ui/src/system_ui.c` (5 errors): the pinned
   `system_ui` calls `display_service_add_touch_observer`, `display_service_remove_touch_observer`
   and uses `display_service_touch_observer_handle_t` / `DISPLAY_SERVICE_TOUCH_OBSERVER_INVALID`.
   The product replaces `display_service` with its own `components/display_service`, whose
   header only has `display_service_set_touch_observer` (the stock one in the submodule has the
   add/remove pair).

So the product's display service and the pinned LVGL system UI are from different generations.
Making the variant build means editing product components (two files at least, plus runtime work
to let the system UI share the display with the presenter that owns it), which is outside a
build profile and outside this spike. No such edit was made.

Configuration really was GSP off, system UI on, everything else as in the product
(`fixtures/sdkconfig.diff.log`, compared with the `baseline-probe-a` build of the same sources):
three symbols differ (`APP_CLAW_MOSAIC_GSP_ENABLE` y to not set, `APP_CLAW_SYSTEM_UI_ENABLE`
not set to y, and `MOSAIC_UI_BLUETOOTH_AUDIO` gone because it depends on GSP; the
`MOSAIC_UI_AI_CREATE_DEVICE_MOCK` default comment goes with it); the other 2,052 assigned lines are
equal and the target is `esp32s31`. The SPI2 patch was applied.

## Sizes (bytes) and the `ui_apps` question

| image | product (`baseline-probe-a`) | variant (`ui-lvgl`) | delta |
| --- | --- | --- | --- |
| app `Mosaico-Claw.bin` | 6,913,472 | **not produced** (compile failure) | none measurable |
| `ui_apps.bin` (3200K partition) | 3,272,464 (`12d9c953`) | 3,272,464 (`12d9c953`) | 0, byte-identical |
| `system.bin` | 3,072,000 (`42e3b651`) | 3,072,000 (`42e3b651`) | 0, byte-identical |
| partition table | 3,072 (`07ec24c7`) | 3,072 (`07ec24c7`) | 0 |

- **A `ui_apps` image is produced with GSP off.** `components/mosaic_ui` is still compiled and
  still stages and packs its `.gspb` bundles into the `ui_apps` partition image; only its
  `libmosaic_ui.a` shrinks (7,747,716 to 7,517,696, 230,020 bytes). So the plan's expectation
  (no `ui_apps` image, KeyError in `package_irisfw.py`) does not arise from this variant, and
  the "empty `ui_apps` image" fallback is not needed to package it.
- Components that disappear at the library level: `network_provisioning_service` and
  `wechat_binding_service` (empty with GSP off). `asr_service`, `weather_service`,
  `cap_im_ai_create` and `display_service` are the same size in both builds, they do not
  depend on GSP in this tree. `system_ui` is added. The libraries that depend on `app_claw`
  were not built, so their size cannot be compared (`fixtures/images.log`).
- `dependencies.lock` written by the variant configure differs from the committed one: `mosaic_ui`,
  `network_provisioning_service`, `wechat_binding_service` removed, `system_ui` added, no version
  changed (`fixtures/lock.log`). It stays in the build clone; the committed lock is untouched.
  `build_inside.sh`'s own lock check never ran because the build stopped first.

## What `tools/package_irisfw.py` does without or with a thin `ui_apps` image

Run for real on host copies (`package_probe.sh`, `fixtures/packaging.log`), script unchanged:

- no `ui_apps` entry in `flasher_args.json`: `Iris firmware packaging failed: 'ui_apps'` (the
  `KeyError` at `flasher["ui_apps"]`), exit 1, no bundle.
- 0-byte `ui_apps.bin`: refused by the vendor stage,
  `ValueError: ui_apps image is missing or empty`, exit 1. A zero-length image is therefore not
  an option for a bundle.
- 4,096-byte `ui_apps.bin` (case `thin-image`): the vendor stage `prepare_system_update.py` accepts it (the run
  reaches the next step); the bundle builder then stops because the host python has no
  `aiohttp` (the container recipe installs the Iris packages for this step, the host does not).
  No bundle was built, so whether the board's System Update accepts a minimal `ui_apps` image
  is **not tested**.

## Variant 2: GSP off and vendor system UI off

Built once as `ui-native-off` (one build, 6.1 GB of memory available before it), then
`ninja -k 0` in the same tree for the full list. Logs: `native-configure.log`,
`native-compile.log`, `native-sdkconfig.diff.log`, `native-lock.log`, `native-images.log`.

**Compile result: failed.** Configure succeeded for esp32s31 (defaults chain
`sdkconfig.defaults`, `board_manager.defaults`, the override file). Every component compiles
except `main`: 5 targets fail and nothing else does, so the vendor `app_claw` / `system_ui`
errors of variant 1 are gone.

| target | error |
| --- | --- |
| `main/platform/mosaic_settings_platform.c`, and `main/main.c` through it | `network_provisioning_service.h: No such file or directory` |
| `main/platform/mosaic_battery_platform.c` | `mosaic_settings.h: No such file or directory` |
| `main/platform/mosaic_imu_platform.c` | `mosaic_imu.h: No such file or directory` |
| `main/platform/mosaic_button_platform.c` | `mosaic_ui.h: No such file or directory` (the compiler's hint: add `mosaic_ui` to REQUIRES in `main/CMakeLists.txt`) |

Cause: `main/CMakeLists.txt` compiles every file under `main/platform` (`SRC_DIRS`), and
`main/main.c` includes `mosaic_settings_platform.h` without a guard. Those files belong to the
GSP stack (`mosaic_ui`, `network_provisioning_service`) and get their headers only because
`main/idf_component.yml` pulls those components in when `APP_CLAW_MOSAIC_GSP_ENABLE` is true.
With GSP off they are gone from the lock and from `main`'s include path. The same
configuration is therefore not a supported shape of the product's `main` component, whatever the
UI choice. The smallest fix is in product files (an explicit, GSP-conditional source list and
guarded include in `main`, a few dozen lines); none was made. For variant 1 `main` was not
reached (it waits for `app_claw`), so it is not measured whether it fails the same way; the same
four missing headers are expected.

Configuration (`native-sdkconfig.diff.log`, against `baseline-probe-a`): only
`APP_CLAW_MOSAIC_GSP_ENABLE` (y to not set) and `MOSAIC_UI_BLUETOOTH_AUDIO` (gone, depends on
GSP) differ; `APP_CLAW_SYSTEM_UI_ENABLE` stays not set as in the product. 2,052 of 2,054 assigned
lines are equal, target `esp32s31`.

Images and libraries (bytes, `native-images.log`): the app image is **not produced**, so there is
no app size delta; `ui_apps.bin` 3,272,464 and `system.bin` 3,072,000 are byte-identical to the
product's and the partition table is identical. `libmosaic_ui.a` 7,747,716 to 7,517,696; the only
other library differences are `main` (not built), `network_provisioning_service` and
`wechat_binding_service` (empty). The other 288 libraries are the same size, including
`display_service` (809,890), `esp_lvgl_present` (409,800), `lvgl` (25,505,206),
`lua_module_lvgl`, `esp_display_present` and the CO5300 and touch drivers: LVGL, display_service
and esp_lvgl_present are still **built**. Whether they are **linked** is not known: there is no
link, hence no map file, and so no static internal RAM delta. These numbers were not obtained
and are not estimated.

Lock (`native-lock.log`): `mosaic_ui`, `network_provisioning_service`, `wechat_binding_service`
removed, nothing added, no version changed; 153 of 156 components unchanged. The committed lock is
untouched (the variant's lock stays in the build clone).

Packaging: no `.irisfw`. `build_inside.sh` stops at the build, before the packaging step, and
there is no app image to package. The `ui_apps` image exists and is the product's.

What would draw at boot, from the code: with `SYSTEM_UI` off `app_claw_ui_start()` returns
`ESP_OK` without starting anything (`components/app_claw/app_claw.c`), and with GSP off `main.c`
calls it in place of `mosaic_ui_start()`. Nothing else in `main` or the components starts a
screen, so no UI would be drawn after the board manager has initialised the panel. The board's LCD
device carries the `mosaico_boot_splash` dependency (`boards/esp_mosaico/board_devices.yaml`), so
a boot logo is probably drawn at LCD init; this is read from the configuration, not seen on the
board. Own screens would have to be written (planned `ma_*` screens).

Lost with GSP off, from `main/main.c` and the component CMake files (GSP-gated code): the Mosaic
UI and its launcher/apps (`mosaic_ui_start`), `weather_service` start, `network_provisioning_service`
(the on-device Wi-Fi setup flow), `wechat_binding_service` (WeChat login), the AI-create
capability, the battery monitor and battery provider, the IMU and button platforms, and the
`mosaic_ui_diagnostics` CLI commands. Wi-Fi without the provisioning service: the GSP-off branches
of `main.c` call `http_server_start()` and `captive_dns_start()` on the soft AP (the stock
ESP-Claw web setup portal), keep `register_wifi_command()` (serial CLI) and read the SSID from the
saved config, so a user could still get Wi-Fi through the web portal or the CLI.
Not tested on the board.

## What is left

Task 2 (boot the variant, restore the product build) has no variant image to boot in either
variant, and the `ui_apps` fallback it would need is not required. Decision 02 can be written
from the above (not written yet): a profile-only route is closed for both variants; the fallback
is native `ma_*` screens through the existing presenter with GSP enabled. Not run: any board write, any boot of a variant, the
System-Update-accepts-a-thin-`ui_apps` test.
