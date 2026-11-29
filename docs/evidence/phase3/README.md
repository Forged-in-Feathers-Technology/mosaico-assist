# Phase 3: hardware checkpoint results (plan 03-13)

Status: prepared. The release candidate has passed the gates listed below. Every result row is
"pending (plan 03-13 Task 2)" until the user reports the board session; the continuation step
(plan 03-13 Task 3) fills each row from the user's reply and the parsed, scrubbed logs. A failed
or unmeasured item is recorded as such, never rewritten.

No device identifier, address, URL, entity name, pipeline name, key or token is recorded in this
directory. Raw logs and captures stay in the untracked local directory.

## Release candidate

Bundle `p3-13-rc`, built from commit `3a8e9bb` in the digest-pinned container (5,898,386 bytes,
sha256 starts `2ac5757966698f0c`). Results of the gate run on that commit: `tools/ci` unittest
discover 932 tests OK, `tools/board` 253 OK, the spike guard suites OK, `check_fork.py`,
`check_no_secrets.sh`, `check_licenses.py`, `check_decisions.py --allow-pending`,
`check_token_callers.py` and `check_scrub.py` exit 0, `check_sdkconfig_safe.py` PASS (9 symbols
off, 3 required on), `check_lock_unchanged.sh` OK and `guard.py check-manifest` accepted the
bundle. All of them ran before the user installs it.

## Files this page links (written in Task 3)

| file | content |
| --- | --- |
| `voice/malat.txt` | `parse_malat.py` table of the bench boot, with the brain and brain_end fields |
| `agent/maagent.txt` | per-turn MAAGENT lines (brain, outcome, brain_ms, tool counts), MATOOL stack marks, MAFPS and MAFACE |
| `privacy/egress.json` | `check_no_audio_egress.py --require-ha-flow` report of the idle capture |
| `privacy/mapriv.txt` | the MAPRIV line of the same boot and the `--check-privacy` result |

## Commands that produce the evidence

```
L="$(python3 tools/common/local_paths.py)"
python3 tools/ci/scrub.py --mode serial "$L/p3-13/NAME.log" "$L/p3-13/NAME.scrubbed.log"
python3 tools/ci/scrub.py --check "$L/p3-13/NAME.scrubbed.log"
python3 tools/ci/parse_malat.py "$L/p3-13/bench.scrubbed.log" > docs/evidence/phase3/voice/malat.txt
python3 tools/ci/parse_malat.py --check-privacy "$L/p3-13/idle.scrubbed.log"; echo "rc=$?"
python3 tools/ci/check_no_audio_egress.py --device-ip <device address> --require-ha-flow \
    --json-out "$L/p3-13/egress.json" "$L/p3-13/idle.pcap"
python3 tools/ci/scrub.py --check "$L/p3-13/egress.json"
python3 tools/ci/check_scrub.py
```

## Success criteria

| id | result |
| --- | --- |
| SC1 agent answers in HA's voice (RTR-02, RTR-03, RTR-06, D-05) | pending (plan 03-13 Task 2) |
| SC2 HA refusals spoken as written, silence handled, golden suite green (RTR-01, D-01) | pending (plan 03-13 Task 2) |
| SC3 brain choice and its two error lines (RTR-04, D-02, D-09) | pending (plan 03-13 Task 2) |
| SC4 home tools with a blocked call (RTR-05, UI-03, D-08, D-13) | pending (plan 03-13 Task 2) |
| SC5 safe defaults and documented HA set-up (SAFE-01 to SAFE-04) | pending (plan 03-13 Task 2) |
| SC6 network egress proof with the HA flow present (Phase 2 SC3 carried, VOX-02) | pending (plan 03-13 Task 2) |

## Requirements

| id | result |
| --- | --- |
| RTR-01 router is a host-tested function; routes only on structured no_intent_match or no_valid_targets (D-01 amended) | pending (plan 03-13 Task 2) |
| RTR-02 "Sorry, I didn't understand" never spoken on a fall-through | pending (plan 03-13 Task 2) |
| RTR-03 transcript goes to the agent, reply spoken in the HA voice | pending (plan 03-13 Task 2) |
| RTR-04 user chooses the fallback brain | pending (plan 03-13 Task 2) |
| RTR-05 agent reads and controls HA through cap_ha_tools | pending (plan 03-13 Task 2) |
| RTR-06 stage notices are not spoken | pending (plan 03-13 Task 2) |
| SAFE-01 IM channels off by default | pending (plan 03-13 Task 2) |
| SAFE-02 locks, alarm panels, covers and scripts need an opt-in | pending (plan 03-13 Task 2) |
| SAFE-03 documented non-admin user and Assist-only endpoint | pending (plan 03-13 Task 2) |
| SAFE-04 camera frames never leave the device; vision compiled out | pending (plan 03-13 Task 2) |
| UI-03 screen shows who answered and the tool calls | pending (plan 03-13 Task 2) |

## Backstops

| backstop | result |
| --- | --- |
| SC4 screen: Agent badge, one tool line per call, two-line response, all inside y 456, no overlap | pending (plan 03-13 Task 2) |
| a non-ASCII entity name shows only 0x20 to 0x7E characters, never a missing-glyph box | pending (plan 03-13 Task 2) |
| nothing drawn below y 456 in layouts H and A for any tool count | pending (plan 03-13 Task 2) |
| face holds at least 30 fps while the agent is thinking (MAFPS, measured number) | pending (plan 03-13 Task 2) |
| a TLS cap_ha_tools call fits the claw core task stack (MATOOL stack_hw before and after; tool.pre to tool.post internal delta) | pending (plan 03-13 Task 2) |
| the agent sees ha_call_tool on a device that already had a stored capability list (A15) | pending (plan 03-13 Task 2) |

## Timing, follow-up, drain and recovery

| item | result |
| --- | --- |
| D-04 brain_ms of every SC1 and SC4 turn from the MAAGENT lines; any turn over 15,000 ms recorded as a timeout with model and reasoning effort | pending (plan 03-13 Task 2) |
| D-07 a follow-up within three minutes uses the earlier exchange; one after the window does not | pending (plan 03-13 Task 2) |
| Pitfall 5 after four voice turns cancelled while the agent thinks, web chat still answers and no MAAGENT drain_lost line appears | pending (plan 03-13 Task 2) |
| Vibe Mode is still entered by holding AI at reset after the install | pending (plan 03-13 Task 2) |

## Open assumptions the board settles

| id | result |
| --- | --- |
| A2 HA accepts the rewritten domain list and a gated entity stays unreachable with its switch off | pending (plan 03-13 Task 2) |
| A7 15 s is enough for SC4 with the OpenAI preset at medium reasoning | pending (plan 03-13 Task 2) |
| agent-list-non-admin: the agent list answers for the non-admin token | pending (plan 03-13 Task 2) |
| https-tool-client: the tool client over HTTPS (optional leg J) | pending (plan 03-13 Task 2) |

## Internal memory at healthy (Phase 2 reference: free 103,011 B, largest block 36,864 B)

| item | result |
| --- | --- |
| internal heap free and largest block after the agent turns | pending (plan 03-13 Task 2) |
