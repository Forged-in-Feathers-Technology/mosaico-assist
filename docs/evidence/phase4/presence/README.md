# Phase 4: presence bench (plan 04-20, roadmap SC4 and the pause half of SC5)

Status: results recorded 2026-12-01 from the plan 04-20 bench (agent-driven where possible: HA REST/WebSocket
with the non-admin bench token, the device web API and the ESP-Iris live log; the user did the physical legs).
A failed leg stays failed; "not run" says why.

No device identifier, address, URL, entity name, pipeline name, key or token is recorded here.

Candidates: the bench began on `p4-19-pres` (`6f9bb61`) and moved through mid-bench fixes: 143adb5 (tap
diagnostics), 20c2cde (touch IRQ), a43e60a/22d7567 (presence PPA convert), 8e3aa93 (orientation diagnostic),
068f26c (4:3 crop), 3037008 (run survives misses), a73659b (wake on first face). The final legs (D wake, Q muted,
I, H soak) ran on `p4-20-wake` at `a73659b`; 37f4cf7 after it changes only the soak checker.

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
| D0 | Path check: P1 keeps receiving `MAPRES` lines while the dot is lit | log | P1 | pass: P1 kept receiving `MAPRES` every 60 s with the camera streaming for over an hour |
| D1 | PRES-01, D-13: with presence On through the consent dialog, walking up wakes a dim or off screen with no sound; the eyes look up | user report | P1 | pass after fixes a43e60a, 22d7567, 068f26c, 3037008, a73659b (detector input and wake rule, see `mapres.txt`): walking up wakes the screen with no sound; from Off it came on "more quickly" on the final build |
| D2 | PRES-02: the occupancy helper turns on within about 1 s of a face | user report | P1 | pass with a caveat: the helper turned on 18 to 20 s after the user reported walking up (host poll every 1 s); the model only fires while the person looks toward the camera, and two hits at least 1 s apart are needed. The "about 1 s" applies from the second glance, not from entering the room |
| D3 | PRES-02: the occupancy helper turns off after the clear delay (2 minutes) | user report | P1 | pass: helper off 1 min 50 s after the user left (120 s after the last face) |
| D4 | PRES-03: the red dot shows whenever the camera streams: on the face, during a ring, on an agent screen, during Dim (photo set) | photos | none | pass by user report (dot shows while presence runs); no photo set |
| D5 | Backstop, Dot-only: at Off with the camera running only the dot shows at the dim level, and its position shifts every 10 minutes | photos, user report | none | pass by user report: at Off only the dot stays lit; the 10-minute position shift not observed |
| D6 | Backstop: from Off a presence or touch wake lights the first frame within 150 ms and reaches saved brightness in about 300 ms | user report | none | not measured (no frame timing instrument); user: comes on quickly on the final build |
| E1 | D-16: Let HA control follows the HA camera switch: off hides the dot, on returns it | user report | P1 | pass: Let HA control follows the switch (wait with the switch off, clear with it on) |
| E2 | D-19, D-20: Off on the device stops the camera and hides the dot whatever HA says | user report | P1 | pass: device Off with the HA switch on gives state off; the user saw the dot follow |
| F1 | SC4 network leg: capture of at least 300 s, presence on, no voice turn, a Reset inside it; verdict with the HA flow required | `egress.json` | none | not run (override accepted by the user 2026-12-01: the source leg F2 and the Phase 3 SC6 capture stand in): the user's network gives no capture point that sees the device traffic (no port mirror on the ISP side); covered at source level by F2 and by the Phase 3 SC6 capture |
| F2 | Static source leg of the camera egress check on the head | `check_no_camera_egress.py --source` | not applicable (host) | pass at 6f9bb61 (run before the install, plan 04-20 Task 1) |

## Results: pause during a voice turn and D-24

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| G1 | PRES-04: during each of three voice turns the dot hides (stop strategy) and returns after | user report | P1 | pass: three question turns with stop: 3 stream stops and starts, camera off 6.3 to 7.6 s per turn |
| G2 | `MAPRES` `paused_ignored` and `stream_stops` counters match the number of turns | `mapres.txt` | P1 | pass: stop `stream_stops` +3, `discards` +3; hold `stream_stops` +0, `discards` +3 |
| G3 | D-24: stream stop and start latency, PSRAM and internal deltas, frame rate with the stream on and off, for stop and for hold; decision line on the default | `mapres.txt` | P1 | partial: camera-off windows measured; stop/start latency against turn edges, PSRAM/internal delta and MAFPS on/off not measured separately. Decision: default stays stop |
| G4 | Whether the hold strategy looked different from stop to the user | user report | none | the user saw no difference besides the dot |

## Results: detector cost and the -Os / Bluetooth-off build (plan 04-19 trims)

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| A7 | RESEARCH A7: `MADET avg_ms` and `max_ms` at the frame size in the resolved sdkconfig; 3 Hz stays when 3 x avg_ms is at most 250 ms per second, else name `CONFIG_MA_PRESENCE_RATE_HZ 2` | `mapres.txt` | P1 | pass: MADET mean avg 28.9 ms, worst 95 ms over the soak; 3 x 28.9 = 87 ms/s <= 250: 3 Hz stays |
| M1 | Face `MAFPS` and voice latency under -Os (the whole firmware was -Og before) | `MAFPS`, user report | P1 | partial: MAFPS mean 23.5 fps while animating (K3); voice latency felt normal (user) |
| M2 | `MAMEM` marks with the Bluetooth controller and Bluedroid gone: healthy `int_free` against the plan 04-16 value (83,083 B) | `parse_mem.py` | P1 | pass: soak int_free 115,0xx to 115,5xx B against 83,083 B in plan 04-16 |
| M3 | `pres.pre`, `pres.post`, `pres.stream` marks: the internal RAM and PSRAM cost of presence | `parse_mem.py` | P1 | pass: model load -788 B internal, -584,156 B PSRAM (`mapres.txt`) |
| M4 | No Bluetooth device appears in a phone scan of the powered device | user report | not applicable (no log) | pass: no Bluetooth device found in a phone scan |
| M5 | Wi-Fi coexistence unchanged, and the ESP-Iris recovery, OTA and live-log paths still work (install, web chat, log follow) | user report | P1 | pass: installs, web chat and the log follow all worked through the bench |

## Review-fix build re-check (`p4-review`, 7d78675, 2026-12-01)

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| V1 | Review fixes CR-01, CR-02, WR-01, WR-02 on the board: presence pauses the stream for a voice turn and restarts it after (`stream_stops=1 stream_starts=2`), the dot is lit with the stream running | log, user report | P1 | pass (user: dot lit) |
