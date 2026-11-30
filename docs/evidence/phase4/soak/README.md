# Phase 4: one-hour soak (plan 04-20, roadmap SC5)

Status: prepared before the install. Every row below is pending until the user's reply to the plan 04-20
checkpoint; plan 04-20 Task 3 fills each from that reply and the parsed log. A failed leg stays failed.

No device identifier, address, URL, entity name, pipeline name, key or token is recorded here.

Candidate: the pinned build `p4-19-pres` at commit `6f9bb61`.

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
| verdict | `python3 tools/ci/check_soak.py <soak log> --json-out <soak.json>` |
| table | `python3 tools/ci/parse_mem.py <scrubbed soak log>` into `mamem.txt` |

## Results

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| H1 | SC5: a one-hour run mixing voice turns, presence, timers, announcements and agent screens: `check_soak.py` verdict | `soak.json` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| H2 | No reboot (no boot banner after the first soak mark) | `soak.json` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| H3 | No heap failure logged | `soak.json` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| H4 | Internal free and largest block within 2,048 B of their start (median drift) | `soak.json`, `mamem.txt` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| H5 | Internal free floor at or above 20,480 B; RESEARCH A9 recorded with the measured numbers | `soak.json`, `mamem.txt` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| H6 | Backstop: after the hour no heap failure and the free RAM within 2 KB of start, with voice turns, presence, timers and agent screens in the mix | `mamem.txt` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| H7 | The soak driver ran its checklist (spoken questions and timers, HA announcements, face in and out of view) for the whole hour | user report | not applicable (no log) | pending (plan 04-20 Task 2) |
