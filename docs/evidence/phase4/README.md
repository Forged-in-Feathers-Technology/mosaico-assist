# Phase 4: evidence index

Phase 4 is satellite services, agent screens and presence. This page indexes the board evidence
per roadmap success criterion. A row says pass, fail with what was seen, or not run with why; a
failed or unmeasured item stays as such. No device identifier, address, URL, entity name, key or
token is recorded under this directory.

| directory | content |
| --- | --- |
| `probe/` | the Home Assistant entity-stream and template probe (plan 04-01) |
| `satellite/` | the satellite bench of plan 04-16 (adoption, announce, timers, questions, peer rule, sleep stages) |
| `screens/` | the agent screens bench of plan 04-20 (the five kinds, reclaim, voice request, Pitfall 10, layout backstops) |
| `presence/` | the presence bench of plan 04-20 (wake, helpers, dot, Let HA control, camera egress capture, pause during turns, D-24, detector cost, -Os and Bluetooth-off re-checks) |
| `soak/` | the one-hour soak of plan 04-20 |

| success criterion | evidence | result |
| --- | --- | --- |
| SC1: Home Assistant discovers the device, the user adopts it, an Assist satellite entity appears, `assist_satellite.announce` plays | `satellite/README.md` legs B, C, D | pass (2026-11-30, p4-16-fix) |
| SC2: a timer shows a countdown and rings at zero; a question through the documented helper script speaks its prompt and captures the answer | `satellite/README.md` legs E, F, G (timer half and question half) | timer half pass on p4-16-fix (tap-to-stop ring open); question half not run |
| SC3: the agent draws a screen, it returns to the face when its time box ends, a press or tap reclaims it | `screens/README.md` rows B1 to B8, C1 to C7 | pending (plan 04-20 Task 2) |
| SC4: walking up wakes the screen, an occupancy helper flips, the camera dot shows, a capture shows no camera frames leaving the device | `presence/README.md` rows D0 to F2, `presence/egress.json` | pending (plan 04-20 Task 2) |
| SC5: presence pauses during voice turns and a one-hour soak completes without heap failure | `presence/README.md` rows G1 to G4, `soak/README.md`, `soak/soak.json` | pending (plan 04-20 Task 2) |

## Requirements

| requirement | evidence | result |
| --- | --- | --- |
| HA-03 | `satellite/README.md` B1 to B3 | pass (plan 04-16) |
| HA-04 | `satellite/README.md` E1 to E4; tap-to-stop re-check `screens/README.md` R1 | timers pass, tap-to-stop open; pending (plan 04-20 Task 2) |
| HA-05 | `satellite/README.md` C1, D1, D2; smoke check `screens/README.md` A1 | pass (plan 04-16); pending (plan 04-20 Task 2) |
| HA-06 | `satellite/README.md` G1 to G4 (not run); `screens/README.md` R2 to R5 | pending (plan 04-20 Task 2) |
| UI-04 | `screens/README.md` B1 to B6, C1, C2, K1 to K4 | pending (plan 04-20 Task 2) |
| UI-05 | `screens/README.md` B7, B8, C3 | pending (plan 04-20 Task 2) |
| PRES-01 | `presence/README.md` D1, D4, E2, F1 | pending (plan 04-20 Task 2) |
| PRES-02 | `presence/README.md` D2, D3, E1 | pending (plan 04-20 Task 2) |
| PRES-03 | `presence/README.md` D4, D5 | pending (plan 04-20 Task 2) |
| PRES-04 | `presence/README.md` G1 to G4; `soak/README.md` H1 to H6 | pending (plan 04-20 Task 2) |
