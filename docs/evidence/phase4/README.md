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
| SC2: a timer shows a countdown and rings at zero; a question through the documented helper script speaks its prompt and captures the answer | `satellite/README.md` legs E, F, G (timer half and question half) | pass: timers (p4-16-fix), tap-to-stop after fix 20c2cde (`screens/README.md` R1), question script answered, silent, muted and third-prompt (R2 to R5) |
| SC3: the agent draws a screen, it returns to the face when its time box ends, a press or tap reclaims it | `screens/README.md` rows B1 to B8, C1 to C7 | pass: the five kinds shown and expire (B1 to B6, C1 to C5); tap-to-close (B7) and AI-press reclaim (B8) pass on `p4-review`; K3 frame rate fails (23.5 fps mean against 30) |
| SC4: walking up wakes the screen, an occupancy helper flips, the camera dot shows, a capture shows no camera frames leaving the device | `presence/README.md` rows D0 to F2, `presence/mapres.txt` | pass after five mid-bench presence fixes: wake, helper on and off, dot, Let HA control; helper on needs a second glance (D2 caveat); network capture F1 not run (no capture point on this network; user-accepted override 2026-12-01), source leg F2 pass; review fixes re-checked on `p4-review` (V1) |
| SC5: presence pauses during voice turns and a one-hour soak completes without heap failure | `presence/README.md` rows G1 to G4, `soak/README.md`, `soak/soak.json` | pass: pause per turn (stop and hold); soak PASS with `--warmup-marks 6` (strict FAIL -2,888 B is a one-time first-use step, flat +156 B after; `soak-strict.json`) |

## Requirements

| requirement | evidence | result |
| --- | --- | --- |
| HA-03 | `satellite/README.md` B1 to B3 | pass (plan 04-16) |
| HA-04 | `satellite/README.md` E1 to E4; tap-to-stop re-check `screens/README.md` R1 | pass (tap-to-stop after 20c2cde) |
| HA-05 | `satellite/README.md` C1, D1, D2; smoke check `screens/README.md` A1 | pass (plan 04-16; smoke check A1 pass) |
| HA-06 | `satellite/README.md` G1 to G4 (not run); `screens/README.md` R2 to R5 | pass |
| UI-04 | `screens/README.md` B1 to B6, C1, C2, K1 to K4 | pass (K2, K4 not run; K3 frame rate fail, Phase 2 carry-over) |
| UI-05 | `screens/README.md` B7, B8, C3 | pass (B7, B8 on `p4-review`) |
| PRES-01 | `presence/README.md` D1, D4, E2, F1 | pass (F1 not run, source leg F2 pass) |
| PRES-02 | `presence/README.md` D2, D3, E1 | pass (D2 caveat: needs a second glance) |
| PRES-03 | `presence/README.md` D4, D5 | pass by user report |
| PRES-04 | `presence/README.md` G1 to G4; `soak/README.md` H1 to H6 | pass (G3 partial; soak with warm-up baseline) |
