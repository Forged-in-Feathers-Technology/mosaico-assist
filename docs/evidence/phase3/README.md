# Phase 3: hardware checkpoint results (plan 03-13)

Status: board session run by the user on 2026-11-29. SC1 to SC6 passed by the user's report and
the analysers (SC6 on the third candidate, see below). Each row below says pass, fail with what
was seen, or not run with why. A failed or unmeasured item is recorded as such, never rewritten.

No device identifier, address, URL, entity name, pipeline name, key or token is recorded in this
directory. Raw logs stay in the untracked local directory. Only one board log was saved (the leg B
boot, followed twice); legs A and C to L were reported by the user without a saved log, so their
numbers are "not measured".

## Release candidate

First candidate: bundle `p3-13-rc`, built from commit `3a8e9bb` in the digest-pinned container
(5,898,386 bytes, sha256 starts `2ac5757966698f0c`). Results of the gate run on that commit:
`tools/ci` unittest discover 932 tests OK, `tools/board` 253 OK, the spike guard suites OK,
`check_fork.py`, `check_no_secrets.sh`, `check_licenses.py`, `check_decisions.py --allow-pending`,
`check_token_callers.py` and `check_scrub.py` exit 0, `check_sdkconfig_safe.py` PASS (9 symbols
off, 3 required on), `check_lock_unchanged.sh` OK and `guard.py check-manifest` accepted the
bundle. This candidate FAILED leg B (see SC1).

Second candidate, the one the remaining legs ran on: rebuilt from commit `7eecdcb` (router hands
`no_valid_targets` to the fallback brain, D-01 amended by the user), 5,898,552 bytes, sha256
starts `479163427bf77efb`. `check_sdkconfig_safe.py` PASS and `guard.py check-manifest` accepted
the bundle before the user installed it.

Third candidate: rebuilt from commit `a6d5a07` (the code review fixes WR-01 to WR-04 and the brain
hint text), 5,899,052 bytes, sha256 starts `8047b03aa59ca5cf`, `check_sdkconfig_safe.py` PASS and
`guard.py check-manifest` accepted. On it the user re-checked SC1 (owl fact, Agent badge), the
blocked lock (A2: refused with the blocked line, lock unchanged) and web chat (answers), all pass,
and ran leg I (SC6). Agent turns on the re-check: brain_ms 3,279 and 9,111 (one tool call), both
under the 15 s limit. The HA AI brain was again not run (the brain stayed ESP-Claw).

## Files this page links

| file | content |
| --- | --- |
| `voice/malat.txt` | `parse_malat.py` table of the leg B boot, with the brain and brain_end fields |
| `agent/maagent.txt` | MAAGENT lines (brain, outcome, brain_ms, tool counts), MAFPS while thinking, MAMEM; MATOOL and MAFACE not measured |
| `privacy/mapriv.txt` | the MAPRIV line of the leg I idle boot, the `--check-privacy` result (PASS, rc=0) and the analyser verdict, plus the earlier INCOMPLETE attempt |
| `privacy/egress.json` | the `check_no_audio_egress.py --require-ha-flow` report of the leg I capture (verdict PASS, 926 s); addresses are classed, not listed |

## Commands that produce the evidence

```
L="$(python3 tools/common/local_paths.py)"
python3 tools/ci/scrub.py --mode serial "$L/p3-13/NAME.log" "$L/p3-13/NAME.scrubbed.log"
python3 tools/ci/scrub.py --check "$L/p3-13/NAME.scrubbed.log"
python3 tools/ci/parse_malat.py "$L/p3-13/legB.scrubbed.log" > docs/evidence/phase3/voice/malat.txt
python3 tools/ci/parse_malat.py --check-privacy "$L/p3-13/idle.scrubbed.log"; echo "rc=$?"
python3 tools/ci/check_no_audio_egress.py --device-ip <device address> --require-ha-flow \
    --json-out "$L/p3-13/egress.json" "$L/p3-13/idle.pcap"
python3 tools/ci/scrub.py --check "$L/p3-13/egress.json"
python3 tools/ci/check_scrub.py
```

## Success criteria

| id | result |
| --- | --- |
| SC1 agent answers in HA's voice (RTR-02, RTR-03, RTR-06, D-05) | pass on the second candidate. First run FAILED on the `3a8e9bb` candidate: HA answered the SC1 phrase with `no_valid_targets` ("not aware of any device called ..."), the HA badge showed and the agent never ran, because D-01 handed off only on `no_intent_match`. The user amended D-01 (`no_valid_targets` also hands off; HA's sentence is spoken when no brain can answer; `failed_to_handle` stays spoken). Re-run on the `7eecdcb` candidate: violet eyes, Agent badge, an owl fact in the HA voice, no "Sorry, I didn't understand", no stage notice. The HA AI agent half was not run (no HA AI conversation agent set up) |
| SC2 HA refusals spoken as written, silence handled, golden suite green (RTR-01, D-01) | pass (user report, leg C, against the amended D-01: `failed_to_handle` spoken as HA wrote it with the HA badge; silence gave the nothing-heard line). The host golden suite was updated with the amendment in `7eecdcb` and passes locally (`tools/ci` unittest discover, 935 tests OK, 2026-11-29); it has not run in CI yet because the branch is not pushed |
| SC3 brain choice and its two error lines (RTR-04, D-02, D-09) | pass for the ESP-Claw brain and both error lines (user report, legs B and D). The HA AI brain was not run (no HA AI conversation agent) |
| SC4 home tools with a blocked call (RTR-05, UI-03, D-08, D-13) | pass (user report, legs E and A2: the agent read the lock and switched the light with tool lines shown; the blocked lock call was refused and the lock did not change) |
| SC5 safe defaults and documented HA set-up (SAFE-01 to SAFE-04) | pass (`check_sdkconfig_safe.py` PASS on both candidates; leg A: the four switches off and brain Automatic on the web page, Test connection succeeded with the documented HA set-up) |
| SC6 network egress proof with the HA flow present (Phase 2 SC3 carried, VOX-02) | pass on the third candidate (`a6d5a07`): analyser verdict PASS over 926 s with the HA WebSocket flow present, 0 audio-shaped flows, 0 binary WebSocket frames; `--check-privacy` PASS (rc=0, 300 s idle, 0 presses, 0 frames sent). A first attempt without a Reset was INCOMPLETE (`no-ha-ws-flow`, presses counted) and is kept in `privacy/mapriv.txt` |

