---
spike: 05-wyoming
requirement: FND-04
status: GO
decided: 2026-11-26
reason: HA discovered the device across subnets, made the Assist satellite entity and kept the link; the wizard connectivity test failed, cause open
fallback: none
blocking: none
affects_phases: [4]
versions: {idf: 2b10d12, fw: e902209, wyoming: 1.10.2, ha: 2026.11.3}
numbers:
  describe_round_trip_ms: 5.5
  describe_round_trip_max_ms: 8.6
  ping_round_trip_ms: 5.0
  connection_count: 20
  describe_count: 22
  ping_count: 235
  ping_interval_mean_ms: 2094
  run_satellite_count: 1
  audio_chunk_count: 115
  rejected_connection_count: 0
  listener_int_free_delta_bytes: -9408
  listener_int_largest_delta_bytes: 0
  listener_dma_largest_delta_bytes: 0
  first_connection_int_free_delta_bytes: -256
  first_connection_dma_largest_delta_bytes: 0
  connected_int_free_delta_bytes: -6040
  connected_dma_largest_delta_bytes: -8192
  wifi_dma_largest_delta_bytes: -57344
reference_only: {}
evidence:
  - spikes/05-wyoming/fixtures/device-run-wyoming.scrubbed.log
  - spikes/05-wyoming/fixtures/device-run-wyoming.mamem.txt
  - spikes/05-wyoming/fixtures/host-describe-client.json
  - spikes/05-wyoming/README.md
what_would_change_this: a Home Assistant debug log or a later run showing the wizard connectivity test can never pass for a Wyoming satellite built like this one, or a satellite entity that drops to unavailable once Phase 4 adds a real microphone and playback path
---

## What was measured

FND-04, Wyoming item, stage 2: whether Home Assistant 2026.11.3 discovers and adopts the real
device as a Wyoming satellite. The device ran the standalone spike app (`spikes/05-wyoming/app`,
source commit `e902209`): TCP port 10700, `describe` answered with `info` (satellite
`mosaico-spike-device`, `installed: true`), `ping` answered with `pong`, `audio-stop` answered with
`played`, audio chunks counted and dropped, mDNS `_wyoming._tcp`. The microphone is never opened.
The board is on another subnet than Home Assistant.

## How

First a host client that is not Home Assistant (`describe_client.py`, wyoming 1.10.2) sent `describe`
three times and `ping` once over the LAN: info matched, 3.7 to 8.6 ms per describe (median 5.5),
ping 5.0 ms, PASS. Then the user, in the Home Assistant UI, looked for the device and added it. The
host read the device log twice with the vendor read-only `iris logs` (retained snapshot, then a
bounded follow of 20 s and of 75 s). The retained log holds only the last 3000 rows, almost all blank
lines, so the lines from the time of adoption had already been overwritten; the counters below come
from the device's own `stats` line, which is cumulative since boot.

## Result

| question | result |
| --- | --- |
| discovered | yes, by the user's report, with the board on another subnet. How the multicast crossed is not known (the router may relay mDNS; not checked) |
| added | yes. The Voice Satellite setup wizard opened and its connectivity test failed ("unable to reach the Home Assistant server"); after closing it the device page exists |
| Assist satellite entity | yes: state Idle, activity Responding 05:59:29 then Idle 05:59:30, plus 6 configuration entities and an "Assist in progress" sensor |
| connection kept | yes. At the last `stats` line (up 604.9 s) one connection was active, 20 connections in total, 0 rejected |
| error text | none on the integration card |

Messages Home Assistant sent, from the cumulative counters (up 604.9 s): `describe` 22, `ping` 235,
`run-satellite` 1, `audio-chunk` 115 (counted, discarded, content not inspected). Cadence from two
`stats` lines 180.1 s apart: 86 pings, one per 2.09 s on average; describe connections every 30 s
(06:06:29, 06:06:59, 06:07:29). No `transcribe`, timer or other message type appears in any captured
row, but the window from 05:57:39 to 06:04:26 was not captured, so "none sent" is not shown for it.
Timer messages: nothing observed; this says nothing about whether a Wyoming device could serve timers
in Phase 4 (Pitfall 15).

Memory, internal heap, standalone build (Pitfall 13): the listener cost 9,408 bytes of free memory and
no change to the largest block. The first connection cost 256. With Home Assistant connected and
steady, free memory is 6,040 below the first-connection row and the largest internal and DMA block fell
by 8,192 (from 262,144 to 253,952); it stayed flat over the three heartbeat rows 30 s apart. The row
taken at the first `run-satellite` (seq 7 to 20) was not captured. Wi-Fi itself cost 57,344 of the
largest block, far more than Wyoming.

Wizard failure: for a Wyoming satellite Home Assistant, not the device, fetches the connectivity test
sound (the test URL `/api/assist_satellite/connection_test/<id>`; the test passes when that URL is
requested within 30 s; read from the Home Assistant `dev` branch, not from 2026.11.3). It then streams
the decoded audio to the satellite as `audio-start`, chunks and `audio-stop` and waits for `played`.
So the idea that the test failed because this spike "drops audio and fetches nothing" is not supported:
115 chunks did reach the device and the entity returned to Idle after about 1 s, as in stage 1 after
adoption. The device code answers `audio-stop` with `played`, but that log line and the send are not in
the captured rows. The counters show one burst only. Whether it was the test's or the adoption burst,
and why the test reported a failure, is not decided by this evidence; it needs Home Assistant's own
debug log for `assist_satellite`.

Stage 1 (host fake, same subnet) and stage 2 agree on the sequence: `describe`, `run-satellite`, an
audio burst answered with `played`, `ping` every 2 s, `describe` every 30 s. They differ in two
points: the burst was 155 chunks in stage 1 and 115 here, and stage 1 predicted that discovery would
fail across subnets, which was wrong for this network.

## Decision

GO. The device is discovered, adopted, has an Assist satellite entity and keeps the connection, so the
Wyoming satellite identity stays in the Phase 4 plan. Phase 4 must pass the wizard connectivity test
with a real playback path, and must find out why it failed here (Home Assistant debug log). The
fallback "drop Wyoming; v1 uses the HA WebSocket path only and timers stay deferred" is not needed
and is kept as the answer if that test cannot be passed.
