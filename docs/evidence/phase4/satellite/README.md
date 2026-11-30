# Phase 4: satellite bench results (plan 04-16)

Status: pending. The user runs the bench on the Vision Combo Kit and their Home Assistant; each row is filled
from the user's reply and the parsed logs (plan 04-16 Task 3). A failed leg stays failed.

No device identifier, address, URL, entity name, pipeline name, key or token is recorded here.

Candidate: pinned build `p4-17-cap` at commit `b333bbb` (the head of the branch after plan 04-17; the
plan named the earlier `p4-15-link` bundle, which no longer matches the head).

## Files this page links

| file | content |
| --- | --- |
| `mawyo.txt` | MAWYO lines: accepts, refused_peer, refused_full, conns |
| `masat.txt` | MASAT and MAHA lines, the `audio ready` line, MAFACE and MAFPS lines |
| `mamem.txt` | `parse_mem.py` table of the boot with the Phase 3 healthy values beside it |

## Results

| id | what | source | result |
| --- | --- | --- | --- |
| A1 | Install of the bundle succeeds and the device boots (leg A) | `mamem.txt` (boot) | pending (plan 04-16 Task 2) |
| A2 | Mixer track rate from the boot line `audio ready: track N Hz` (RESEARCH A6) | `masat.txt` | pending (plan 04-16 Task 2) |
| A3 | Internal RAM: healthy, wyo.pre, wyo.post, wyo.lis.pre/post, wyo.conn, sat.pre/sat.post, overlay.pre/post, beside the Phase 3 healthy values (93,255 B free, 31,744 B largest) | `mamem.txt` | pending (plan 04-16 Task 2) |
| A4 | Face budget: `MAFACE objects=` at most 40, MAFPS at least 30 during the ring wobble, overlay.pre/post `int_free` change at most 3 KB | `masat.txt`, `mamem.txt` | pending (plan 04-16 Task 2) |
| B1 | HA-03: stock Home Assistant discovers the device and the user adopts it; an Assist satellite entity appears (leg B) | `mawyo.txt` | pending (plan 04-16 Task 2) |
| B2 | Wizard connectivity test result with the HA debug-log cause on failure (RESEARCH A1; an HA-side cause is recorded as an HA configuration item) | user report | pending (plan 04-16 Task 2) |
| B3 | The Local address resolves (a `.local` name, else an IP address was entered), and `esp_iris` and the MCP mDNS lookup still resolve after the mDNS hostname change | `mawyo.txt`, user report | pending (plan 04-16 Task 2) |
| C1 | HA-05: `assist_satellite.announce` plays on the speaker with the Announcement layout; the device adds no chime (D-01) (leg C) | `masat.txt` | pending (plan 04-16 Task 2) |
| D1 | D-02: an announce sent during a spoken answer plays after the answer (leg D) | `masat.txt` | pending (plan 04-16 Task 2) |
| D2 | A press during an announcement stops it and starts no turn | `masat.txt` | pending (plan 04-16 Task 2) |
| E1 | HA-04: "set a timer for one minute" is not answered "does not support timers"; the chip counts down; ring view and tone at zero; a press stops the ring without listening (D-08) (leg E) | `masat.txt` | pending (plan 04-16 Task 2) |
| E2 | A named timer shows its name; with three timers the chip shows +2; tapping the chip lists them | user report | pending (plan 04-16 Task 2) |
| E3 | "Add one minute" updates the chip; the UPDATED event's `total_seconds` equals the seconds left (RESEARCH A10) | user report, `masat.txt` | pending (plan 04-16 Task 2) |
| E4 | A timer reaching zero during a voice turn rings after the answer | `masat.txt` | pending (plan 04-16 Task 2) |
| F1 | D-22: the page shows the discovered satellite entity (`satellite_discovered`, A5), or the entity was entered by hand; which one is recorded (leg F) | `masat.txt` (MAHA sat=) | pending (plan 04-16 Task 2) |
| G1 | HA-06: the helpers exist with the exact ids; the documented `mosaico_ask` script speaks its prompt, listens, and the spoken answer is in the script response (leg G) | `masat.txt` (MAHA q_in, q_out) | pending (plan 04-16 Task 2) |
| G2 | Silence returns an empty answer with "Didn't hear anything" (D-04) | user report | pending (plan 04-16 Task 2) |
| G3 | With the microphone muted the prompt plays, no listening starts, the answer is empty | user report | pending (plan 04-16 Task 2) |
| G4 | A prompt sent during a turn, a ring and an announcement waits; a third waiting prompt is answered empty | `masat.txt` | pending (plan 04-16 Task 2) |
| H1 | D-23: a TCP connection to port 10700 from a host that is not the configured Local HA is closed at once and `refused_peer` rises (leg H) | `mawyo.txt` | pending (plan 04-16 Task 2) |
| I1 | RESEARCH Pitfall 8: whether a tap wakes the screen from the Off stage with the panel disabled, and roughly how fast (leg I) | user report | pending (plan 04-16 Task 2) |
| I2 | A tap on a dim or off screen only wakes it; the Dim and Off times move later when Dim is set past Off | user report | pending (plan 04-16 Task 2) |
| I3 | The web page: consent modal on Presence On (Cancel reverts), Save payload keys, status chip after Save | user report | pending (plan 04-16 Task 2) |
| I4 | Saving `presence_mode` (Off, HA) does not drop the Home Assistant session | `masat.txt` | pending (plan 04-16 Task 2) |
| J1 | Vibe Mode is still entered by holding AI at reset after the install (leg J) | user report | pending (plan 04-16 Task 2) |

## Phase 3 reference

Phase 3 healthy mark: 93,255 B internal free, 31,744 B largest free block (`docs/evidence/phase3/README.md`).
