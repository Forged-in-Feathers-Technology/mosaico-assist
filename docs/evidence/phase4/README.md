# Phase 4: evidence index

Phase 4 is satellite services, agent screens and presence. This page indexes the board evidence
per roadmap success criterion. A row says pass, fail with what was seen, or not run with why; a
failed or unmeasured item stays as such. No device identifier, address, URL, entity name, key or
token is recorded under this directory.

| directory | content |
| --- | --- |
| `probe/` | the Home Assistant entity-stream and template probe (plan 04-01) |
| `satellite/` | the satellite bench of plan 04-16 (adoption, announce, timers, questions, peer rule, sleep stages) |

| success criterion | evidence | result |
| --- | --- | --- |
| SC1: Home Assistant discovers the device, the user adopts it, an Assist satellite entity appears, `assist_satellite.announce` plays | `satellite/README.md` legs B, C, D | pass (2026-11-30, p4-16-fix) |
| SC2: a timer shows a countdown and rings at zero; a question through the documented helper script speaks its prompt and captures the answer | `satellite/README.md` legs E, F, G (timer half and question half) | timer half pass on p4-16-fix (tap-to-stop ring open); question half not run |
| SC3: the agent draws a screen, it returns to the face when its time box ends, a press or tap reclaims it | plan 04-20 | pending (not in plan 04-16) |
| SC4: walking up wakes the screen, an occupancy helper flips, the camera dot shows, a capture shows no camera frames leaving the device | plan 04-20 | pending (not in plan 04-16) |
| SC5: presence pauses during voice turns and a one-hour soak completes without heap failure | plan 04-20 | pending (not in plan 04-16) |
