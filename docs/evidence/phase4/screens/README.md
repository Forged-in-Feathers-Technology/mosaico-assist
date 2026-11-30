# Phase 4: agent screens bench (plan 04-20, roadmap SC3)

Status: prepared before the install. Every row below is pending until the user's reply to the plan 04-20
checkpoint; plan 04-20 Task 3 fills each from that reply and the parsed logs. A failed leg stays failed.
Photos show the device screen only (no person), stay in the local evidence directory and are described
here in words; no image is tracked.

No device identifier, address, URL, entity name, pipeline name, key or token is recorded here.

Candidate: the pinned build `p4-19-pres` at commit `6f9bb61`, which is the head of the branch (the
plan 04-20 gates ran green on that commit; nothing after it changes firmware).

Log path column: P1 (ESP-Iris live follow), P2 (UART0 primary console through a USB-UART adapter) or
none. A row whose log-derived part had no carrying path is recorded INCOMPLETE with the reason.

## Analysers and commands

| step | command |
| --- | --- |
| scrub a raw log | `python3 tools/ci/scrub.py --mode serial` over the local log, then `python3 tools/ci/scrub.py --check <file>` |
| parse memory marks | `python3 tools/ci/parse_mem.py <scrubbed log>` |
| tracked-file check | `python3 tools/ci/check_scrub.py` |

## Results

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| A1 | Install of `p4-19-pres` succeeds, the device boots healthy, one announce and one timer from plan 04-16 still work (leg A) | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| B1 | SC3, UI-04: web chat asks for a text screen; it appears and returns to the face when its time box ends (leg B) | user report, photo, `MASCR` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| B2 | SC3: a list of four items | user report, photo | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| B3 | SC3: a number, 21.5 degrees on a gauge from 0 to 40 | user report, photo | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| B4 | SC3: a chart of 12 numbers | user report, photo | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| B5 | SC3: a Homie screen with a caption | user report, photo | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| B6 | D-25: the small Homie mark is in the title row of every kind, clear of the chip and the title | photos | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| B7 | UI-05, D-11: a tap on a screen returns to the face sooner | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| B8 | UI-05, D-12: an AI-button press on a screen returns the face and starts listening at once | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| C1 | SC3 voice: "show me a shopping list with milk, eggs and bread" shows the list while the answer plays (leg C) | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| C2 | The agent really calls `screen_show` from a voice request (the voice prompt does not mention screens) | user report, `MASCR` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| C3 | D-10: a web-chat screen request during an announcement is answered busy | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| C4 | RESEARCH Pitfall 10: a Lua `display.open` from web chat while the face holds the display fails cleanly, the face stays up | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| C5 | Homie returns to the face after a Homie screen closes during a voice turn | user report, `MAFACE objects=` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| C6 | An agent screen requested while the screen is Dim or Off wakes it to full brightness; the chip and the camera dot stay above the screen | user report, photo | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| C7 | `scr.show` / `scr.hide` memory marks per kind: no internal-free growth over many screens; `MAFACE objects=` unchanged afterwards | `parse_mem.py` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| K1 | Backstop: each of the five widgets with a typical payload (21.5 C, list of 4, chart of 12 points, 200-character recipe text, Homie with caption) fits its body zone, no clipping or overlap, nothing below y 448 | photos | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| K2 | Backstop: maximum-length strings in the chip, ring, card, list rows and Layout N never overflow or collide with the chip or the dot | photos | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| K3 | Backstop: face animation at least 30 fps during Homie speaking and the ring wobble (MAFPS lines under -Os) | `MAFPS` lines | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| K4 | Backstop: a chart reads correctly (line colour from the series, no default theme divisions); a list of 6 with 8-character values truncates labels, not values | photos | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| I1 | Vibe Mode is still entered by holding AI at reset after the install (leg I) | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |

## Open items carried from plan 04-16, re-checked here

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| R1 | D-07: a TAP on the ring view stops a ringing timer (it did not on p4-16-fix; the AI press did). Whether the face logs anything on the tap is noted from the capture | user report, log | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| R2 | HA-06 answered: the `mosaico_ask` script speaks its prompt, listens, and the answer is in the script response | user report, `MAHA q_in q_out` | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| R3 | HA-06 silent: "Didn't hear anything", empty answer | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| R4 | HA-06 muted: the prompt plays, no listening, empty answer | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
| R5 | HA-06 third prompt: during a turn, the first is asked, the third replaces the second, which gets an empty answer | user report | pending (plan 04-20 Task 2) | pending (plan 04-20 Task 2) |
