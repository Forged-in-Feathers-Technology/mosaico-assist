# Phase 3: safe by construction (plan 03-10, SAFE-01, SAFE-04, D-14, D-17, D-19)

Build under test: `p3-10-safe`, commit `734af80` (the tree of `6222432` plus a seed revert; the docs of
this file came after). `docker_build.sh p3-10-safe` exits 0, `check_lock_unchanged` and
`check_lock_honoured` pass, and the new build step "Check: safe-by-default resolved sdkconfig" prints
`check_sdkconfig_safe: PASS (9 symbols off, 3 required on)` inside the container (exit 26 on failure).
The same checker, run on the host against the build's resolved `sdkconfig` and
`components/app_claw/Kconfig`, passes too. Main app image: 6,481,216 bytes (0x62E540) inside the
8,192,000-byte `main_app` partition; the Phase 1 baseline was 6,911,888 bytes and the last Phase 2
build (`p2-review-fix2`) 6,810,016 bytes, so this build is 328,800 bytes smaller than Phase 2. The
build does not report internal RAM; the device-side figures of Phase 2 stay the reference (plan 03-02
grew `ma_voice_core_t` by about 2 KB, so the internal-RAM headroom of Phase 2 (`healthy` int_free
103,011 B, largest block 36,864 B) is the number to re-measure on hardware; compiling out the IM,
inspect, camera and image code can only free flash and boot-time heap, not add to it).

## Resolved lines (the nine forbidden symbols and the kept ones)

| symbol | resolved sdkconfig | requirement |
| --- | --- | --- |
| `CONFIG_APP_CLAW_CAP_IM_QQ` | `# ... is not set` | SAFE-01 |
| `CONFIG_APP_CLAW_CAP_IM_FEISHU` | `# ... is not set` | SAFE-01 |
| `CONFIG_APP_CLAW_CAP_IM_TG` | `# ... is not set` | SAFE-01 |
| `CONFIG_APP_CLAW_CAP_IM_WECHAT` | `# ... is not set` | SAFE-01 |
| `CONFIG_APP_CLAW_CAP_LLM_INSPECT` | `# ... is not set` | SAFE-04 |
| `CONFIG_APP_CLAW_LUA_MODULE_CAMERA` | `# ... is not set` | SAFE-04 |
| `CONFIG_APP_CLAW_LUA_MODULE_VISION` | `# ... is not set` | SAFE-04 |
| `CONFIG_APP_CLAW_LUA_MODULE_IMAGE` | `# ... is not set` | SAFE-04 |
| `CONFIG_APP_CLAW_CAP_HTTP_REQUEST` | `# ... is not set` | D-14 |
| `CONFIG_APP_CLAW_CAP_IM_LOCAL` | `=y` (local web chat stays) | D-17 |
| `CONFIG_APP_CLAW_CAP_LUA`, `_SKILL_MGR`, `_WEB_SEARCH` | `=y` (required by the checker) | D-14 |
| `CONFIG_APP_CLAW_CAP_MCP_SERVER` | `=y` (compiled, never started, see D-19) | D-19 |
| `CONFIG_APP_CLAW_MOSAIC_GSP_ENABLE` | `=y` (the Phase 2 face needs it) | Phase 2 |

Two places overrode the lock-in and are fixed: `boards/esp_mosaico/sdkconfig.defaults.board` set
`CONFIG_APP_CLAW_LUA_MODULE_CAMERA=y` and the board manager's defaults win over `sdkconfig.defaults`
(the checker caught it on the first build); it is now `n`. `LUA_MODULE_VISION` has a `depends on
ESP_BOARD_DEV_CAMERA_SUPPORT`, which is on for this board, so it resolves to an explicit off line.

## Source force of vision (SAFE-04)

`components/app_claw/app_claw.c` sets `supports_vision` to the constant `false` at both places where
the LLM config is filled (line 653 and line 746). Whatever NVS, the LLM page or the web config store in
`llm_supports_vision` is ignored: re-enabling vision needs a source change and a rebuild.

## Decoupling the vendor UI from what is compiled out (user-visible losses)

