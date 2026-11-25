# 01-resolver

Throwaway ESP-IDF project for FND-04: does `espressif/esp-sr` 2.6.1 resolve together with
`espressif/human_face_detect` 0.5.2 for `esp32s31` on the pinned IDF? It is not flashable, not
part of the product build (D-12) and is kept after the spike for the record.

- `main/idf_component.yml`: the pair under test (the only dependencies).
- `run_resolver.sh N [--esp-sr X.Y.Z] [--hfd X.Y.Z]`: clones HEAD, optionally rewrites the
  two version lines in the clone, runs `idf.py set-target esp32s31` and `idf.py reconfigure`
  in the digest-pinned container under `.local/build.lock`, saves the solver log and the
  generated lock under `.local/resolver/`. Uncommitted changes are not in the run.
- `fixtures/`: the scrubbed log and lock of run 1 (`tools/ci/scrub.py --mode serial` for the
  log; the lock needed no change).
- `DECISION.md`: the result.

Not done here: reconfiguring the product tree with the pair added (needs the hash-locked
Python set installed in the container), and the fallback pairs (not needed, the first pair
resolved).
