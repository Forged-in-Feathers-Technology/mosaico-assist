# Vibe Mode evidence (FND-03, plan 01-17)

Vibe Mode is the retained recovery firmware at `0x20000`. Version observed: **0.4.1** by every route below. Read from the board with
`tools/board/guard.py` (read-only status) and by the user at the screen. No serial, MAC or network name appears here.

## Software route (`guard.py enter-vibe` and `leave-vibe`)

| date | when | result |
| --- | --- | --- |
| 2026-11-25 | after the dump (plan 01-08) | the board came up in Vibe Mode by itself; `iris-status` `recovery`, `vibe-mode` 0.4.1, crash 0 |
| 2026-11-25 | after the baseline and the probe install (01-09), twice | `enter-vibe` gives `recovery` (0.4.1), `leave-vibe` gives `normal`, same Device ID, new Boot ID each time |
| 2026-11-25 | after the restore of the 01-13 spike | `enter-vibe` gives `recovery`, `leave-vibe` gives `normal`; `Mosaico-Claw` 0.8.1 `normal` crash 0 |
| 2026-11-26 | after the browser flash (this plan) | `leave-vibe` from the board's button-opened Vibe Mode gave `normal`; then `enter-vibe` gave `recovery` and `leave-vibe` gave `normal`; `iris-status` `Mosaico-Claw` 0.8.1 `normal`, crash 0 |

## AI-button route (hold AI, press Reset)

| date | when | result |
| --- | --- | --- |
| 2026-11-26 | after the browser flash, by the user | Vibe Mode appeared, version 0.4.1 (user, verbatim "vibe mode, 0.4.1"). The board stayed in Vibe Mode until `leave-vibe` returned it to `normal` |

This route was not run before the browser flash in this project; the first button check is the one above. The earlier state of Vibe Mode is
covered by the software rows and by the unchanged partition table hash.

## Before and after the browser flash

| check | before (baseline, 01-08 and 01-09) | after (2026-11-26) |
| --- | --- | --- |
| running firmware | `Mosaico-Claw` 0.8.1 `normal` (0.8.0 before 01-09) | `Mosaico-Claw` 0.8.1 `normal`, `crash_count` 0, `reset_reason` 1 |
| partition table sha256 | `637a8e4a...` | `637a8e4a...` (equal) |
| Vibe Mode 0.4.1 by software | yes | yes |
| Vibe Mode 0.4.1 by AI button | not tried | yes |

The flash needed one manual power cycle (see `spikes/07-web-flasher/DECISION.md`); Vibe Mode itself was not lost.
