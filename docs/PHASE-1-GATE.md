# Phase 1 gate: foundation and de-risking spikes

**Status: FINAL (plan 01-18, Task 3), 2026-11-26.** The user's answers are recorded below: the Home Assistant token is kept
(deliberate deviation), the Espressif question is not yet asked, and the phase pull request was merged. Phase 2 planning
reads this file.

**Verdict: PROCEED-WITH-FALLBACKS.** `phase-blocked: no` (see "Blocking check").

Fallbacks Phase 2 and later inherit (each is detailed in "Spike verdicts"):

1. UI: native `ma_*` LVGL screens through the existing presenter with GSP enabled (spike 02).
2. Wake word: push-to-talk on the AI button behind the wake-source interface; v1 has no wake word (spike 06, D-03).
3. HA tools: an own JSON-RPC client over `esp_http_client` behind `ha_list_tools` and `ha_call_tool`; REST only if that client later fails (spike 04).
4. Flashing: an esptool command plus Iris system-update instructions, because the browser flasher needs a manual power cycle (spike 07).

Measured numbers are from this board and this Home Assistant only. Evidence paths are tracked in git.
Nothing here names a network, address, device identifier or token.

## Blocking check (D-16)

| check | result |
| --- | --- |
| a boot failure recorded in any spike | none in a product build. One spike build (the packed single-model wake bench, `afe_create_hang_boots_count: 3`) reset on every boot and fell back to Vibe Mode with `crash_count` 0; every product build booted (`spikes/baseline/DECISION.md`, `spikes/06-wakeword/DECISION.md`) |
| Vibe Mode lost | no. Entered by software and by the AI button after the browser flash, version 0.4.1, partition table hash unchanged (`docs/evidence/vibe-mode/README.md`) |
| any record with `blocking` other than `none` | none (`python3 tools/ci/check_decisions.py` strict: 8 records, 0 pending; CI runs the strict check from the gate-fixes change on) |
| **phase-blocked** | **no** |

## Spike verdicts (from `spikes/DECISIONS.md`)

| spike | status | fallback | what Phase 2 and later inherit |
| --- | --- | --- | --- |
| 01-resolver | GO | none | esp-sr 2.6.1 and human_face_detect 0.5.2 resolve on the pinned IDF; the product lock gains four entries, none changes (`spikes/01-resolver/DECISION.md`) |
| 02-ui-stack | GO-WITH-FALLBACK | native `ma_*` LVGL screens through the existing presenter, GSP stays enabled | GSP-off does not compile from the pinned tree in either variant; the fallback is not built or booted |
| 03-ha-payloads | GO | none | Design B (speech to text, `conversation/process`, then speech) is the router; worst of 60 runs 420 ms against the 2.5 s limit; a miss arrives as `no_intent_match`, `no_valid_targets` or `failed_to_handle` |
| 04-mcp | GO-WITH-FALLBACK | own JSON-RPC client over `esp_http_client` behind `ha_list_tools` and `ha_call_tool`; REST only if that client later fails | initialize, tools/list and both helper calls worked over plain HTTP; the mcp-c-sdk manager never sent a request (engine instance unset), so the SDK is untested; HTTPS not run; timings are from one raw-HTTP run (`raw_http_runs_count: 1`) |
| 05-wyoming | GO | none | Home Assistant discovered the device across subnets, created the Assist satellite entity and kept the link; the wizard connectivity test failed, cause open |
| 06-wakeword | NO-GO | push-to-talk on the AI button behind the wake-source interface (D-03) | no load route started WakeNet under the fixed layout; v1 has no wake word |
| 07-web-flasher | GO-WITH-FALLBACK | esptool command plus Iris system-update instructions | flash works and Vibe Mode survives, but the page hung after the reset and the board needed one manual power cycle |
| baseline | GO | none | both builds boot; Vibe Mode entered and left by software; 92,207 bytes internal free and a 31,744-byte largest block at `healthy` |

## Requirements FND-01 to FND-06

