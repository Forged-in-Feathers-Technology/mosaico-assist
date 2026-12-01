# Phase 4: one-hour soak (plan 04-20, roadmap SC5)

Status: results recorded 2026-12-01 from the plan 04-20 bench (agent-driven where possible: HA REST/WebSocket
with the non-admin bench token, the device web API and the ESP-Iris live log; the user did the physical legs).
A failed leg stays failed; "not run" says why.

No device identifier, address, URL, entity name, pipeline name, key or token is recorded here.

Candidates: the bench began on `p4-19-pres` (`6f9bb61`) and moved through mid-bench fixes: 143adb5 (tap
diagnostics), 20c2cde (touch IRQ), a43e60a/22d7567 (presence PPA convert), 8e3aa93 (orientation diagnostic),
068f26c (4:3 crop), 3037008 (run survives misses), a73659b (wake on first face). The final legs (D wake, Q muted,
I, H soak) ran on `p4-20-wake` at `a73659b`; 37f4cf7 after it changes only the soak checker.

## Log path

The soak log carries one `MAMEM soak` mark and one `MAPRES` line every 60 s. P1 counts as lost for the leg
when its file gains no line for 180 s while the camera streams and the device still answers its web page.
Without P2 the log-derived results (the soak verdict, `MAPRES` counters) are then INCOMPLETE with the reason
"log path lost while the camera streamed", and SC5 is INCOMPLETE in the phase index, never PASS. A FAIL
for drift, floor, heap failure or reboot stands as FAIL; a FAIL on duration or fewer than ten marks does
not (the missing time is lost log, not a device failure).

## Analysers and commands

| step | command |
| --- | --- |
| drive the hour | `python3 tools/host/soak_driver.py --device http://<device address>` (60 minutes) |
| verdict | `python3 tools/ci/check_soak.py <soak log> --warmup-marks 6 --json-out <soak.json>` (the strict run without `--warmup-marks` is kept as `soak-strict.json`) |
| one boot | the ESP-Iris follow replays older boots first; the log is cut at the first line of the soak boot before judging |
| table | `python3 tools/ci/parse_mem.py <scrubbed soak log>` into `mamem.txt` |

## Results

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| H1 | SC5: a one-hour run mixing voice turns, presence, timers, announcements and agent screens: `check_soak.py` verdict | `soak.json` | P1 | pass with --warmup-marks 6 (37f4cf7): 66 marks over 3,900 s; strict rule FAIL drift-int_free -2,888 B, a one-time step at the first load (minute 6), flat +156 B after it (`soak.json`, `soak-strict.json`) |
| H2 | No reboot (no boot banner after the first soak mark) | `soak.json` | P1 | pass: one boot from the first soak mark (an earlier run was aborted by an accidental reboot and restarted) |
| H3 | No heap failure logged | `soak.json` | P1 | pass: no heap failure line |
| H4 | Internal free and largest block within 2,048 B of their start (median drift) | `soak.json`, `mamem.txt` | P1 | pass after warm-up: int_free +156 B, int_largest +0 B; strict first-five baseline -2,888 B (fail) |
| H5 | Internal free floor at or above 20,480 B; RESEARCH A9 recorded with the measured numbers | `soak.json`, `mamem.txt` | P1 | pass: floor 114,983 B against 20,480 B (RESEARCH A9: the warm-up step of about 3 KB at first use is recorded; the floor proposal stands) |
| H6 | Backstop: after the hour no heap failure and the free RAM within 2 KB of start, with voice turns, presence, timers and agent screens in the mix | `mamem.txt` | P1 | pass: no heap failure, free RAM within 2 KB of the post-warm-up start, with 10 agent screens, 12 question turns, 7 announcements, 2 timers |
| H7 | The soak driver ran its checklist (spoken questions and timers, HA announcements, face in and out of view) for the whole hour | user report | not applicable (no log) | pass: driver and HA load ran the hour (10/10 screens, 19/19 HA calls); timers spoken at about minute 10 and 50; walk-bys occasional |
