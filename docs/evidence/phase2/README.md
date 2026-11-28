# Phase 2: hardware checkpoint results (plan 02-11)

Status: done. Results come from the user's board session (plan 02-11 Task 2, all legs A to H
reported pass as observed by the user) and from the scrubbed, parsed logs next to this file. A
failed or unmeasured item is recorded as such, never rewritten. Where the log does not back a
claim, the row says so.

Build under test: bundle `p2-10-voice`, built from commit `62a768a` (plan 02-10). It passed the
whole `tools/ci` unittest discover (654 tests), `check_fork.py`, `check_no_secrets.sh`,
`check_licenses.py`, `check_decisions.py --allow-pending` and `guard.py check-manifest` before the
user installed it (install exit 0). No device identifier, address, URL, token or pipeline name is
recorded here.

| file | content |
| --- | --- |
| `voice/malat.txt` | `parse_malat.py` table of the bench boot, turns 8 to 33 |
| `voice/boot.mamem.txt` | `parse_mem.py` table of the bench boot (boot to healthy, voice, player, turn, tls marks) |
| `privacy/egress.json` | `check_no_audio_egress.py` report of the idle capture (vacuous, see SC3) |
| `privacy/mapriv.txt` | the MAPRIV line at 300 s with `presses=0` and the `--check-privacy` result |

## How the logs were captured, and what was lost

The `iris logs --snapshot` ring keeps only the last 3,000 console records and about 90% of them
are blank `\r\n` lines (about 2.9 per second, for the whole run). The runtime lines (MALAT,
MAPRIV, turn marks) were pushed out of every snapshot, so the evidence comes from live-follow
captures (`iris logs --timeout N`): `live1`, `voice-live` (bench boot) and `idle` (privacy boot).
Consequences, all open items for Phase 3:

- The source of the blank-line flood is not identified (likely console output). It starves the
  snapshot ring and bloats every live log.
- Turns 1 to 7 of the bench boot are not in the evidence (they fell out of the ring before the
  live capture started); the tables start at turn 8.
- The user ran the Piper (WAV) and MP3 pipelines in the order reverse of the steps for turns 13 to
  22, and the log does not name the pipeline, so the per-engine split of the latency table is not
  recoverable. The table is combined.
- `MAFACE objects=` was printed once at face build and is in none of the captured logs.

## Success criteria

| id | result |
| --- | --- |
| SC1 | pass (user, leg A): URL and token entered on the page, Test connection reported success with version and pipelines and a specific reason for a wrong token, a wrong port and a wrong host, pipeline and sensitivity picked, `GET /api/ha` showed no token. The scrubbed bench log has no token (`scrub.py --check` and `check_scrub.py` clean). |
| SC2 | pass (user, leg B, own lamp): press, chime, listening, lamp on, reply spoken on the MP3 pipeline and on the Piper (WAV) pipeline. Latency: 15 ok turns in `voice/malat.txt`, end of speech to first audio median 1,715 ms, max 2,355 ms (stt 103, conversation 269, tts url 113, first audio 1,126 ms medians). The per-engine table of at least 5 turns each is not recoverable (see above). |
| SC3 | device side pass, network capture DEFERRED. `parse_malat.py --check-privacy` on the idle boot: PASS, exit 0 (`MAPRIV boot_s=300 presses=0 turns=0 subscriber_opens=0 frames_sent=0`). The pcap analyser printed PASS but the run is vacuous: 5 flows, all unclassified, 2 packets up and 0 bytes up, no Home Assistant flow seen although the link reconnected after the reboot, because the laptop vantage point on a switched Wi-Fi LAN cannot see device to Home Assistant traffic. The report does not prove that no audio left the device. By user decision the network capture is deferred to Phase 3 (mirror port or router capture). Press then silence ending, the 20 s speech cap and no turn from the device's own reply: pass (user, leg D). |
| SC4 | pass (user, leg C): tap cancels while thinking, press cancels while speaking, mute from the strip cancels a listening turn, volume survived the reboot and mute came back off. The speaking-cancel speed was not measured (see backstops). |
| SC5 | pass (user, legs E and G): the seven face states with request and response caption; Wi-Fi off then Home Assistant off each showed the disconnected face and the device reconnected by itself. |

## Requirements

