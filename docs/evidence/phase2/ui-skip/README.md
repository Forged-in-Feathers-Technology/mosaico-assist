# Phase 2: the vendor-UI skip build on the board (plan 02-05, D-07)

Status: done (plan 02-05 Task 3). The skip-build columns and the verdict come from the user's board
session and the two scrubbed boot logs. Tables: `boot1.mamem.txt`, `boot2.mamem.txt` (parse_mem.py).

Build under test: `p2-04-face`, the `.irisfw` bundle built from the plan 02-04 Task 1 commit
(`3cbe3e5`) with `CONFIG_MA_FACE_SKIP_VENDOR_UI=y` and `CONFIG_MA_FACE_OWN_AI_BUTTON=y`. The pure
face model added by 02-04 Task 2 is not in this bundle (host-tested only). The bundle passed
`guard.py check-manifest` (four components, partition table equal to the dump) before the user
installed it. Device ID, Boot ID, MAC, USB serial and addresses are not recorded here.

## Comparison with Phase 1

Phase 1 numbers are the unmodified product build with the vendor UI started
(`docs/evidence/baseline/`, plan 01-09). Values are bytes. 

| item | Phase 1 (vendor UI) | skip build, boot 1 | skip build, boot 2 |
| --- | --- | --- | --- |
| `ui.pre` to `ui.post` d_int_free | -35,840 | -17,088 | -17,084 |
| `ui.pre` to `ui.post` d_int_largest | -32,768 | -16,384 | -16,384 |
| `face.pre` to `face.post` d_int_free | not applicable (no `ma_face`) | -20,164 | -20,160 |
| `face.pre` to `face.post` d_int_largest | not applicable | -24,576 | -24,576 |
| `healthy` int_free | 92,207 | 111,943 (+19,736) | 111,955 (+19,748) |
| `healthy` int_largest | 31,744 | 47,104 (+15,360) | 43,008 (+11,264) |
| `healthy` dma_free | 60,371 | 80,107 (+19,736) | 80,119 (+19,748) |
| `crash_count` after the boots | 0 | no crash seen in the log (see below) | no crash seen in the log (see below) |

In the skip build the `ui.pre` to `ui.post` span contains the `face.pre` to `face.post` span (the
face allocates its LVGL screen and display session between those two marks), so the span is the
whole UI cost of the skip build: about half of the Phase 1 cost.

The Phase 1 UI start cost is an upper bound on what the skip recovers (RESEARCH D-07 finding,
point 4): `ma_face` itself allocates an LVGL screen and a display session, so the net gain is the
`healthy` difference, not the `ui.pre` to `ui.post` difference alone.

## D-07 pass rules

D-07 is confirmed only if all three hold on the board:

1. The build reaches the `healthy` mark on two separate boots with `crash_count` 0 and no
   self-reboot, and the user sees the idle eyes.
2. Holding AI while pressing Reset enters Vibe Mode, and the board returns to the skip build
   afterwards (FND-03 still holds).
3. The scrubbed boot logs contain no `abort()`, `Guru Meditation`, `assert failed` or
   `ESP_ERROR_CHECK failed` from the `mosaic_ui_*` calls that `main.c` still makes with the
   vendor UI never started (Research A12).

If any of the three fails, `CONFIG_MA_FACE_SKIP_VENDOR_UI` defaults to `n` (D-08) and the reason
is written here. Otherwise the default stays `y`.

## Evidence for the three rules

| rule | result |
| --- | --- |
| 1. `healthy` on two boots, no self-reboot, idle eyes | Both boots reach `face.pre`, `face.post`, `ui.pre`, `ui.post` and `healthy`. The install exited 0. The user saw the idle eyes. The only restart was the planned one right after the install (`system update committed; restart scheduled`, a single time); no unprompted reboot while idle. Neither scrubbed boot log has a panic, backtrace, task watchdog, rollback or `E (...)` line. |
| 2. Vibe Mode round trip | The user held AI, pressed Reset, entered Vibe Mode, and left it back to the skip build. |
| 3. No crash strings from the `mosaic_ui_*` calls | `abort()`, `Guru Meditation`, `assert failed` and `ESP_ERROR_CHECK failed`: 0 matches in both scrubbed logs (and in the raw logs). |

Notes on how the boots were cut. Each snapshot holds the ring buffer, not one clean boot. Boot 1 is
the snapshot from the line after the vendor's restart message to its end. Boot 2 is the snapshot
from the second boot's first line (after a `log buffer overflow` marker, timestamps restart) to its
end; the first boot's tail before it was dropped by position. The firmware replays its last 48
marks once, so `seq` 0 to 9 of each boot come from that replay; parse_mem.py drops the repeated
lines (8 each). The `crash_count` row records only that no crash line appears and that the user saw
one planned restart; `guard.py iris-status` was not run again after the capture, so the value 0 is
not re-measured here. Boot 2 `healthy` int_largest is 4,096 bytes below boot 1 (one heap block
difference after the Wi-Fi and claw marks); both stay well above Phase 1.

## Verdict

D-07 confirmed. All three rules hold on the board, and the skip build frees 19,736 to 19,748 bytes
of internal RAM at `healthy` (and 11,264 to 15,360 bytes of the largest internal block) against
Phase 1. `CONFIG_MA_FACE_SKIP_VENDOR_UI` stays `default y` in `components/ma_face/Kconfig`
(unchanged); `CONFIG_MA_FACE_OWN_AI_BUTTON` stays `default y`. Plans 02-09 to 02-11 can assume the
vendor UI is not started and `ma_face` owns the idle screen.

PR-03 readiness (Home Assistant HTTPS address and Piper pipeline for the WAV and HTTPS legs): yes.
