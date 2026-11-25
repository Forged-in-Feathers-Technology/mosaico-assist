# Spike S3: Home Assistant payloads and Design A against Design B (FND-04)

What this spike answers: what Home Assistant really sends for an action, an unknown sentence, a
nonexistent target, a timer from a client that is not a satellite and an open question; and
which router design the firmware should use, by timing both.

The decision is in `DECISION.md`. The captured payloads are in `fixtures/`. The code is in
`scripts/`. Nothing here is product code (D-12).

## The two designs

| design | requests | what the device sees first |
| --- | --- | --- |
| A | one `assist_pipeline/run` from `stt` to `tts` | the answer as speech, after the pipeline has already decided |
| B | `assist_pipeline/run` `stt` to `stt`, then `conversation/process` with the transcript, then `assist_pipeline/run` `tts` to `tts` with the answer text | the intent result before any speech, so a miss can go to the on-device agent without Home Assistant speaking |

The rule from CONTEXT is fixed and is not tuned here: choose B unless B's median
end-of-speech to first-audio time exceeds 2.5 s and A's TTS cancel path is proven. Exactly
2.5 s is within the budget. A's own timing is a datum, never a condition (`timing.apply_rule`).

## Method

- **Clock.** One monotonic clock on this PC. `end_of_speech` is the moment the last audio chunk
  has been sent. `first_audio` is the moment the first byte of the speech URL arrived over plain
  HTTP. Both are stored in milliseconds from `end_of_speech`.
- **Vantage.** The timings were taken from this PC, which is on Home Assistant's subnet. They are
  not timings from the device, which is on another subnet behind a router and a Wi-Fi hop. Add
  the device's own network time on top; this spike cannot measure it.
- **Audio.** No microphone. Each sentence was spoken by Home Assistant's own text-to-speech,
  decoded to 16 kHz mono signed 16 bit PCM with ffmpeg and sent in 20 ms chunks at the speed of
  the audio. The empty end frame follows the last chunk, so Home Assistant's voice-activity
  detector is not what ends the utterance (a device that ends the utterance itself behaves the
  same). Audio files stay under the gitignored local directory and are never committed.
- **Speech cache.** Home Assistant keeps the speech it has made. A repeated answer is a warm
  result. The design that asks first for an answer pays the cold cost, so the design that runs
  first alternates from run to run, and the first run of every cell is reported on its own.
- **Transport.** Plain HTTP only. The HTTPS delta was not measured: no HTTPS address exists in
  the settings (the user's choice, plan 01-10), so no TLS number is claimed anywhere.
- **Safety.** Every message passes the deny-by-default guard of `spikes/common/ha_guard.py`;
  `UTTERANCES` in `capture.py` is the table it reads. `state_guard` wraps every run and any
  change of a watched entity other than the one test helper stops the batch. A transcript is
  compared with the table sentence after lower-casing and removing punctuation, and Design B
  sends only the table sentence on. Before Design A hears an audio file (the guard cannot hear
  it) that file is transcribed three times without an intent stage, and all three must equal
  the sentence. An answer URL is fetched only from the configured host and never with a
  credential.
- **Fixtures.** Raw payloads stay in memory and under the local run directory (mode 600). A
  fixture is built through `tools/ci/scrub.py` (default-deny), checked again, and renamed into
  place only when the whole run is complete; an interrupted run leaves its temporary file only,
  and that is removed.

## Running it (from the repository folder, with the Home Assistant virtual environment)

```
.local/venv-ha/bin/python spikes/03-ha-payloads/scripts/capture.py preflight
.local/venv-ha/bin/python spikes/03-ha-payloads/scripts/capture.py text-cases
.local/venv-ha/bin/python spikes/03-ha-payloads/scripts/capture.py render
.local/venv-ha/bin/python spikes/03-ha-payloads/scripts/capture.py verify-audio
.local/venv-ha/bin/python spikes/03-ha-payloads/scripts/capture.py tracer
.local/venv-ha/bin/python spikes/03-ha-payloads/scripts/capture.py batch
.local/venv-ha/bin/python spikes/03-ha-payloads/scripts/capture.py lazy-tts
.local/venv-ha/bin/python spikes/03-ha-payloads/scripts/capture.py restore
python3 spikes/03-ha-payloads/scripts/timing.py spikes/03-ha-payloads/fixtures
```

Tests (standard library only, no Home Assistant): `python3 -m unittest discover -s
spikes/03-ha-payloads/scripts -p 'test_*.py'`.

## Fixtures

`fixtures/<kind>-<row>.jsonl`, one JSON object per line, first line `meta`.

| file | holds |
| --- | --- |
| `design-a-<row>.jsonl`, `design-b-<row>.jsonl` | one `run` per repetition: every pipeline event with its time from end of speech, the conversation result (B), the marks in milliseconds and `eos_to_first_audio_ms` |
| `text-<row>.jsonl` | the text form of a row: `conversation/process` and an intent-only pipeline run, which carries `processed_locally` |
| `tts-lazy.jsonl` | six speech-only runs for sentences never spoken before: fetch at once, or after 5 s; shows that Home Assistant makes the speech when it announces it, not when it is fetched |

Free text is redacted by the scrubber (a string that is not on its keep list becomes
`[[redacted:N]]`, N being its length), so the transcript and the spoken answer are present as
lengths only. Identifiers, speech URLs and tokens are markers.

## Rows

| row | sentence class | answer seen |
| --- | --- | --- |
| helper-on, helper-off | a command naming the test helper | 10-run files: error, no_valid_targets (taken while the helper was not exposed). `text-helper-*` and `action-design-*`: action_done on exactly the helper (after it was exposed) |
| unknown | a plain statement | error, no_valid_targets |
| fuzzy | the plan's example, kept for the text form only | action_done with a date answer: a loose sentence match |
| nonexistent | a target that does not exist (an uncommon word, chosen so that no device name can be close to it) | error, no_valid_targets |
| timer | `set a timer for one minute`, no device | error, failed_to_handle, no timer made |
| open | an open question, built-in agent only | error, no_intent_match |

The sentences are in `UTTERANCES` in `capture.py`. They were changed from the first draft
while the spike ran: two failed the three-fold speech-to-text check (a spelling variant and a
made-up word that the recogniser would not spell back), and the plan's example sentence turned
out to be matched loosely by Home Assistant, so it moved to a text-only row.

## Rerun after the helper was exposed

`action-design-{a,b}-helper-{on,off}.jsonl` hold 2 whole runs each (the batch planned 10): the
batch stopped because `state_guard` saw one switch change during design A helper-on run 3. The
user turned that switch off themselves (the logbook says it was triggered by the device), so the
cause is external, and the user chose to keep 2 whole runs per cell and to run no more. The stop
also shows the guard sees a real change. `meta.runs_planned_count` says 10; the number of `run`
lines is what was captured. The aborted run's record, which includes what it heard, is lost for
that run; `capture.py` now saves the run in progress in the private trip file. These
files are not read by `timing.py` (it reads `design-*`), so the decision numbers still come from
the 10-run files. The `text-*` files were re-captured with the helper exposed: only the helper
rows act, on exactly the helper, and the other rows act on nothing. Every audio file passed
the three-fold speech-to-text check again before Design A heard it.

## What was not measured

- Ten action runs per helper cell (2 captured; the user chose to keep 2).
- HTTPS (no HTTPS address, the user's choice), a timer with a satellite device id (the fake
  satellite is stopped), an LLM agent (none configured), and the speech cancel by
  `unsubscribe_events` (the guard does not allow that message).
- Times from the device itself. These are from this PC.
