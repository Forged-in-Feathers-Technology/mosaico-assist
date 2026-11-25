---
spike: <NN-slug, the directory name>
requirement: <FND-04>
status: <GO | NO-GO | GO-WITH-FALLBACK>
decided: <YYYY-MM-DD>
reason: <one line, no pipe character: what was decided and why>
fallback: <named fallback; required unless status is GO, then write none>
blocking: none
affects_phases: [2]
versions: {idf: <commit>, esp-sr: <x.y.z>, ha: <version>, fw: <commit>}
numbers:
  <what_was_measured>_ms: <a number measured on this board or this Home Assistant>
reference_only: {}
evidence:
  - <fixtures/scrubbed-file.jsonl>
what_would_change_this: <the observation that would reverse this decision>
---

<!--
Copy this file to spikes/<id>/DECISION.md and replace every <placeholder>; the checker
rejects a record that still has one. One screen: at most 100 lines below the front matter.

Keys
  status          GO, NO-GO or GO-WITH-FALLBACK
  fallback        named fallback (REST backend, push-to-talk, drop Wyoming ...). Required when
                  status is not GO. A NO-GO with no fallback is only accepted when blocking is
                  boot-failure or vibe-mode-lost, and that stops the phase (D-16).
  blocking        none, boot-failure or vibe-mode-lost
  numbers         only values measured here, on this board and this Home Assistant. The unit is
                  the last part of the key: _ms _us _s _pct _bytes _kb _mb _count _hz _db _mv
                  _ma _mw _c _lines _runs ... Strings (versions, names) go in versions.
  reference_only  vendor-published or estimated figures. Never inside numbers.
  evidence        tracked, scrubbed files, relative to this directory or the repository root.
                  Every capture goes through tools/ci/scrub.py first; images are reviewed by
                  hand. .planning/ and .local/ are not evidence.
  reason          shown in spikes/DECISIONS.md; do not edit that file, the phase gate
                  regenerates it with check_decisions.py --write-index.
-->

## What was measured

## How

## Result

## Decision