| id | result |
| --- | --- |
| CFG-01 | pass (user, leg A) |
| CFG-02 | pass (user, leg A): success with version and pipelines; specific reasons for wrong token, port, host |
| CFG-03 | pass (user, leg A) |
| CFG-04 | pass (user, leg A): sensitivity Default and Quick saved (Quick used in turns 31 to 33); no token shown back |
| HA-01 | pass (user, leg E): disconnected face and reconnect on its own |
| HA-02 | pass (user, leg B): a spoken command ran through the user's Assist pipeline and switched the lamp |
| VOX-01 | pass (user, leg B): press, chime, listening |
| VOX-02 | device side pass (`--check-privacy` exit 0, idle boot `frames_sent=0`); network capture DEFERRED (see SC3) |
| VOX-03 | pass (user, leg D): silence ends the turn, speech cut at the cap |
| VOX-04 | partial: 15 ok turns measured, median 1,715 ms end of speech to first audio; per-engine split not recoverable, turns 1 to 7 lost (see above) |
| VOX-05 | pass (user, leg D): no turn from the device's own reply |
| VOX-06 | pass (user, leg C); the 150 ms figure is not measured |
| UI-01 | pass (user, leg G): seven states seen |
| UI-02 | pass (user, leg G): request and response caption shown |

## Backstop items

| item | result |
| --- | --- |
| Request (about 28 characters) and reply (about 80 characters) fit the caption zone | pass (user, leg G), no clipping |
| Non-ASCII text maps to the documented ASCII form, no missing-glyph box | pass (user, leg G) |
| Percent label and speaker glyph fit their frames at 0% and 100% | pass (user, leg G) |
| Face animation at least 30 fps while the link is active (`MAFPS`) | FAIL by the logged metric. Over 121 MAFPS windows in the bench log (frames per second of animation time) the median is 24.4 fps, the minimum 6.8 and the maximum 52.9; 41 of 121 windows reach 30. The user saw no stutter. The metric divides all frames in a 10 s window by the time an animation ran, so it may understate the true rate; whether it is the metric or the render path is open for Phase 3. `peak_anims` was at most 3 (budget 6). `MAFACE objects=` was not captured (budget 40). |
| `face.pre` to `face.post` internal RAM | -17,176 B (int_free), -16,384 B (largest block) against the 12 KB budget: over budget; the idle face alone measured 20,164 B in 02-05. `healthy` int_free 103,011 B, largest 36,864 B; `voice.pre` to `voice.post` cost 3,000 B; the first turn cost 2,916 B, then int_free stayed between 99,967 and 100,135 B over the remaining turns (no leak). |
| Bottom-edge swipe-up opens the control strip and never tears down the face | pass (user, legs C and G) |
| Cancel during speaking silences the speaker within about 150 ms | not measured: the user reported the leg as pass but gave no speed (the checkpoint asked for it); no timing exists in the logs |

## D-13: HTTPS over the public address

D-13: HTTPS supported

| item | result |
| --- | --- |
| Test connection over the HTTPS address (Home Assistant Cloud) | pass (user, leg A) |
| Turns over `wss` | 8 turns (23 to 30): 4 ok (24, 25, 29, 30) with replies; 4 cancelled by the user's own presses. No `tls_no_mem` cause and no allocation error anywhere in the bench log. |
| `tls.pre` to `tls.post` internal free memory | -216 B (int_free 106,699 to 106,483 B), largest block unchanged at 34,816 B. The websocket handshake that follows (`tls.ws.pre` to `tls.ws.post`) costs a further 6,880 B, largest block unchanged. |
| Vibe Mode entered by holding AI at reset, and left again, after the install | pass (user, leg H) |

## Open items for Phase 3

1. Network egress proof (leg F): re-run the capture on a mirror port or the router and rerun
   `check_no_audio_egress.py`; until then VOX-02 is device-side only.
2. The blank-line flood in the console log (source not identified).
3. The MAFPS metric and the face frame rate (median 24.4 fps by the logged measure), and the
   `face.pre` to `face.post` cost over its 12 KB budget.
4. A per-engine latency table (Piper and MP3) and a measured speaking-cancel time.

## Analyser commands

```bash
L="$(python3 tools/common/local_paths.py)"
python3 tools/ci/scrub.py --mode serial "$L/p2-11/<raw>.log" "$L/p2-11/<raw>.scrubbed.log"
python3 tools/ci/parse_malat.py "$L/p2-11/bench.scrubbed.log"
python3 tools/ci/parse_mem.py "$L/p2-11/voice-live.scrubbed.log"
python3 tools/ci/parse_malat.py --check-privacy "$L/p2-11/idle.scrubbed.log"
python3 tools/ci/check_no_audio_egress.py --device-ip <device address> --json-out "$L/p2-11/egress.json" "$L/p2-11/idle.pcap"
python3 tools/ci/scrub.py --check <tracked file>
python3 tools/ci/check_scrub.py
```
