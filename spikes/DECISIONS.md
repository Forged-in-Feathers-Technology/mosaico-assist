# Spike decisions

One decision record per spike, and this index. Phase 1 uses it to decide what Phase 2
builds on (D-12, D-16). `python3 tools/ci/check_decisions.py` checks it.

## Layout rules

- Each spike lives in `spikes/<id>/` (`01-resolver` ... `07-web-flasher`, `baseline`) as a
  standalone app or host script. Spikes are kept after they conclude, and the product build
  never includes them (D-12).
- One record per spike: `spikes/<id>/DECISION.md`, front matter in the form of
  `spikes/_decision_template.md`. `status` is GO, NO-GO or GO-WITH-FALLBACK; anything but GO
  names a fallback. A NO-GO whose `blocking` is `boot-failure` or `vibe-mode-lost` stops the
  phase (D-16).
- `numbers` holds measured values from this board and this Home Assistant, with the unit in
  the key (`boot_time_ms`, `int_free_bytes`). Vendor-published or estimated figures go under
  `reference_only` and never inside `numbers`.
- Evidence is tracked and scrubbed: run every capture through `tools/ci/scrub.py` before it
  is written, then `scrub.py --check FILE`. `.planning/` and `.local/` are not evidence.
- The index rows below are sorted by spike id. A spike plan never edits this file: a row says
  `pending` until `python3 tools/ci/check_decisions.py --write-index` regenerates every row
  from the records at the end of the phase. Do not put a pipe character in a reason.
- `--allow-pending` accepts pending rows while spikes are still running; the strict check
  (no flag) is the phase gate and fails while any row is pending.

## Index

| spike | status | fallback | reason |
| --- | --- | --- | --- |
| 01-resolver | pending | none | not yet decided |
| 02-ui-stack | pending | none | not yet decided |
| 03-ha-payloads | pending | none | not yet decided |
| 04-mcp | pending | none | not yet decided |
| 05-wyoming | pending | none | not yet decided |
| 06-wakeword | pending | none | not yet decided |
| 07-web-flasher | pending | none | not yet decided |
| baseline | pending | none | not yet decided |
