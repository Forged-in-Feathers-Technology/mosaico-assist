# Phase 3: GetLiveContext probe and demo phrases (plan 03-01)

Status: done. Results come from the user's own run against their Home Assistant (plan 03-01
Task 2). Agents never read the token file and never contacted Home Assistant (D-21). The fixture
holds the shape only: no entity name, area, state value or attribute value is recorded here.

| file | content |
| --- | --- |
| `spikes/04-mcp/fixtures/raw-http-tools_call-live-context.json` | the shape-redacted answer of the one read-only `homeassistant__GetLiveContext` call (kind `tools_call_live_context`) |

## Leg A: prerequisite (SAFE-03)

PASS. The Model Context Protocol Server integration is installed, and the token used by the
probe belongs to the dedicated non-admin user.

## Leg B: the probe

- First run: refused with `no-exposure`, because the exposure record was about 89.6 h old. The
  user re-confirmed the exposed entities in Home Assistant and refreshed `written_at`.
- Second run: failed with "redacted text would not survive the scrub check". Cause: Home
  Assistant's real wrapper is `{"result": "<text>"}` with no `success` key, and the scrub shape
  check required one. Fixed in commit `2cedf79` (`success` optional, a bool when present).
- Final run: exit 0, last line `read-live-context: ok, redacted fixture written`.

Refreshing `.local/ha_exposure.json` is a user action: re-check the exposed entities in Home
Assistant, then update `written_at`. No script writes that file.

### Shape found

- Envelope: JSON-RPC `result` with `content` (one block, type `text`) and `isError: false`. No
  `structuredContent` was relied on.
- The text block is itself a JSON string `{"result": "<yaml-like text>"}`; no `success` key.
- Raw text length 18,129 bytes; the redacted text in the fixture is 14,430 bytes.
- The text starts with one header line (`Live Context: An overview of the areas and the devices
  in this smart home:`), then one list entry per entity, 147 entries in this home (a count only).
- Entries are delimited by a line starting `- ` at column 0; the first key is on that line.
- Keys per entity: `names` (plural, one value), `domain`, `state` (always present), `areas`
  (plural; present on 114 of 147 entries), `attributes` (a nested block, present on 91 of 147).
  There is no entity id key and no `floor` key.
- Attribute keys seen: `brightness`, `brightness_pct`, `current_temperature`, `device_class`,
  `humidity`, `temperature`, `temperature_unit`, `unit_of_measurement`, `volume_level`.
- Domains seen: switch, light, sensor, media_player, binary_sensor, climate, todo,
  device_tracker, input_boolean. The same name can repeat across entries (129 distinct names for
  147 entries), and 18 distinct areas appear.
- State values are bare words or single-quoted words (`'on'`, `'off'`), `unavailable` and
  `unknown` occur; sensor states are numeric or free text and are redacted to `[[value]]`.
- The fixture request carries the tool name as a scrub placeholder (`[[redacted:N]]`) by the
  existing fixture writer; it is not the real name.

D-01 is unchanged. Plan 03-06 parses this fixture (the wrapper without `success`, the column-0
`- names:` delimiter, optional `areas` and `attributes`).

## Leg C: demo phrases (A3)

| phrase | result |
| --- | --- |
| "what's a good name for a cat?" | MATCHED an intent: Home Assistant replied that it is not aware of any device called "a good name for a cat" (a state-query intent with a no-valid-targets error). Not `no_intent_match`, so unusable for SC1. |
| "tell me a fun fact about owls" | `no_intent_match` ("couldn't understand"). Chosen. |
| "suggest a name for my new kitten" | `no_intent_match`. Backup. |
| "write me a short poem about rain" | `no_intent_match`. Backup. |
| SC4: "is the front door locked, and turn off the kitchen light" (user's own entity names) | matched and executed. |

Lesson: "what's ..." and "what is ..." phrasing is captured by Home Assistant's state-query
intents; open-ended demo phrases must avoid it.

SC1 phrase: tell me a fun fact about owls

Later plans (03-13 hardware checkpoint, the verifier) use the line above. Golden corpus rows in
`tools/ci` that use the cat phrase are synthetic `no_intent_match` fixtures and stay valid.
