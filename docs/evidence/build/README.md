# First pinned build from a fresh clone (plan 01-04, FND-02)

Measured on 2026-11-24 by `tools/host/docker_build.sh baseline-a` from a fresh
`git clone --no-local` of commit `2af252b531a3628fb1db91d4d1fccadbd876ee5b`. The unmodified
upstream configuration was built: GSP is on (`CONFIG_APP_CLAW_MOSAIC_GSP_ENABLE=y`), no spike
flag and no build profile was set, `CONFIG_APP_REPRODUCIBLE_BUILD` is not set.

## Toolchain (printed by the container before the build)

| item | value |
| --- | --- |
| image | `espressif/idf@sha256:0e714292d8b4e6e75cb42e25461716221448858e125d96dbfea09732964c412d` (pulled by digest) |
| IDF commit | `2b10d1278a547f5dc92efbe516144b4ae85f80cb`, equal to the pin (assumption A1 holds) |
| `idf.py --version` | `ESP-IDF v6.1-dev-9362-g2b10d1278a5` (the branch is named release/v6.2, its `git describe` still says v6.1-dev) |
| Python in the image | 3.14.4 |
| idf-component-manager | 3.1.2 (the same version `requirements.lock` pins) |
| pip install | `--require-hashes --only-binary :all: --no-deps -r requirements.lock`, then `pip check`: "No broken requirements found" |

## Checks that passed on the real log

- SPI2 patch: `-- [edge_agent] Applied ESP-IDF patch 'spi2_sct_fix'` in the configure output;
  `check_patch_applied.sh` printed `OK (patch 'spi2_sct_fix' applied)` and confirmed the patch
  reverses cleanly on the IDF tree. The other three patches reported `already applied`.
- Board manager: `idf.py -B ... bmgr -c ./boards -b esp_mosaico` ran to the end with
  `-B` honoured.
- `esp_board_manager` resolved to **0.6.2** (not 0.7.x), so no `~0.6.2` tightening was needed in
  `main/idf_component.yml`. Other resolved versions of note: `mcp-c-sdk` 2.2.0,
  `esp_codec_dev` 1.6.2, `esp_websocket_client` 1.8.0, `esp_audio_effects` 1.3.0~1,
  `lvgl/lvgl` 9.5.0.
- `dependencies.lock` (2345 lines, target `esp32s31`, version 3.0.0, sha256
  `49a02eef21d7d7b30ad5747a2ea0d91005ad370f529d727fed84c0911c671702`) was written by this build
  and is committed with this file. The second fresh-clone build is compared in
  `reproducibility.json`.

## Sizes against the partition limits (`partitions_16MB.csv`)

| image | file bytes | partition bytes | free bytes | used |
| --- | --- | --- | --- | --- |
| app (`Mosaico-Claw.bin`, `main_app` at 0x210000, 8000K) | 6,911,888 | 8,192,000 | 1,280,112 | 84.4% |
| ui_apps (`ui_apps.bin`, 0x9E0000, 3200K) | 3,272,464 | 3,276,800 | **4,336** | **99.87%** |
| system (`system.bin`, 0xD00000, 3000K) | 3,072,000 | 3,072,000 | 0 (see below) | 100% of the image file |

The ui_apps resource image has 4,336 bytes of headroom. Any growth of the upstream UI assets
or of a font set overflows `ui_apps`; the build fails at that point (the partition size is
fixed by the retained layout and cannot be changed). `system.bin` is the LittleFS image
and is written at the full size of its partition, so its file size says nothing about how
much of it is used; how full the LittleFS is was not measured here.

## Flash parts of this build (`flasher_args.json`, copied verbatim)

| offset | file | bytes | policy tier (`tools/board/policy.py`) |
| --- | --- | --- | --- |
| 0x2000 | `bootloader/bootloader.bin` | 19,648 | ask (Tier 1) |
| 0x8000 | `partition_table/partition-table.bin` | 3,072 | ask (Tier 1) |
| 0x9000 | `ota_data_initial.bin` | 8,192 | ask (Tier 1) |
| 0x210000 | `Mosaico-Claw.bin` | 6,911,888 | allow, inside `main_app` |
| 0x9E0000 | `mmap_build/ui_apps/ui_apps/ui_apps.bin` | 3,272,464 | allow, inside `ui_apps` |
| 0xD00000 | `system.bin` | 3,072,000 | allow, inside `system` |

Expectation A7 (Tier 1 parts at 0x2000, 0x8000 and 0x9000) holds. No part starts at or
inside `vibe_mode` (0x20000 to 0x1E0000), `sysmeta`, `phy_init` or `coredump`:
`tools/ci/compare_builds.py` reports `protected_ranges_clear: true` and no `protected_hits`.
The built `partition-table.bin` decodes to the nine partitions of `partitions_16MB.csv`
(`policy.table_matches`: True).

## Second fresh-clone build (`reproducibility.json`)

`baseline-b` was built from a fresh clone at commit `19227d02dc7880a14c7c0ae1eb285a02cce7e14a`,
the commit that holds `dependencies.lock`. The container's `check_lock_unchanged.sh` printed
`OK (dependencies.lock equals HEAD)` and `git diff --exit-code HEAD -- dependencies.lock` in
the clone exits 0. `tools/ci/compare_builds.py` on the two build directories (bar set by the
plan: lock, partition table, offsets and sdkconfig):

| check | result |
| --- | --- |
| lock_equal | true |
| partition_table_equal | true |
| offsets_equal | true |
| sdkconfig_equal | true |
| protected_ranges_clear | true |

Per flash part: partition table, `ota_data_initial.bin`, `ui_apps.bin` and `system.bin` are
**byte-identical**. `Mosaico-Claw.bin` (68 of 6,911,888 bytes differ) and `bootloader.bin` (36 of
19,648 bytes differ) are **not**; both keep their size. Every differing byte is a build time
stamp or a digest of it: the time-of-day in `esp_app_desc_t` (01:23:39 against 01:30:49), the
`app_elf_sha256` field, the image checksum byte and the trailing SHA-256 in the app, and the
build time string and trailing SHA-256 in the bootloader. No path and no other byte differs.
`CONFIG_APP_REPRODUCIBLE_BUILD` stays off, as the plan requires. The user's definition of
reproducible for FND-02 (same lock, partition table, offsets and configuration; binaries only
measured) is met; byte identity of the app and bootloader is not, for this reason only.

Note: the build's IDF version string reads `v6.1-dev-9362-g2b10d1278a5-dirty` in both builds,
because the SPI2 patch is applied into the IDF tree at configure time.

## Not produced: the `.irisfw` bundle

The recipe's last step, `tools/package_irisfw.py`, failed in the same container run (after
the build, the patch check and the lock check had passed):

```
File ".../ESP-Iris/components/esp_iris/tools/iris_gateway/cli.py", line 23, in <module>
    from aiohttp import (
ModuleNotFoundError: No module named 'aiohttp'
```

`esp_iris.py bundle build` imports the whole Iris gateway, which needs the vendor's own
runtime packages (aiohttp, zeroconf and their dependencies). They are in no hash lock of this
repository and were not installed. `Mosaico-Claw-system-update.irisfw` therefore does not
exist for this build, and `docker_build.sh` ended with status 1.
