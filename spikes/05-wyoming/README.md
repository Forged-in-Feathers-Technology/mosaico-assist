# Spike S5: Wyoming satellite, stage 1 (host fake satellite)

Stage 1 asks one question: will Home Assistant discover and adopt a satellite that is not a
real device, and what does it send once it has? It was run on 2026-11-25 in plan 01-10 with
`scripts/fake_satellite.py` (wyoming 1.10.2, from the hash-locked Home Assistant venv) on the
host PC, which sits on Home Assistant's subnet. The DECISION.md is written in plan 01-14; the
result below is preliminary.

## Result

| question | result |
| --- | --- |
| discovered | yes. Home Assistant sent its first `describe` 1.265 s after the satellite started and announced itself over mDNS. The user also saw it offered in the device settings |
| adopted | yes. The user added it. Home Assistant sent `describe` at 28.547 s, `run-satellite` at 28.637 s and a second `describe` at 28.637 s |
| entity created | yes. Read afterwards with the non-admin test user: 1 `assist_satellite` (state `idle`), 3 `select`, 2 `number` and 1 `switch` carrying the satellite's name. The user did not state the kinds; they come from one states read |
| error text | none on the satellite side; the user reported none |
| connection kept | yes. At the last read of the satellite log, 1272 s after start, pings were still being answered |

Message sequence Home Assistant sent (seconds since the satellite started; contents are never
logged, only the message type):

| time | message | note |
| --- | --- | --- |
| 1.265 | describe | first probe, before any user action |
| 28.547 | describe | user pressed add |
| 28.637 | run-satellite | Home Assistant starts the satellite |
| 28.637 | describe | |
| 28.814 | audio-start | |
| 29.381 to 29.403 | audio-chunk | 155 chunks in 22 ms; discarded by the satellite, never stored. Content not inspected |
| 29.410 | audio-stop | the satellite answered `played` |
| 30.637 onward | ping | every 2.0 s, 619 in the log; answered with `pong` |
| 58.293 onward | describe | every 30.0 s, 41 more times up to 1258 s |

Not sent in stage 1: any `run-pipeline`, `pause-satellite` or audio from a microphone. A
satellite starts a pipeline itself by sending `run-pipeline`; the fake does not, so the
speech path is not exercised here.

The documented single variation (an mDNS instance name equal to the satellite name) was not
needed: the fake already announces under the satellite name and was discovered the first time.

## What the real device must do

- Answer `describe` with an `info` event whose satellite section has `installed: true`.
- Answer `ping` with `pong` within the 2 s interval and answer `describe` repeatedly.
- Accept `run-satellite`, then a burst of playback audio (`audio-start`, chunks, `audio-stop`)
  right after adoption, and answer `audio-stop` with `played` so Home Assistant is not left
  waiting.
- Be reachable by Home Assistant over TCP (the fake listens on port 10700).

## Preliminary result and risks for stage 2

**Go for stage 2 on the device**, with one named risk. Discovery here worked because the fake
and Home Assistant share a subnet. The real device is on another subnet, joined by routing, and
mDNS multicast is normally not forwarded between subnets. Plan 01-14 should expect discovery by
announcement to fail across the router and test adding the device by address (the Wyoming
integration accepts a host and port by hand) as the primary path, with an mDNS reflector on the
router as an optional extra. This is a prediction from how mDNS works, not a measurement.

Open for later plans: whether the device can hold the 2 s ping cadence while doing other work,
and what the post-adoption audio burst is (Home Assistant chose to play it; its format was
not inspected).

## Files

- `scripts/fake_satellite.py` and `scripts/test_fake_satellite.py`: the fake and its tests
  (16 tests, run with the Home Assistant venv; not part of CI).
- The raw satellite log is kept only in the local-only directory.
