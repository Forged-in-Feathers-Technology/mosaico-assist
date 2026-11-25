# 01-resolver

Throwaway ESP-IDF project for FND-04: does `espressif/esp-sr` 2.6.1 resolve together with
`espressif/human_face_detect` 0.5.2 for `esp32s31` on the pinned IDF, alone and in the product
tree? It is not flashable, not part of the product build (D-12) and is kept after the spike for
the record. Result: `DECISION.md` (GO).

- `main/idf_component.yml`: the pair under test (the only dependencies of the throwaway project).
- `run_resolver.sh`: runs in the digest-pinned container under `.local/build.lock`, from a clone
  of HEAD (uncommitted changes are not in the run), and saves logs and locks under
  `.local/resolver/`.
  - `run_resolver.sh N [--esp-sr X.Y.Z] [--hfd X.Y.Z]`: `idf.py set-target esp32s31` and
    `idf.py reconfigure` of the throwaway project. Installs no package.
  - `run_resolver.sh N --product --control`: product tree, no probe. Installs the hash-locked
    `requirements.lock` inside the container (as `build_inside.sh` does), then `idf.py bmgr` and
    `idf.py reconfigure`, and compares the resulting `dependencies.lock` with the committed one.
  - `run_resolver.sh N --product`: the same with `product_probe/` copied to
    `components/ma_resolver_probe` of the clone after bmgr. No product file is edited and the
    real tree's `dependencies.lock` is never written.
- `product_probe/`: a component with no sources whose manifest names the pair.
- `lockdiff.py OLD NEW`: added, removed and changed component versions between two locks
  (exit 1 when they differ).
- `fixtures/`: scrubbed evidence. `solver-1.*`: full log and lock of the throwaway run
  (`scrub.py --mode serial`). `product-control-3.excerpt.log` and `product-3.excerpt.log`: the
  lines of the product runs that matter (headers, `RESOLVER_EXIT`, solver `NOTE: Processing`,
  `Updating lock` and `[i/n]` lines, the lockdiff block), taken with
  `grep -E '^== |^RESOLVER_EXIT|^NOTE: (Processing|Updating lock|Manifest files|Dependencies lock|\[[0-9]+/[0-9]+\] )|^components:|^ADDED|^REMOVED|^CHANGED|^OTHER|^  [+~-] |lock written|Successfully installed|No broken requirements|IDF_TARGET|Building ESP-IDF components for target'`
  and then scrubbed. The product lock itself (2,400 lines) is not stored; the lockdiff block is
  the record.

Not done: a product solve that starts without the committed lock, and the fallback pairs (esp-sr
2.6.2, human_face_detect 0.5.1): the first pair resolved, so the plan did not call for them.

A build profile (`-DESP_MOSAICO_BUILD_PROFILE=...`) is the product's own hook for extra
components, but passing any `-D` flag to `idf.py` made the board manager extension unavailable in
this container, so the probe is added as a component directory instead (see `DECISION.md`).