| id | status | evidence | reason |
| --- | --- | --- | --- |
| FND-01 | met | `UPSTREAM.md`, `tools/ci/check_fork.py`, `components/ma_memprobe/` | the fork is a merge of the pinned upstream commit; 10 pins recorded and `check_fork.py` exits 0; project code lives in `ma_*` (one component, `ma_memprobe`) plus single inserted lines in `main/main.c` and `main/CMakeLists.txt`, listed in `UPSTREAM.md` |
| FND-02 | met, with a stronger lock guarantee than first claimed | `docs/evidence/build/README.md` ("The lock was never honoured"), `docs/evidence/build/reproducibility.json`, `docs/evidence/ci/README.md`, `dependencies.lock`, `tools/ci/check_lock_honoured.sh`, `tools/ci/cm_seed.py` | two fresh-clone builds in the pinned container give an equal lock, sdkconfig, partition table and offsets; CI built the pinned IDF commit green on pull request #2 and on pull request #3 (final run below). Plan 01-18 found that the build had never honoured `dependencies.lock` (the component manager's first pass has no sdkconfig, so gated dependencies counted as absent and the manager re-solved; one transitive release had floated). The seeded first pass fixes it and `check_lock_honoured.sh` now fails any build that prints "solving dependencies", so the committed lock is a real constraint. Open: the CI `system` image differs from the local one and was not compared; the app and bootloader differ by time stamps |
| FND-03 | met | `docs/evidence/baseline/README.md`, `docs/evidence/vibe-mode/README.md`, `spikes/baseline/DECISION.md` | the flashed build boots on the board, the partition table hash is unchanged, and Vibe Mode 0.4.1 is entered by software and by the AI button after the browser flash |
| FND-04 | met | `spikes/DECISIONS.md` and the seven `DECISION.md` records | a go/no-go with measured numbers exists for every named item: WakeNet and its load path (NO-GO), MCP (GO-WITH-FALLBACK), payloads and Design A against B (GO, B), Wyoming (GO), web flasher (GO-WITH-FALLBACK), LVGL against GSP (GO-WITH-FALLBACK), resolver (GO). The requirement asks for the decisions, not for every route to be GO. Gaps are listed under "What was not measured" |
| FND-05 | met | `docs/evidence/baseline/boot.mamem.txt`, `docs/evidence/baseline/boot.capture2.mamem.txt`, `spikes/baseline/DECISION.md` | the device prints the internal-RAM baseline (free and largest block, DMA and PSRAM) at boot and at each subsystem mark, read twice |
| FND-06 | met, with an owner-accepted deviation | `.github/workflows/ci.yml`, `.gitleaks.toml`, `LICENSES.md`, `docs/evidence/ci/README.md` | gitleaks runs over history and tree in every CI run that reaches its step (0 findings; it was skipped in runs that failed earlier, see `docs/evidence/ci/README.md`) and its planted-secret self-test passes; `LICENSES.md` lists all 156 locked components and the wake models, `check_licenses.py` exits 0. The deviation is success criterion 5 below. 18 rows say UNKNOWN and the Espressif question is still not asked |

## Final CI runs

| ref | run | result |
| --- | --- | --- |
| pull request #3, head `f1b1f76` (the whole phase branch, including the lock fix) | https://github.com/Forged-in-Feathers-Technology/mosaico-assist/actions/runs/45835492995 | success (Gates and Pinned build) |
| `main` after the merge commit `65e6493` | https://github.com/Forged-in-Feathers-Technology/mosaico-assist/actions/runs/45837841212 | success (Gates and Pinned build) |

