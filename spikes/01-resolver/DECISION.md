---
spike: 01-resolver
requirement: FND-04
status: GO
decided: 2026-11-24
reason: esp-sr 2.6.1 with human_face_detect 0.5.2 resolves on the pinned IDF for esp32s31 (esp-dl 3.3.15, dl_fft 0.8.0), reconfigure exit 0 twice
fallback: none
blocking: none
affects_phases: [2, 4]
versions: {idf: 2b10d12, fw: 4153f08, esp-sr: 2.6.1, human_face_detect: 0.5.2, esp-dl: 3.3.15, dl_fft: 0.8.0, esp_new_jpeg: 1.0.2, cjson: 1.7.19~2, component-manager: 3.1.2}
numbers:
  tested_combinations_count: 1
  successful_reconfigure_runs: 2
  resolved_dependencies_count: 7
  first_run_wall_s: 69
reference_only: {}
evidence:
  - fixtures/solver-1.log
  - fixtures/solver-1.dependencies.lock
what_would_change_this: a registry change that removes or re-pins esp-sr 2.6.1, esp-dl 3.3.15 or human_face_detect 0.5.2, or a reconfigure of the product tree that conflicts with its locked set (not measured here)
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
Run 1 was done with the script at commit 4153f08; run 2 repeated it with the script as committed in 7036f19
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

What this does not show:

- The product tree was not reconfigured with the pair added. That run needs the
  hash-locked Python set of `requirements.lock` in the container (the board-manager step
  imports it) and this run installed no packages. A first attempt without it stopped at
  `idf.py bmgr` ("No such option -c"), before any resolution. From the committed product
  lock alone: it holds none of esp-sr, esp-dl, dl_fft or human_face_detect, and holds
  esp_new_jpeg 1.0.2 and cjson 1.7.19~2, the same versions the spike resolved, so growth by
  those four entries is expected, but expected is not measured.
- Nothing was compiled, linked or run: a resolved set says nothing about code size,
  wake-word models or S31 behaviour (spikes 06 and the later phases).
- esp-sr 2.6.2 and human_face_detect 0.5.1 were not tried, because the first pair passed.
  The predicted clash of 2.6.2 with 0.5.2 is still a prediction.

## Decision

GO: use esp-sr 2.6.1 with human_face_detect 0.5.2; keep the pin (do not take 2.6.2) in
UPSTREAM.md until the 2.6.2 half has been tried. Untested research fallback if a later bump
breaks the pair: esp-sr 2.6.2 with human_face_detect 0.5.1. Before Phase 2 adds the
components to the product manifest, run the product-tree reconfigure that this spike could
not do and compare the lock.
