# Phase 2: hardware checkpoint results (plan 02-11)

Status: skeleton written by plan 02-11 Task 1. Every result below is filled by Task 3 from the
user's board session (Task 2) and the parsed, scrubbed logs next to this file. A failed leg is
recorded as failed with what was seen, never rewritten.

Build under test: bundle `p2-10-voice`, built from commit `62a768a` (plan 02-10). It passed the
whole `tools/ci` unittest discover (654 tests), `check_fork.py`, `check_no_secrets.sh`,
`check_licenses.py`, `check_decisions.py --allow-pending` and `guard.py check-manifest` before the
user installed it. No device identifier, address, URL, token or pipeline name is recorded here.

Files (written by Task 3):

| file | content |
| --- | --- |
| `voice/malat.txt` | `parse_malat.py` table of the bench log, both pipelines |
| `voice/boot.mamem.txt` | `parse_mem.py` table of the bench boot (voice, player, turn, face and tls marks) |
| `privacy/egress.json` | `check_no_audio_egress.py` report of the idle capture |
| `privacy/mapriv.txt` | MAPRIV lines and the `parse_malat.py --check-privacy` result of the same boot |

## Analyser commands

```
L="$(python3 tools/common/local_paths.py)"
python3 tools/ci/scrub.py --mode serial "$L/p2-11/<raw>.log" "$L/p2-11/<raw>.scrubbed.log"
python3 tools/ci/parse_malat.py "$L/p2-11/bench.scrubbed.log"
python3 tools/ci/parse_mem.py "$L/p2-11/bench.scrubbed.log"
python3 tools/ci/parse_malat.py --check-privacy "$L/p2-11/idle.scrubbed.log"
python3 tools/ci/check_no_audio_egress.py --device-ip <device address> --json-out "$L/p2-11/egress.json" "$L/p2-11/idle.pcap"
python3 tools/ci/scrub.py --check <tracked file>
python3 tools/ci/check_scrub.py
```

`check_no_audio_egress.py` cannot read inside TLS: for an `https` or `wss` Home Assistant link
only its volume rule guards the idle capture, and the report says so. `parse_malat.py
--check-privacy` exits 3 until the log holds a MAPRIV line with `presses=0` at `boot_s` of 300 or
more.

## Success criteria

| id | what the user sees or the file shows | result |
| --- | --- | --- |
| SC1 | URL and token entered on the Home Assistant page, Test connection (success with version and pipelines; specific reason for a wrong token, a wrong port, a wrong host), pipeline and sensitivity picked, `GET /api/ha` and the scrubbed log show no token | pending (plan 02-11 Task 2) |
| SC2 | press AI, chime, listening, "turn on the lamp", real lamp on, reply spoken, on an MP3 pipeline and on the Piper (WAV) pipeline; MALAT table of at least 5 turns each | pending (plan 02-11 Task 2) |
| SC3 | 5-minute idle capture: analyser verdict PASS with every flow listed, `--check-privacy` exit 0; press then silence ends at "Didn't hear anything" or the 20 s cap; speech cut within 20 s; no turn from the device's own reply | pending (plan 02-11 Task 2) |
| SC4 | tap cancels while thinking; press cancels while speaking, silent within about 150 ms; mute from the strip cancels a listening turn; volume survives a reboot and mute comes back off | pending (plan 02-11 Task 2) |
| SC5 | idle, listening, thinking, speaking, muted, error, disconnected with the caption; Wi-Fi off then Home Assistant off each show the disconnected face naming what dropped; reconnects on its own | pending (plan 02-11 Task 2) |

## Requirements

| id | requirement | result |
| --- | --- | --- |
| CFG-01 | Home Assistant URL and token entered on the web page | pending (plan 02-11 Task 2) |
| CFG-02 | Test connection reports success with version and pipelines, or a specific reason | pending (plan 02-11 Task 2) |
| CFG-03 | pipeline picked from the list | pending (plan 02-11 Task 2) |
| CFG-04 | sensitivity (Default or Quick) saved; token never shown back | pending (plan 02-11 Task 2) |
| HA-01 | link state shown and reconnect without a restart | pending (plan 02-11 Task 2) |
| HA-02 | a spoken command runs through the user's Assist pipeline | pending (plan 02-11 Task 2) |
| VOX-01 | press AI starts a turn with a chime | pending (plan 02-11 Task 2) |
| VOX-02 | no audio leaves the device without a press | pending (plan 02-11 Task 2) |
| VOX-03 | silence after a press ends the turn; 20 s cap on speech | pending (plan 02-11 Task 2) |
| VOX-04 | end-of-speech to first audio per stage over at least 5 turns of each engine | pending (plan 02-11 Task 2) |
| VOX-05 | the device never starts a turn from its own reply | pending (plan 02-11 Task 2) |
| VOX-06 | cancel while thinking, speaking and listening; volume and mute behaviour | pending (plan 02-11 Task 2) |
| UI-01 | seven face states seen | pending (plan 02-11 Task 2) |
| UI-02 | request and response caption shown | pending (plan 02-11 Task 2) |

## Backstop items

| item | result |
| --- | --- |
| A typical request (about 28 characters) and reply (about 80 characters) fit the caption zone without clipping | pending (plan 02-11 Task 2) |
| Non-ASCII text from Home Assistant maps to the documented ASCII form and no missing-glyph box appears | pending (plan 02-11 Task 2) |
| The percent label and speaker glyph fit their frames at 0% and 100% | pending (plan 02-11 Task 2) |
| Face animation holds at least 30 fps while the link is active (`MAFPS`), objects within budget (`MAFACE`) | pending (plan 02-11 Task 2) |
| A bottom-edge swipe-up opens the control strip and never tears down the face session | pending (plan 02-11 Task 2) |
| Cancel during speaking silences the speaker within about 150 ms | pending (plan 02-11 Task 2) |

## D-13: HTTPS over the public address

| item | result |
| --- | --- |
| Test connection over the HTTPS address, then three turns over `wss`, no `tls_no_mem` cause and no allocation error in the log | pending (plan 02-11 Task 2) |
| `tls.pre` to `tls.post` internal free memory delta | pending (plan 02-11 Task 2) |
| Vibe Mode entered by holding AI at reset, and left again, after the install | pending (plan 02-11 Task 2) |

Decision line (Task 3 writes exactly one of "HTTPS supported" or "HTTPS unsupported for now"
after the D- prefix): pending (plan 02-11 Task 2)
