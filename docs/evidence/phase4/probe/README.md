# Phase 4: Home Assistant entity-stream and template probe (plan 04-01)

Status: done, 2026-11-30. The user ran the probe against their own Home Assistant (plan 04-01
Task 2, 90 seconds, non-admin token). Agents never read the token file and never contacted Home
Assistant. The fixtures hold shape only: entity ids, names, typed text and context ids are
replaced by markers, and times are zeroed.

| file | content |
| --- | --- |
| `spikes/05-wyoming/fixtures/ha-subscribe-entities.jsonl` | the `subscribe_entities` request, its result, the snapshot event and four change events (7 records) |
| `spikes/05-wyoming/fixtures/ha-render-template.jsonl` | the `render_template` request (template shown as `[[redacted:256]]`), its result and its event (3 records) |

Subscribed ids in the fixture: `input_boolean.mosaico_test_lamp` (the fixed project helper
placeholder), `[[entity:1]]` (the question Text helper, `mosaico_question` in the text domain) and
`[[entity:2]]` (the answer Text helper, `mosaico_answer` in the text domain). Both Text helpers were created
with maximum length 255.

## A4: `subscribe_entities` event shape

- The `send` message is `{type, id, entity_ids: [...]}`; the first reply is a `result` with
  `success: true`, then `event` messages carrying the same `id`.
- Snapshot event: `event.a` is a map `entity_id -> {s, a, c, lc}`. `s` is the state string, `a`
  the attributes map, `c` the context (an object `{id, parent_id, user_id}` or just a context id
  string when compressed), `lc` last-changed (a time, zeroed in the fixture).
- Change event: `event.c` is a map `entity_id -> {"+": {...}}`. The new state sits under the `+`
  key as `s` (for example `"s": "on"`), together with `c` (context) and `lc`. All four changes in
  this capture are state changes: lamp on, lamp off, question text set, question text cleared.
  A cleared text arrives as `"s": ""`.
- Attribute changes: none arrived separately in this run (no attribute changed). Home Assistant
  places changed attributes under `+` as `a` and removed ones under a `-` key; neither was seen, so a
  parser must tolerate both and must not depend on them.
- The two events for one entity are separate messages; a typed value is a free-text state, shown
  as `[[redacted:N]]` in the fixture (N is the length).
- The snapshot contains the lamp and the question helper. The answer helper
  (`[[entity:2]]`) is not in the snapshot: an id with no entity is silently absent, with no error.
  Plan 04-08 must treat a missing snapshot entry as "helper not created", not as a protocol error.
- Event counts: 5 events seen on the stream (snapshot plus four changes).

## A5: satellite auto-discovery template

Result: `empty`. The `render_template` call succeeded (`success: true`) and the event carries
`result: ""` with `listeners` all empty. Reason: no Wyoming satellite device is adopted in Home
Assistant at the moment (the Phase 1 spike satellite no longer exists), so the probe ran with
`--name "Mosaico Assist"` and found nothing.

Consequence: the shape of the empty case is proven (success reply, then one event with an empty
`result` string). The populated case (a non-empty `result` carrying the satellite entity id) is
NOT proven. Until it is re-checked at the plan 04-16 bench, once the real device is adopted,
plan 04-08 should treat `satellite_id` auto-discovery as best effort with a manual field as the
fallback: an empty result means "not found, ask the user".

## Fixed helper ids

| helper | id | role |
| --- | --- | --- |
| question | `mosaico_question` (text domain) | HA to device: the question the device speaks and listens after |
| answer | `mosaico_answer` (text domain) | device to HA: the answer text |
| project test helper (fixture placeholder) | `input_boolean.mosaico_test_lamp` | the Phase 1 test helper, kept as the only non-marker id in fixtures |

## Package approval

The user answered "approved packages": `espressif/human_face_detect` 0.5.2 with
`espressif/esp-dl` 3.3.15 and `espressif/dl_fft` 0.8.0, for plan 04-19. The approval line is in
`tools/host/PACKAGES.md` (Approvals table, 2026-11-30). Nothing was installed by this plan.
