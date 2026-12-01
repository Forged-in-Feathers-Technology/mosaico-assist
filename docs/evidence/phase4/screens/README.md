# Phase 4: agent screens bench (plan 04-20, roadmap SC3)

Status: results recorded 2026-12-01 from the plan 04-20 bench (agent-driven where possible: HA REST/WebSocket
with the non-admin bench token, the device web API and the ESP-Iris live log; the user did the physical legs).
A failed leg stays failed; "not run" says why.

No device identifier, address, URL, entity name, pipeline name, key or token is recorded here.

Candidates: the bench began on `p4-19-pres` (`6f9bb61`) and moved through mid-bench fixes: 143adb5 (tap
diagnostics), 20c2cde (touch IRQ), a43e60a/22d7567 (presence PPA convert), 8e3aa93 (orientation diagnostic),
068f26c (4:3 crop), 3037008 (run survives misses), a73659b (wake on first face). The final legs (D wake, Q muted,
I, H soak) ran on `p4-20-wake` at `a73659b`; 37f4cf7 after it changes only the soak checker.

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
| A1 | Install of `p4-19-pres` succeeds, the device boots healthy, one announce and one timer from plan 04-16 still work (leg A) | user report | P1 | pass: installs of p4-20-touch through p4-20-wake boot healthy; announcements and timers work (soak: 7 announces, 2 rings) |
| B1 | SC3, UI-04: web chat asks for a text screen; it appears and returns to the face when its time box ends (leg B) | user report, photo, `MASCR` | P1 | pass: web chat text screen shown (`MASCR shown=1`), returns to the face at the end of its time (`expired`) |
| B2 | SC3: a list of four items | user report, photo | P1 | pass: list of four shown (`MASCR shown=2`); user: fits |
| B3 | SC3: a number, 21.5 degrees on a gauge from 0 to 40 | user report, photo | P1 | pass: gauge 21.5 of 0 to 40 shown; user: fits |
| B4 | SC3: a chart of 12 numbers | user report, photo | P1 | pass: chart of 12 values shown (`MASCR shown=4`); user: fits |
| B5 | SC3: a Homie screen with a caption | user report, photo | P1 | pass: Homie screen with caption shown (`MASCR shown=5`); user: fits |
| B6 | D-25: the small Homie mark is in the title row of every kind, clear of the chip and the title | photos | none | pass by user report (each screen fits); no photo set taken: `iris screenshot` fails while the vendor UI is skipped |
| B7 | UI-05, D-11: a tap on a screen returns to the face sooner | user report | P1 | pass on `p4-review` (7d78675): a tap on a list screen closes it at once (`MATOUCH taps=1 fwd=1`, `MASCR dismissed=1`); user confirmed |
| B8 | UI-05, D-12: an AI-button press on a screen returns the face and starts listening at once | user report | P1 | pass on `p4-review`: the press closed the screen (`MASCR dismissed=2`) and opened capture 252 ms later (`MALAT capture_open=252`, `MAPRIV presses=1 turns=1`) |
| C1 | SC3 voice: "show me a shopping list with milk, eggs and bread" shows the list while the answer plays (leg C) | user report | none | pass by user report ("everything worked") |
| C2 | The agent really calls `screen_show` from a voice request (the voice prompt does not mention screens) | user report, `MASCR` | none | pass by user report |
| C3 | D-10: a web-chat screen request during an announcement is answered busy | user report | none | pass by user report |
| C4 | RESEARCH Pitfall 10: a Lua `display.open` from web chat while the face holds the display fails cleanly, the face stays up | user report | none | pass by user report |
| C5 | Homie returns to the face after a Homie screen closes during a voice turn | user report, `MAFACE objects=` | P1 | pass: `MAFACE objects=30` printed at boot (first time this line appears; the 04-16 open item) |
| C6 | An agent screen requested while the screen is Dim or Off wakes it to full brightness; the chip and the camera dot stay above the screen | user report, photo | none | not run separately |
| C7 | `scr.show` / `scr.hide` memory marks per kind: no internal-free growth over many screens; `MAFACE objects=` unchanged afterwards | `parse_mem.py` | P1 | pass within the soak: 10 agent screens in the hour, internal free flat after warm-up (`soak/mamem.txt`) |
| K1 | Backstop: each of the five widgets with a typical payload (21.5 C, list of 4, chart of 12 points, 200-character recipe text, Homie with caption) fits its body zone, no clipping or overlap, nothing below y 448 | photos | none | pass by user report (fit); no photos |
| K2 | Backstop: maximum-length strings in the chip, ring, card, list rows and Layout N never overflow or collide with the chip or the dot | photos | none | not run (no screenshots without the vendor UI) |
| K3 | Backstop: face animation at least 30 fps during Homie speaking and the ring wobble (MAFPS lines under -Os) | `MAFPS` lines | P1 | fail: MAFPS during animation over the soak mean 23.5 fps (range under 1 to 54) against 30; Phase 2 carry-over |
| K4 | Backstop: a chart reads correctly (line colour from the series, no default theme divisions); a list of 6 with 8-character values truncates labels, not values | photos | none | not run |
| I1 | Vibe Mode is still entered by holding AI at reset after the install (leg I) | user report | P1 | pass: AI held at Reset enters Vibe Mode ("Vibe Mode firmware is ready" in the log), Reset returns; the face shows and HA reconnects |

## Open items carried from plan 04-16, re-checked here

| id | what | source | Log path | result |
| --- | --- | --- | --- | --- |
| R1 | D-07: a TAP on the ring view stops a ringing timer (it did not on p4-16-fix; the AI press did). Whether the face logs anything on the tap is noted from the capture | user report, log | P1 | pass after fix 20c2cde: no touch had reached the face since Phase 2 (the vendor GSP hub owned the CST9217 IRQ); after the fix the ring tap stops the ring (`taps=1 ring_stops=1`), swipe up works |
| R2 | HA-06 answered: the `mosaico_ask` script speaks its prompt, listens, and the answer is in the script response | user report, `MAHA q_in q_out` | P1 | pass: the question script spoke its prompt, the spoken answer came back in the script response |
| R3 | HA-06 silent: "Didn't hear anything", empty answer | user report | P1 | pass: silent gives an empty answer |
| R4 | HA-06 muted: the prompt plays, no listening, empty answer | user report | P1 | pass: muted, the prompt plays with no chime, the answer is empty after about 6 s |
| R5 | HA-06 third prompt: during a turn, the first is asked, the third replaces the second, which gets an empty answer | user report | P1 | pass: three prompts during a turn: 1 and 3 spoken, 2 replaced and answered empty |
