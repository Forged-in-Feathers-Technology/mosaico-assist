---
spike: 03-ha-payloads
requirement: FND-04
status: GO
decided: 2026-11-25
reason: Design B is the router: worst of 60 runs 420 ms against 2.5 s, A speech cancel unproven; the helper action payload is captured, with 2 whole runs per cell
fallback: none
blocking: none
affects_phases: [3]
versions: {ha: 2026.11.3, websockets: 17.4}
numbers:
  runs_count: 120
  failed_runs_count: 0
  design_a_runs_count: 60
  design_b_runs_count: 60
  design_a_median_ms: 116.2
  design_a_worst_ms: 750.2
  design_b_median_ms: 129.5
  design_b_worst_ms: 420.0
  design_a_row_median_max_ms: 139.4
  design_b_row_median_max_ms: 162.7
  design_a_helper_on_median_ms: 139.4
  design_a_helper_on_worst_ms: 283.1
  design_a_helper_off_median_ms: 108.1
  design_a_helper_off_worst_ms: 155.6
  design_a_unknown_median_ms: 137.4
  design_a_unknown_worst_ms: 750.2
  design_a_nonexistent_median_ms: 106.6
  design_a_nonexistent_worst_ms: 430.4
  design_a_timer_median_ms: 113.8
  design_a_timer_worst_ms: 313.1
  design_a_open_median_ms: 79.0
  design_a_open_worst_ms: 119.7
  design_b_helper_on_median_ms: 162.7
  design_b_helper_on_worst_ms: 184.2
  design_b_helper_off_median_ms: 129.8
  design_b_helper_off_worst_ms: 168.3
  design_b_unknown_median_ms: 151.6
  design_b_unknown_worst_ms: 198.7
  design_b_nonexistent_median_ms: 111.9
  design_b_nonexistent_worst_ms: 420.0
  design_b_timer_median_ms: 101.7
  design_b_timer_worst_ms: 127.3
  design_b_open_median_ms: 117.9
  design_b_open_worst_ms: 344.5
  action_runs_count: 8
  action_design_a_median_ms: 129.8
  action_design_a_worst_ms: 141.9
  action_design_b_median_ms: 138.1
  action_design_b_worst_ms: 186.4
  speech_fetch_after_0s_wait_median_ms: 336.8
  speech_fetch_after_5s_wait_median_ms: 3.6
  state_guard_trips_count: 0
  watched_entities_count: 131
reference_only: {}
evidence:
  - spikes/03-ha-payloads/fixtures/design-a-helper-on.jsonl
  - spikes/03-ha-payloads/fixtures/design-a-helper-off.jsonl
  - spikes/03-ha-payloads/fixtures/design-a-unknown.jsonl
  - spikes/03-ha-payloads/fixtures/design-a-nonexistent.jsonl
  - spikes/03-ha-payloads/fixtures/design-a-timer.jsonl
  - spikes/03-ha-payloads/fixtures/design-a-open.jsonl
  - spikes/03-ha-payloads/fixtures/design-b-helper-on.jsonl
  - spikes/03-ha-payloads/fixtures/design-b-helper-off.jsonl
  - spikes/03-ha-payloads/fixtures/design-b-unknown.jsonl
  - spikes/03-ha-payloads/fixtures/design-b-nonexistent.jsonl
  - spikes/03-ha-payloads/fixtures/design-b-timer.jsonl
  - spikes/03-ha-payloads/fixtures/design-b-open.jsonl
  - spikes/03-ha-payloads/fixtures/text-helper-on.jsonl
  - spikes/03-ha-payloads/fixtures/text-helper-off.jsonl
  - spikes/03-ha-payloads/fixtures/text-unknown.jsonl
  - spikes/03-ha-payloads/fixtures/text-fuzzy.jsonl
  - spikes/03-ha-payloads/fixtures/text-nonexistent.jsonl
  - spikes/03-ha-payloads/fixtures/text-timer.jsonl
  - spikes/03-ha-payloads/fixtures/text-open.jsonl
  - spikes/03-ha-payloads/fixtures/tts-lazy.jsonl
  - spikes/03-ha-payloads/fixtures/action-design-a-helper-on.jsonl
  - spikes/03-ha-payloads/fixtures/action-design-a-helper-off.jsonl
  - spikes/03-ha-payloads/fixtures/action-design-b-helper-on.jsonl
  - spikes/03-ha-payloads/fixtures/action-design-b-helper-off.jsonl
what_would_change_this: a B median over 2.5 s on the device with A's speech cancel proven (unsubscribe_events, not tried), a different agent on the pipeline (an LLM agent answers slower and can act), or more action runs than the 2 per cell captured (the user chose to keep 2)
---

## What was measured