Compiling out the IM channels and the vision module broke the vendor Mosaic UI in two places. The
user approved both fixes (orchestrator checkpoints 2026-11-29); SAFE-01 and SAFE-04 stay as locked.

1. `APP_CLAW_MOSAIC_GSP_ENABLE` depended on `APP_CLAW_CAP_IM_WECHAT` (`main/Kconfig.projbuild`), so
   with WeChat off the whole GSP UI, including the network provisioning service and the Phase 2
   face start, vanished. The `depends on` line is removed; `wechat_binding_service` builds a no-op stub
   (`wechat_binding_service_stub.c`) when WeChat is off; `main.c` wraps the one initializer line that
   names `main_wechat_binding_persist`. **Loss: the WeChat binding screen of the vendor UI is inert**
   (the stub reports idle and unconfigured; starting it returns `ESP_ERR_NOT_SUPPORTED`).
2. The vendor Camera app's recognition (`components/mosaic_ui/apps/camera/camera_vision.c`) calls
   `motion_detect_*` and `lua_vision_core_runtime_*` from the Lua vision module. The file is now
   guarded by `CONFIG_APP_CLAW_LUA_MODULE_VISION` with stubs otherwise (`camera_vision_init` returns
   `ESP_ERR_NOT_SUPPORTED`, so `mosaic_camera_set_recognition_mode` fails and the app keeps recognition
   OFF). **Loss: the Camera app's QR, colour and motion recognition menu does nothing**; the
   viewfinder and photo capture do not use that file and are unchanged. These losses were verified by
   reading the code and by a green link, not on the device.

Every upstream-owned file touched has a row in `UPSTREAM.md` and an entry in
`tools/ci/fork_allowlist.txt` (`check_fork.py` green).

## Lock and seed

`dependencies.lock` and `tools/ci/cm_seed_sdkconfig.json` are unchanged and the lock check passes: the
committed lock still carries four local path entries that the build no longer uses
(`cap_http_request`, `cap_llm_inspect`, `lua_module_camera`, `lua_module_image`; every other entry, including `lua_module_vision`, is still locked). A refresh of the seed to
the safe values was tried and rejected: the component manager then re-solved the lock and floated
`espressif/esp_display_present` from 1.2.2 to 1.2.3 (a version change, the plan's stop condition), and
`cm_seed.py refresh` dropped `LUA_MODULE_VISION_COLOR_DETECT` and `LUA_MODULE_VISION_ESPDET`, whose
absence made cmake fail ("used in if clauses, but not found in any Kconfig file"). Counts of that
rejected solve: 4 local entries removed, 1 version changed, 0 added. Nothing of it was committed. A
shrinking refresh needs the esp_display_present pin handled first; it is not needed for the guarantees
here, because the checker reads the resolved sdkconfig, not the lock. `LICENSES.md`: `check_licenses.py`
passes (156 locked components, 184 rows); no row changed.

## D-19: the MCP server is compiled but never started

`grep -rnE 'cap_mcp_server_(init|start)\(' main components` finds no file (it is only called from the
upstream sample `application/mcp_server_point/main/main.c` and inside `cap_mcp_server.c`, neither is in
this firmware). `CONFIG_APP_CLAW_CAP_MCP_SERVER` stays `=y` so the capability exists, but nothing
starts a server socket; opting in is a later phase's decision.

## A12: the Lua `board_manager` module cannot capture

`lua_module_board_manager.c` (`lua_bm_get_camera_paths`, lines 57 to 75) only reads the camera device
path (`dev_path`, `meta_path`) from the board manager under `CONFIG_ESP_BOARD_DEV_CAMERA_SUPPORT`, with
the comment "Query only: the board owns the camera and its lifetime"; its README says it never
initialises the camera. Capturing a frame needs the `camera` Lua module, now compiled out, so
`board_manager` stays on. Residual: a Lua script could open `/dev/video*` through the VFS but cannot
start a V4L2 stream without ioctl, low risk, and the voice agent cannot run Lua (by the design of plan 03-07,
whose authorizer allows only Home Assistant tools and web search; that plan is not built yet, so this is
a stated design, not yet evidence).
