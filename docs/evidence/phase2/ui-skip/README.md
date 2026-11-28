# Phase 2: the vendor-UI skip build on the board (plan 02-05, D-07)

Status: pending (plan 02-05 Task 2). This page is the comparison frame written before the board
session; Task 3 fills the skip-build column and the verdict from the user's captures.

Build under test: `p2-04-face`, the `.irisfw` bundle built from the plan 02-04 Task 1 commit
(`3cbe3e5`) with `CONFIG_MA_FACE_SKIP_VENDOR_UI=y` and `CONFIG_MA_FACE_OWN_AI_BUTTON=y`. The pure
face model added by 02-04 Task 2 is not in this bundle (host-tested only). The bundle passed
`guard.py check-manifest` (four components, partition table equal to the dump) before the user
installed it. Device ID, Boot ID, MAC, USB serial and addresses are not recorded here.

## Comparison with Phase 1

Phase 1 numbers are the unmodified product build with the vendor UI started
(`docs/evidence/baseline/`, plan 01-09). Values are bytes. The skip column is filled by Task 3.

| item | Phase 1 (vendor UI) | skip build, boot 1 | skip build, boot 2 |
| --- | --- | --- | --- |
| `ui.pre` to `ui.post` d_int_free | -35,840 | pending (plan 02-05 Task 2) | pending (plan 02-05 Task 2) |
| `ui.pre` to `ui.post` d_int_largest | -32,768 | pending (plan 02-05 Task 2) | pending (plan 02-05 Task 2) |
| `face.pre` to `face.post` d_int_free | not applicable (no `ma_face`) | pending (plan 02-05 Task 2) | pending (plan 02-05 Task 2) |
| `face.pre` to `face.post` d_int_largest | not applicable | pending (plan 02-05 Task 2) | pending (plan 02-05 Task 2) |
| `healthy` int_free | 92,207 | pending (plan 02-05 Task 2) | pending (plan 02-05 Task 2) |
| `healthy` int_largest | 31,744 | pending (plan 02-05 Task 2) | pending (plan 02-05 Task 2) |
| `healthy` dma_free | 60,371 | pending (plan 02-05 Task 2) | pending (plan 02-05 Task 2) |
| `crash_count` after the boots | 0 | pending (plan 02-05 Task 2) | pending (plan 02-05 Task 2) |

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

## Verdict

pending (plan 02-05 Task 2)