FND-04 sub-items: the payloads Home Assistant returns for six sentences, and the time from
the end of speech to the first byte of the answer, for Design A (one pipeline run, speech to
speech) and Design B (speech to text, `conversation/process`, then speech from text). Home
Assistant 2026.11.3, plain HTTP. The preferred pipeline has three engines: speech-to-text and
text-to-speech by Home Assistant Cloud, the built-in conversation agent; `prefer_local_intents`
is off; the pipeline has no wake word; 3 pipelines exist. Vendor figures: none used.

## How

Each sentence was spoken by Home Assistant's own text-to-speech, converted to 16 kHz mono and
sent at the speed of the audio from this PC (on Home Assistant's subnet, not the device). 10
runs per sentence per design, the design that goes first alternating; `state_guard` around every
run; before Design A heard a file it was transcribed three times and every transcript equalled
the sentence. Method and limits: `README.md`. The numbers come from `scripts/timing.py` on the
committed fixtures.

## Result

Median and worst end of speech to first audio, ms (10 runs each, 0 failed). Home Assistant
caches speech it has made, so most runs are warm; each worst is the cold first run of that
sentence:

| sentence | answer | A median | A worst | B median | B worst |
| --- | --- | --- | --- | --- | --- |
| helper on | error, no_valid_targets | 139 | 283 | 163 | 184 |
| helper off | error, no_valid_targets | 108 | 156 | 130 | 168 |
| unknown sentence | error, no_valid_targets | 137 | 750 | 152 | 199 |
| nonexistent target | error, no_valid_targets | 107 | 430 | 112 | 420 |
| timer, no device | error, failed_to_handle | 114 | 313 | 102 | 127 |
| open question | error, no_intent_match | 79 | 120 | 118 | 345 |

Cold speech costs 300 to 750 ms to fetch; warm speech 3 to 60 ms. B minus A at the median is
5 to 39 ms (timer: minus 12): the two extra round trips are cheap on a LAN. Home Assistant's
own silence detector never ended an utterance here (the end frame did), so its wait is not in
these numbers; it is the same for both designs. The HTTPS delta was not measured.

## Decision

The rule of CONTEXT, unchanged: B unless B's median exceeds 2.5 s and A's speech cancel is
proven. B's highest row median is 163 ms and its worst run 420 ms, so B stands whatever A's
cancel does; `timing.py` returns B with the cancel unproven and with it proven.
A's cancel is not proven. `unsubscribe_events` is not a message the guard allows, so it was
not sent. The other variant was measured: Home Assistant announces speech (tts-end) 0 ms after
it starts (tts-start) and makes it at once. A fetch 5 s after the announcement took 3 to 4 ms
against 296 to 744 ms at once (3 sentences each), so a device that never fetches the URL gets no
audio, but Home Assistant still makes the speech (and spends the Cloud call). In A every
no-match run started a speech run (60 of 60 runs did): Home Assistant speaks its apology.

## For Phase 3 (data, RTR-01 is not changed here)

- A miss is not always `no_intent_match`. The open question gave `no_intent_match`; a
  plain statement ("the parrot sat on the wooden fence") gave `no_valid_targets`; a nonexistent target gave
  `no_valid_targets`; a timer without a device gave `failed_to_handle` (no timer was made).
  A router must hand off on all three codes. Each answer carries speech, and `intent-end` says
  `processed_locally` true on every run.
- Home Assistant matches loosely: "what is the name of my cat" got `action_done` with a date
  answer (fixture text-fuzzy). A hand-off on error codes alone misses such matches.
- The helper rows in the 10-run files (`design-*-helper-*`) were taken while the helper was not
  exposed: Home Assistant answered "not exposed" (`no_valid_targets`), so they time the error
  path. After the user exposed it, the text form and 8 timed runs (`action-design-*`, 2 per
  design and sentence) captured the action: `action_done`, `data.success` holding exactly the
  helper (name, type entity, id), `failed` empty, `processed_locally` true, and the helper's
  state changed as asked in every run. Action runs: A median 130 ms (worst 142), B median 138
  ms (worst 186): the same size as the error answers. The batch planned 10 runs per cell and
  stopped after 8 runs in all: `state_guard` saw one `switch` entity change during a run of
  design A helper-on (16:16:04). The user says it was one switch, turned off by the user, and
  Home Assistant's logbook says it was triggered by the device, so the cause is outside the
  spike. It also shows that the guard sees a real change in this home. Nothing was undone and the
  run was not repeated; the user chose to keep 2 whole runs per cell and to run no more. The
  helper was put back to off and checked. What that run heard was lost with the aborted run;
  `capture.py` now keeps the run in progress in the private trip file under the local directory.
- Not run: a timer with a satellite `device_id` (the fake satellite is stopped and its entry
  deleted), HTTPS, a failing handler beyond the timer, an LLM agent (every pipeline uses the
  built-in agent).