## Requirements

| id | result |
| --- | --- |
| RTR-01 router is a host-tested function; routes only on structured no_intent_match or no_valid_targets (D-01 amended) | pass (host golden suite passes locally with the amendment; on the board the `no_valid_targets` SC1 request reached the agent after the amendment, and failed before it) |
| RTR-02 "Sorry, I didn't understand" never spoken on a fall-through | pass (leg B re-run) |
| RTR-03 transcript goes to the agent, reply spoken in the HA voice | pass (leg B re-run; MALAT brain=agent, first audio 4,676 ms after end of speech) |
| RTR-04 user chooses the fallback brain | pass for ESP-Claw and Off (legs B, D); the HA AI choice was not run (no HA AI agent) |
| RTR-05 agent reads and controls HA through cap_ha_tools | pass (user report, leg E) |
| RTR-06 stage notices are not spoken | pass (leg B re-run) |
| SAFE-01 IM channels off by default | pass (resolved sdkconfig check PASS on the candidate) |
| SAFE-02 locks, alarm panels, covers and scripts need an opt-in | pass (A2 and leg E: blocked lock call refused, lock unchanged, switches off) |
| SAFE-03 documented non-admin user and Assist-only endpoint | pass (leg A: Test connection succeeded with the set-up of `docs/AGENT.md`) |
| SAFE-04 camera frames never leave the device; vision compiled out | pass for the compile-out (resolved sdkconfig check PASS); the network leg is SC6, pass |
| UI-03 screen shows who answered and the tool calls | pass (user report, legs B, C and E: Agent and HA badges, tool lines and the blocked line) |

## Backstops

| backstop | result |
| --- | --- |
| SC4 screen: Agent badge, one tool line per call, two-line response, all inside y 456, no overlap | pass (user report, legs E and K) |
| a non-ASCII entity name shows only 0x20 to 0x7E characters, never a missing-glyph box | pass (user report, leg K) |
| nothing drawn below y 456 in layouts H and A for any tool count | pass (user report, leg K: nothing cut below the caption area) |
| face holds at least 30 fps while the agent is thinking (MAFPS, measured number) | measured 43.8 fps (frames / animation time, the Phase 2 metric; 29.5 fps over the whole 10 s window) in the one window that holds the leg B thinking span; that window also holds the end of listening. Whole boot: median 21.6, minimum 12.5, maximum 56.4 fps. One turn only; see `agent/maagent.txt` |
| a TLS cap_ha_tools call fits the claw core task stack (MATOOL stack_hw before and after; tool.pre to tool.post internal delta) | not measured: the only logged turn made no tool call, and leg E ran without a saved log, so no MATOOL line exists. Leg E's tool calls completed without a crash (user report) |
| the agent sees ha_call_tool on a device that already had a stored capability list (A15) | pass (leg A: cap_ha_tools was already ticked on the upgraded device, and the SC4 tool calls ran) |

## Timing, follow-up, drain and recovery

| item | result |
| --- | --- |
| D-04 brain_ms of every SC1 and SC4 turn from the MAAGENT lines; any turn over 15,000 ms recorded as a timeout with model and reasoning effort | SC1 re-run: brain_ms 3,668 (no timeout). SC4 turns: not measured (no saved log); the user saw no "took too long" line in leg H |
| D-07 a follow-up within three minutes uses the earlier exchange; one after the window does not | pass (user report, leg F) |
| Pitfall 5 after four voice turns cancelled while the agent thinks, web chat still answers and no MAAGENT drain_lost line appears | pass with a known upstream issue (leg G). The four cancels behaved; at first the web chat Send button stayed greyed out. Cause: the upstream esp-claw web page kept a saved `esp-claw-active-session` browser key naming a session the session list omits, so the page had no current session and disabled Send without a message. Not a Phase 3 regression. Clearing that key and reloading fixed it and the web chat then answered. No drain_lost line in the saved boot (the cancel turns themselves were not logged) |
| Vibe Mode is still entered by holding AI at reset after the install | pass (user report, leg L) |

## Open assumptions the board settles

| id | result |
| --- | --- |
| A2 HA accepts the rewritten domain list and a gated entity stays unreachable with its switch off | pass (blocked lock call refused, lock unchanged) |
| A7 15 s is enough for SC4 with the OpenAI preset at medium reasoning | pass by user report (no timeout seen in leg H); SC4 brain_ms not measured |
| agent-list-non-admin: the agent list answers for the non-admin token | pass (leg A: Test connection succeeded) |
| https-tool-client: the tool client over HTTPS (optional leg J) | not run: the user did not test leg J; `docs/AGENT.md` says HTTPS not tested |

## Internal memory at healthy (Phase 2 reference: free 103,011 B, largest block 36,864 B)

| item | result |
| --- | --- |
| internal heap free and largest block after the agent turns | healthy 93,255 B free, largest 31,744 B; after the SC1 agent turn (turn.end) 97,175 B free, largest 31,744 B. That is 9,756 B less free and a 5,120 B smaller largest block than Phase 2 at healthy. One turn only |
