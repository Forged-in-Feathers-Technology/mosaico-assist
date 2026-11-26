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
| 01-resolver | GO | none | esp-sr 2.6.1 + human_face_detect 0.5.2 resolve on IDF 2b10d12 for esp32s31; the product lock gains four entries, none changes |
| 02-ui-stack | GO-WITH-FALLBACK | native ma_* LVGL screens through the existing presenter with GSP enabled | neither GSP-off variant compiles from the pinned tree; keep GSP on and draw our own LVGL screens through the existing presenter (the fallback is not built yet) |
| 03-ha-payloads | GO | none | Design B is the router: worst of 60 runs 420 ms against 2.5 s, A speech cancel unproven; the helper action payload is captured, with 2 whole runs per cell |
| 04-mcp | GO-WITH-FALLBACK | own JSON-RPC client over esp_http_client behind ha_list_tools and ha_call_tool (the measured path); REST backend only if that client later fails | device did initialize, tools/list and both helper calls over HTTP via esp_http_client; the mcp-c-sdk manager never sent (engine instance unset); HTTPS not run |
| 05-wyoming | GO | none | HA discovered the device across subnets, made the Assist satellite entity and kept the link; the wizard connectivity test failed, cause open |
| 06-wakeword | NO-GO | push-to-talk on the AI button behind the wake-source interface (D-03) | three load routes on the board (path, packed with two models, packed with one) and none starts WakeNet under the fixed layout, so v1 uses push-to-talk |
| 07-web-flasher | GO-WITH-FALLBACK | esptool command plus Iris system-update instructions | flash works and Vibe Mode survives, but the post-flash reset hung the page and the board needed a manual power cycle |
| baseline | GO | none | both builds boot, Vibe Mode is entered and left by software, the RAM baseline is printed by the device twice (92 KB free, 31.7 KB largest block) |