Earlier on the same branch, run 45829637618 on `fd2659c` failed only at `check_lock_unchanged`; that failure exposed the lock
problem fixed in `f1b1f76`. Pull request #3 was merged by the orchestrator with a merge commit, on the user's instruction to merge once it
was reviewed and CI was green. This closing change was its own pull request (#4, branch `phase-01-close`, CI run 45840549678 success); the orchestrator merged it as merge commit `239db32` on the same instruction.

## Roadmap success criteria

| # | status | evidence | reason |
| --- | --- | --- | --- |
| 1 | met | `docs/evidence/build/README.md`, `docs/evidence/ci/README.md`, `UPSTREAM.md` | a fresh clone builds in the pinned container at the recorded IDF commit with the SPI2 patch and the committed lock; CI proves it; `UPSTREAM.md` lists esp-claw, BSP, utils and IDF |
| 2 | met | `docs/evidence/baseline/README.md`, `docs/evidence/vibe-mode/README.md` | boots on the board, prints the RAM baseline, Vibe Mode still enterable |
| 3 | not met as worded | `spikes/06-wakeword/DECISION.md`, `spikes/06-wakeword/README.md` | the human bench with the spoken wake word was not run because WakeNet never started: path, packed with two models and packed with one all failed under the fixed layout. No wake event, CPU cost of detection or false-accept number exists. Recorded and met: the load-by-path answer, the resolver result, and a NO-GO ending with the named fallback (push-to-talk) |
| 4 | met, with gaps | the `DECISION.md` records of 02, 03, 04, 05, 07 | each item has a recorded go/no-go with captured payloads or numbers. Gaps: MCP over HTTPS and through the SDK; a timer with a satellite `device_id`; the LVGL fallback is not built; the web flasher needs a manual power cycle |
| 5 | not met as worded, accepted by the owner | `docs/evidence/ci/README.md` (Run 2), `LICENSES.md` | the planted token was rejected by the Gates job but at the evidence scrub step, so gitleaks did not run on the planted commit; the owner accepted this on 2026-11-25 and no second planted push was made. The licence inventory exists with UNKNOWN rows named |

## What was not measured

- HTTPS legs (spikes 03 and 04, TLS cost in internal RAM): not run, by the user's choice; no HTTPS address is configured.
- The mcp-c-sdk manager path: untested (engine instance never set). The measured path is the raw HTTP client.
- The human wake-word bench (plan 01-16) and any detection number.
- A timer with a satellite `device_id`, an LLM conversation agent, and Home Assistant's own debug log for the Wyoming wizard failure.
- The LVGL-without-GSP route end to end: nothing compiled, so no size, boot time or RAM number exists for it.
- The browser guard `guard.js` in a browser, and the total browser flash time.

## Conflicts for Phase 2 planning

1. **GSP-off assumption.** The roadmap and `STACK.md` assume `CONFIG_APP_CLAW_MOSAIC_GSP_ENABLE=n`. That does not build (spike 02). Phase 2 plans for GSP enabled and native `ma_*` LVGL screens, and must decide whether `mosaic_ui_start()` can be skipped with GSP compiled in.
2. **Wake word.** No wake engine runs under the fixed layout and the SYSTEM image has 86,016 bytes free against 523,104 and 803,280 bytes of model data. The wake-word requirements of Phase 2 become push-to-talk behind a wake-source interface. A wake engine returns only with a flash layout that has a `model` partition, which the retained layout does not allow.
3. **SYSTEM image space.** 86,016 bytes free; the 1.18 MB font alone does not free enough for either model.
4. **Internal RAM.** 92,207 bytes free at `healthy` and a largest block of 31,744 bytes. The UI start alone takes 35,844 bytes and 32,768 bytes of the largest block. TLS state is not yet costed.
5. **MCP client.** Phase 3 builds its own JSON-RPC client; the SDK manager must be re-tested before it is used.
6. **Router.** Design B; only `no_intent_match` hands off to the fallback brain, while `no_valid_targets` and `failed_to_handle` are spoken as Home Assistant wrote them (superseded by Phase 3 D-01; the spike 03 reading handed off on all three, and the spike `DECISION.md` is left as captured). Phase 3 D-01 was amended on 2026-11-29: `no_valid_targets` also hands off, and is spoken as written only when no brain can answer. Home Assistant also matches loosely, so error codes alone miss some matches.

## Open questions from 01-RESEARCH.md

| # | answer |
| --- | --- |
| 1 | Answered: Vibe Mode 0.4.1 and layout `mosaico-retained-test-2m-v2` (`docs/evidence/board/README.md`, `docs/evidence/vibe-mode/README.md`). |
| 2 | Answered: gitleaks 8.30.1 over the merged history and tree found 0 findings; no baseline file was needed (`docs/evidence/ci/README.md`). |
| 3 | Open. No HTTPS address is configured and no TLS session was made. Owner: the user; Phase 3 (RTR-05), before the first HTTPS leg. |
| 4 | Answered: yes. The container holds IDF `2b10d12` and component manager 3.1.2, proved locally and in CI (`docs/evidence/build/README.md`). |
| 5 | Answered: the helper was not exposed at first, then the user exposed it and the action payload was captured. The preferred pipeline uses Home Assistant Cloud for speech to text and text to speech and the built-in conversation agent; `prefer_local_intents` is off (`spikes/03-ha-payloads/DECISION.md`). |
| 6 | Answered: `package_irisfw.py` stops with a KeyError without a `ui_apps` entry, but with GSP off a `ui_apps` image is still produced, byte-identical to the product's; the vendor stage refuses 0 bytes and accepts 4,096 bytes (host only). Moot while GSP stays on (`spikes/02-ui-stack/DECISION.md`). |
| 7 | Answered: yes. A miss arrives as `no_intent_match`, `no_valid_targets` or `failed_to_handle`; `no_intent_match` and (since the 2026-11-29 D-01 amendment) `no_valid_targets` hand off, and `failed_to_handle` is spoken as Home Assistant wrote it (superseded by Phase 3 D-01; the spike 03 reading handed off on all three, see `spikes/03-ha-payloads/DECISION.md`, left as captured). |
| 8 | Open. The user said on 2026-11-26 that Espressif has not been asked yet; `LICENSES.md` says "not asked as of 2026-11-26". Espressif's stated aim for the Mosaico is broad developer access, a reason to expect a yes, not an answer. Owner: the user; must be settled before any public binary (Phase 5). |

## Assumptions A1 to A17

| # | status | note |
| --- | --- | --- |
| A1 | confirmed | container holds the pinned IDF commit (local and CI) |
| A2 | confirmed | ROM mode enumerates as `303a:0020` (`docs/evidence/board/README.md`) |
| A3 | untested | the vendor CLI path was used for installs; the esptool auto-download reset was not tried on the user's firmware |
| A4 | refuted | the path loader fills names only; WakeNet found no model data (spike 06) |
| A5 | untested | the container was used, host install not tried |
| A6 | confirmed with a caveat | ESP Web Tools detected the S31 and wrote three parts; the end of the flow hung (spike 07) |
| A7 | refuted in part | the web manifest must be parts-only (`main_app`, `ui_apps`, `system`); bootloader, table and otadata stay out (spike 07) |
| A8 | untested | the SDK never sent a request; the raw client formed the URL itself |
| A9 | untested, partly contradicted | not fetching the speech URL gives no audio but Home Assistant still makes the speech; the cancel was not sent (spike 03) |
| A10 | refuted | GSP-off does not compile, with or without the vendor system UI (spike 02) |
| A11 | refuted | 86,016 bytes free against 1.3 MB of models (spike 06) |
| A12 | confirmed | `describe` answered with `installed: true` was enough for discovery and the entity (spike 05) |
| A13 | confirmed for a synthetic token | gitleaks found a planted JWT-shaped value in its self-test in every run that reached that step; no real token was planted |
| A14 | untested | `ma_memprobe` uses explicit calls from `main.c`, not `ESP_SYSTEM_INIT_FN` |
| A15 | confirmed so far | about 45 of 2000 free-plan minutes used by run 5 (`docs/evidence/ci/README.md`) |
| A16 | confirmed | the whole dump took about 10.5 minutes (`docs/evidence/board/README.md`) |
| A17 | untested | no timer with a satellite `device_id` was run |

## Corrections found in planning, and where they were handled

| correction | handled in |
| --- | --- |
| `project_identity.cmake` does not exist at the utils pin | `UPSTREAM.md` "Facts found while planning": nothing to patch at the pin |
| a single `esptool read-mac` that opens and closes the port can make an S31 leave ROM mode | `tools/board/session.py` opens the port once per session; the dump ended in ROM mode and the board left it on its own (`docs/evidence/board/README.md`) |
| the update bundle carries a partition table | the guard accepts the bundle only when its table hash equals the dump's and the live one (`docs/evidence/baseline/README.md`) |
| GSP off is not a config flip (C5), pin and bump corrections C2, C3, C6 | `UPSTREAM.md` "Do not bump" and "Local edits"; spike 02 |
| the committed `dependencies.lock` was assumed to constrain the build, but every build re-solved (first component-manager pass has no sdkconfig; the string `FALSE` is truthy for `use_sdk_json`) | `docs/evidence/build/README.md` "The lock was never honoured"; `tools/ci/cm_seed.py`, `tools/ci/cm_seed_sdkconfig.json`, `tools/ci/check_lock_honoured.sh`, wired into `tools/ci/build_inside.sh` |

## Home Assistant bench and token (D-08): deliberate deviation from the plan

Plan 01-18 (checkpoint C9) called for revoking the long-lived token of the spike user at phase end, proving
the revocation by a failed authentication, and removing the test objects and the local environment file.
**That did not happen and is not claimed.**

- Advice given: rotate or revoke now, because the token crossed the LAN unencrypted once (provisioning of
  spike 04, plain HTTP, accepted in D-07 and T-01-43) and travels in plaintext on every request while the
  Home Assistant address is HTTP.
- Decision of the user, 2026-11-26, verbatim: "keep as is, will rotate on a timed basis" (recorded in the
  local approvals file of plan 01-04).
- Kept for ongoing development: the spike user and its token, the test helper, the MCP Server integration and
  the local environment file (untracked and ignored by git; no token text is in any tracked file).
- Consequences: no revocation proof exists and none was run; the plan's must-have truth on revocation is not
  met for Phase 1. The token stays valid until the user rotates it, so the plaintext exposure above is an
  accepted, open risk, not a closed one. It must be rotated before any public release, and Phase 2 planning should treat the bench credentials as live.

## Items closed and items still open at the end of the phase

- Home Assistant credentials: kept by the user's decision (see the deviation above); nothing was revoked or deleted. No revocation line
  exists because no revocation was made. The plan's verification that the local environment file is absent does not apply.
- Espressif redistribution answer: not asked yet (user, 2026-11-26); `LICENSES.md` already says "not asked as of 2026-11-26" and was not changed.
  Open, owner: the user, before any public binary (Phase 5).
- Final CI: recorded above.
- Merge of the phase pull request: done with a merge commit (`65e6493`), after review and green CI, per the user's instruction.
- Repository visibility: PRIVATE, unchanged.
