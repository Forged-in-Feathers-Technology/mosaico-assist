# Phase 4: presence bench (plan 04-20, roadmap SC4 and the pause half of SC5)

Status: prepared before the install. Every row below is pending until the user's reply to the plan 04-20
checkpoint; plan 04-20 Task 3 fills each from that reply and the parsed logs. A failed leg stays failed.
No image, photo of a person or raw capture is recorded or tracked: photos show the device screen only and
stay in the local evidence directory; the capture file stays there too.

No device identifier, address, URL, entity name, pipeline name, key or token is recorded here.

Candidate: the pinned build `p4-19-pres` at commit `6f9bb61`. The camera frame size and pixel format for
the A7 rows are read from the camera options of that build's resolved sdkconfig, never from a log.

## Log path

P1 is the ESP-Iris live follow over the USB gateway session. P2 is the UART0 primary console through a
3.3 V USB-UART adapter. Path check (leg D0): presence On for 2 minutes with the dot lit, noting whether P1
keeps receiving `MAPRES` lines. A log-derived result of a leg whose P1 was lost and that had no P2 is
INCOMPLETE ("log path lost while the camera streamed"); visual and HA results of that leg stand.

## Analysers and commands

| step | command |
| --- | --- |
| egress verdict | `python3 tools/ci/check_no_camera_egress.py <capture> --device-ip <device address> --require-ha-flow --json-out <report>` |
| static source leg | `python3 tools/ci/check_no_camera_egress.py --source` |
| memory marks | `python3 tools/ci/parse_mem.py <scrubbed log>` |
| hidden pause field | the `presence_pause` value on `/api/ha`, `hold` then back to `stop` (D-24 re-check) |

## Results: presence

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| D0 | Path check: P1 keeps receiving `MAPRES` lines while the dot is lit | log | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| D1 | PRES-01, D-13: with presence On through the consent dialog, walking up wakes a dim or off screen with no sound; the eyes look up | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| D2 | PRES-02: the occupancy helper turns on within about 1 s of a face | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| D3 | PRES-02: the occupancy helper turns off after the clear delay (2 minutes) | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| D4 | PRES-03: the red dot shows whenever the camera streams: on the face, during a ring, on an agent screen, during Dim (photo set) | photos | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| D5 | Backstop, Dot-only: at Off with the camera running only the dot shows at the dim level, and its position shifts every 10 minutes | photos, user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| D6 | Backstop: from Off a presence or touch wake lights the first frame within 150 ms and reaches saved brightness in about 300 ms | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| E1 | D-16: Let HA control follows the HA camera switch: off hides the dot, on returns it | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| E2 | D-19, D-20: Off on the device stops the camera and hides the dot whatever HA says | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| F1 | SC4 network leg: capture of at least 300 s, presence on, no voice turn, a Reset inside it; verdict with the HA flow required | `egress.json` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| F2 | Static source leg of the camera egress check on the head | `check_no_camera_egress.py --source` | not applicable (host) | pass at 6f9bb61 (run before the install, plan 04-20 Task 1) |

## Results: pause during a voice turn and D-24

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| G1 | PRES-04: during each of three voice turns the dot hides (stop strategy) and returns after | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| G2 | `MAPRES` `paused_ignored` and `stream_stops` counters match the number of turns | `mapres.txt` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| G3 | D-24: stream stop and start latency, PSRAM and internal deltas, frame rate with the stream on and off, for stop and for hold; decision line on the default | `mapres.txt` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| G4 | Whether the hold strategy looked different from stop to the user | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |

## Results: detector cost and the -Os / Bluetooth-off build (plan 04-19 trims)

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| A7 | RESEARCH A7: `MADET avg_ms` and `max_ms` at the frame size in the resolved sdkconfig; 3 Hz stays when 3 x avg_ms is at most 250 ms per second, else name `CONFIG_MA_PRESENCE_RATE_HZ 2` | `mapres.txt` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| M1 | Face `MAFPS` and voice latency under -Os (the whole firmware was -Og before) | `MAFPS`, user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| M2 | `MAMEM` marks with the Bluetooth controller and Bluedroid gone: healthy `int_free` against the plan 04-16 value (83,083 B) | `parse_mem.py` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| M3 | `pres.pre`, `pres.post`, `pres.stream` marks: the internal RAM and PSRAM cost of presence | `parse_mem.py` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| M4 | No Bluetooth device appears in a phone scan of the powered device | user report | not applicable (no log) | pending (plan 04-20 Task 2) |
| M5 | Wi-Fi coexistence unchanged, and the ESP-Iris recovery, OTA and live-log paths still work (install, web chat, log follow) | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
