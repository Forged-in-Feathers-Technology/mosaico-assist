# First pinned build from a fresh clone (plan 01-04, FND-02)

Measured on 2026-11-24 by `tools/host/docker_build.sh` from two fresh `git clone --no-local`
copies (`baseline-a`, `baseline-b`) of the same commit `ecb59355301c`,
both recipe runs exiting 0. An earlier pair of builds, made before the Iris packaging set existed,
gave the same comparison result and is not part of this record. The unmodified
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

`baseline-a` and `baseline-b` are two fresh clones of `ecb59355301c`,
which holds `dependencies.lock`. In each, `check_lock_unchanged.sh` printed
`OK (dependencies.lock equals HEAD)`; in the `baseline-b` clone
`git diff --exit-code HEAD -- dependencies.lock` exits 0, and the lock in the `baseline-a` clone after
its build is byte-identical to the committed one (`cmp`). `tools/ci/compare_builds.py` on the two build
directories (bar set by the plan: lock, partition table, offsets and sdkconfig):

| check | result |
| --- | --- |
| lock_equal | true |
| partition_table_equal | true |
| offsets_equal | true |
| sdkconfig_equal | true |
| protected_ranges_clear | true |

Per flash part: partition table, `ota_data_initial.bin`, `ui_apps.bin` and `system.bin` are
**byte-identical**. `Mosaico-Claw.bin` (67 of 6,911,888 bytes differ) and `bootloader.bin` (35 of
19,648 bytes differ) are **not**; both keep their size. Every differing byte is a build time
stamp or a digest of it: the time-of-day in `esp_app_desc_t` (02:12:12 against 02:19:24), the
`app_elf_sha256` field, the image checksum byte and the trailing SHA-256 in the app, and the
build time string, checksum byte and trailing SHA-256 in the bootloader. No path and no other byte
differs. `CONFIG_APP_REPRODUCIBLE_BUILD` stays off, as the plan requires. The user's definition of
reproducible for FND-02 (same lock, partition table, offsets and configuration; binaries only
measured) is met; byte identity of the app and bootloader is not, for this reason only.

Note: the build's IDF version string reads `v6.1-dev-9362-g2b10d1278a5-dirty` in both builds,
because the SPI2 patch is applied into the IDF tree at configure time.

## The `.irisfw` bundles (`irisfw.json`)

`esp_iris.py bundle build` imports the whole vendor Iris gateway, which needs packages that are
not in the build set. The first attempt failed at `import aiohttp`. The recipe now installs the
vendor's own runtime versions from a second hash-locked file, `tools/ci/requirements-iris.lock`
(16 packages, wheels only, all released before 2026-11-10, hash sets equal to PyPI), into an
isolated `--target` directory with `--require-hashes --only-binary :all:` and puts that directory
on `PYTHONPATH` for the packaging step only (`tools/ci/package_iris.sh`).

Isolation, measured inside the container (`iris-isolation.json`, identical for both builds): the
build environment's package versions and import locations are identical before the install, after
the install and after packaging, and none of the 16 packages resolves into the isolated
directory in the build's own view (cryptography 50.0.2, idna 3.20, pycparser 3.12 stay). The
packaging step sees the vendor pins from the isolated directory (cryptography 46.0.7, idna 3.19,
pycparser 3.0, aiohttp 3.14.3, and so on). The steps before packaging never had the directory on
the path.

| | `baseline-a` | `baseline-b` |
| --- | --- | --- |
| size | 6,182,394 bytes | 6,182,390 bytes |
| sha256 | `c18121cec5318…` (full digest in `irisfw.json`) | `385b7645c5a12…` (full digest in `irisfw.json`) |

