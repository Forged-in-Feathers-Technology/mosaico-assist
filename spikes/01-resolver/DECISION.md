---
spike: 01-resolver
requirement: FND-04
status: GO
decided: 2026-11-24
reason: esp-sr 2.6.1 + human_face_detect 0.5.2 resolve on IDF 2b10d12 for esp32s31; the product lock gains four entries, none changes
fallback: none
blocking: none
affects_phases: [2, 4]
versions: {idf: 2b10d12, fw: 64544f5, esp-sr: 2.6.1, human_face_detect: 0.5.2, esp-dl: 3.3.15, dl_fft: 0.8.0, esp_new_jpeg: 1.0.2, cjson: 1.7.19~2, component-manager: 3.1.2}
numbers:
  tested_combinations_count: 1
  successful_reconfigure_runs: 2
  resolved_dependencies_count: 7
  first_run_wall_s: 69
  successful_product_reconfigure_runs: 2
  product_lock_components_count: 156
  product_lock_added_count: 4
  product_lock_removed_count: 0
  product_lock_changed_count: 0
reference_only: {}
evidence:
  - fixtures/solver-1.log
  - fixtures/solver-1.dependencies.lock
  - fixtures/product-control-3.excerpt.log
  - fixtures/product-3.excerpt.log
what_would_change_this: a registry change that removes or re-pins esp-sr 2.6.1, esp-dl 3.3.15 or human_face_detect 0.5.2, a bump of the product's own pins that conflicts with esp-dl ~3.3.14, or a from-scratch product solve (not run here) that picks other versions
---

## What was measured

Whether the component manager finds one consistent set of versions for a project that asks
for `espressif/esp-sr 2.6.1` and `espressif/human_face_detect 0.5.2` on target `esp32s31`
with the pinned ESP-IDF (commit 2b10d12, `release/v6.2`). The research predicted that the
two intersect at esp-dl 3.3.14 to 3.3.15 and that esp-sr 2.6.2 (esp-dl pinned to 3.3.13)
would clash with human_face_detect 0.5.2 (esp-dl `~3.3.14`). Only the first half was tried.

## How

A throwaway project (`spikes/01-resolver/`, a `main.c` that prints one line, no board code,
not flashable) whose only manifest entries are the two components. `run_resolver.sh` clones
the committed tree, runs `idf.py set-target esp32s31` and then `idf.py reconfigure` in the
container pinned by digest in UPSTREAM.md, with the registry as the only network use and
no package installed (component manager 3.1.2 is the version `requirements.lock` pins).
Run 1 was done with the script at commit 64544f5; run 2 repeated it with the script as committed in 22f468f
and printed the same resolution and an identical lock. The product `dependencies.lock` was
not touched (`git diff HEAD -- dependencies.lock` is empty).

## Result

`set-target` and `reconfigure` both exited 0. The solver printed (fixtures/solver-1.log):

```
NOTE: Processing 7 dependencies:
NOTE: [1/7] espressif/cjson (1.7.19~2)
NOTE: [2/7] espressif/dl_fft (0.8.0)
NOTE: [3/7] espressif/esp-dl (3.3.15)
NOTE: [4/7] espressif/esp-sr (2.6.1)
NOTE: [5/7] espressif/esp_new_jpeg (1.0.2)
NOTE: [6/7] espressif/human_face_detect (0.5.2)
NOTE: [7/7] idf (6.2.0)
```

The generated lock (fixtures/solver-1.dependencies.lock) agrees: esp-sr 2.6.1 asks for
esp-dl `~3.3.12` and dl_fft `>=0.6.0`, human_face_detect 0.5.2 asks for esp-dl `~3.3.14`,
esp-dl 3.3.15 asks for dl_fft `>=0.8.0`; the solver chose 3.3.15 and 0.8.0. `esp-dsp` was
skipped as an optional dependency of esp-sr that does not apply to this target. The lock
lists `esp32s31` among esp-dl's targets.

Product tree (fixtures/product-control-3.excerpt.log and product-3.excerpt.log, tree 62409d0):
the locked Python set of `requirements.lock` was installed in the container with
`--require-hashes --only-binary :all:` as `build_inside.sh` does (`pip check` clean), then
`idf.py -B build-ci bmgr -c ./boards -b esp_mosaico` and `idf.py -B build-ci reconfigure`,
starting from the committed `dependencies.lock`. The control run (no probe) exited 0 and left
the lock identical: 156 components, 0 added, 0 removed, 0 changed (two earlier control runs with a slightly different recipe agreed).
With the probe component (`components/ma_resolver_probe`, only a manifest naming the pair,
added in the clone after bmgr, no product file edited) reconfigure exited 0 and
`lockdiff.py` against the committed lock printed (condensed here, verbatim in the fixture):

```
components: old 156, new 160, unchanged 156
ADDED (4):  dl_fft 0.8.0, esp-dl 3.3.15, esp-sr 2.6.1, human_face_detect 0.5.2
REMOVED (0):  CHANGED VERSION (0):  OTHER TOP-LEVEL KEYS THAT DIFFER: manifest_hash
```

So yes, the product lock would change, additively: four new entries, no existing component
moved. The product's esp_new_jpeg 1.0.2 and cjson 1.7.19~2 already matched what esp-dl and
esp-sr need. The real tree's `dependencies.lock` was not touched.

Two attempts before that were runner problems, not results: passing the probe as a build
profile (`-DESP_MOSAICO_BUILD_PROFILE=...`) made the board manager extension unavailable
(`bmgr`: "esp_board_manager is missing or failed to load"; `reconfigure`: target fell back to
esp32 and stopped at "mosaico_module_camera does not support target esp32", before any
resolution of the pair). Logs are in `.local/resolver/discarded/`.

What this does not show:

- Only a solve that starts from the committed lock. A from-scratch product solve (lock
  deleted) was not run, so a registry move since the lock was written is not tested.
- Nothing was compiled, linked or run: a resolved set says nothing about code size,
  wake-word models or S31 behaviour (spike 06 and the later phases). The `ui_apps`
  partition is 99.87% full (STATE.md); esp-sr models are not part of this result.
- esp-sr 2.6.2 and human_face_detect 0.5.1 were not tried, because the first pair passed.
  The predicted clash of 2.6.2 with 0.5.2 is still a prediction.

## Decision

GO: use esp-sr 2.6.1 with human_face_detect 0.5.2; keep the esp-sr pin (do not take 2.6.2) in
UPSTREAM.md until the 2.6.2 half has been tried. Untested research fallback if a later bump
breaks the pair: esp-sr 2.6.2 with human_face_detect 0.5.1. Phase 2 adds the components to the
product manifest; its lock change should be the four entries above and nothing else, and
`spikes/01-resolver/lockdiff.py OLD NEW` is the check.