Members of each (zip): `manifest.json` (899 bytes), `ota_0.bin` (6,911,888, the app image),
`partition-table.bin` (4,096, the build's table padded with 0xFF), `ui_apps.bin` (3,272,464) and
`system.bin` (3,072,000). The manifest (`esp-iris-system-update/0.2`, chip 32, flash 16 MiB,
release 0.8.1) has four components: partition_table at 0x8000, application at 0x210000, data at
0x9E0000 (ui_apps) and data at 0xD00000 (system). `policy.check_bundle_manifest` accepts both
manifests. No component targets `vibe_mode`, `sysmeta`, `phy_init`, `coredump`, `nvs`, a
bootloader or a recovery, and the bundle has no recovery or bootloader member.

The two bundles **differ**, in `manifest.json` and `ota_0.bin` only: `ota_0.bin` is the app
image, which differs by build time stamps as above, and the manifest holds its sha256. The
partition table, `ui_apps.bin` and `system.bin` members are byte-identical.

## Risks and notes

- **ui_apps is 99.87% full: 4,336 bytes free of 3,276,800.** Any growth of the upstream UI assets
  or a font set overflows the partition, which the retained layout fixes. Every later plan that
  touches `ui_apps` content must check this number first.
- `tools/ci/scrub.py --check` flags the public sha256 digests in `dependencies.lock` and in
  `reproducibility.json`, `irisfw.json` and `iris-isolation.json` with its `hex-secret` rule.
  They are component and binary digests, not secrets. The scrubber was not loosened; plan 01-06
  (secret scanning) decides how to allow them. This README and `flasher_args.json` scrub clean.
- `system.bin` is written at the full size of its partition, so how full the LittleFS is was not
  measured.

## The build path is part of the lock (found by the first CI run)

The first GitHub run (push to main at 3882ce2, run 45657492298) built fine and then failed
the lock check: `dependencies.lock` differed in one line, the project-level `manifest_hash`.
All local builds (`baseline-a`, `baseline-b`, and the probe build that includes
`ma_memprobe`) give `3c94cfe6...` when built at `/work`. A reconfigure of the same commit in the
pinned container mounted at `/__w/mosaico-assist/mosaico-assist`, the runner's checkout path,
gives exactly the CI value `4d6a1348...`. The cause is that `components/gen_bmgr_codes/
idf_component.yml`, generated by the board manager step, contains absolute `path:` entries
that enter the hash. No version changed and nothing needed re-locking: an earlier guess that
the added component changed the hash was wrong and was disproved by the `/work` builds.

The recipe now fixes the path: `tools/ci/build_inside.sh` refuses with exit 25 unless the
tree is at `/work` (the path `tools/host/docker_build.sh` mounts), and the CI `build` job
copies its whole checkout, `.git` and submodules included, to `/work` and collects the
records from there. The lock, the lock check and the other gates were not touched.


## The lock was never honoured (plan 01-18)

Run 45829637618 on fd2659c failed only at `check_lock_unchanged`: `espressif/esp_display_present`
resolved to 1.2.3 (a new registry release) against 1.2.2 in the committed lock. The cause was
older than the release: every build, local and CI, printed `Direct dependencies have changed,
solving dependencies.` for `/work/dependencies.lock` (and two more notices that re-solve), so
the lock was never read as a constraint.

Mechanism (idf-component-manager 3.1.2 in ESP-IDF 6.2 `build.cmake`/`project.cmake`): the first
component-manager pass of a configure has no sdkconfig, so every manifest dependency under
`rules: - if: $CONFIG{...}` raises MissingKconfigError and counts as absent. Its set of direct
dependencies is therefore smaller than the lock's (`is_solve_required`, dependencies.py), the
manager re-solves, and only the direct requirements are pinned to the old solution: transitive
registry components float to the newest release. Passes 2 and 3 re-solve again (the lock written
by pass 1 lacks the gated dependencies).

Fix, all project-owned: `tools/ci/build_inside.sh` writes `tools/ci/cm_seed_sdkconfig.json` (80
`$CONFIG` keys the manifests use, values from the final sdkconfig.json) to
`<build>/config/sdkconfig.json` before `idf.py build`. The manager loads that file in every pass
once it exists (3.1.2 tests the string `--use_sdk_json=FALSE`, which is truthy), ESP-IDF's kconfig
step overwrites it, and the firmware never sees it. `tools/ci/check_lock_honoured.sh` fails the
build when the build output contains `solving dependencies`. When a manifest uses a new key or a
value changes, that check fails and `tools/ci/cm_seed.py refresh` regenerates the seed.
Measured before the fix: a reconfigure from the committed lock re-solved three times and wrote
1.2.3. With the seed: no notice, 143 dependencies, lock unchanged.
