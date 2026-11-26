# Spike S4, host half: MCP against Home Assistant's Assist endpoint

Plan 01-26 (FND-04, MCP item). Run from the host PC with the dedicated non-admin token, before
any device build, so that a device failure can be told apart from a server refusal. The device
leg and the decision record (`DECISION.md` 04) belong to plan 01-13; nothing here decides it.

Measured on 2026-11-25 against Home Assistant Core 2026.11.3 over plain HTTP, from this PC (on
Home Assistant's subnet). The endpoint is `/api/mcp/assist`. No host name, address, user name or
token is recorded anywhere in this folder.

## Host-side verdict

| question | answer |
| --- | --- |
| Does the non-admin Assist endpoint work for the handshake and `tools/list`? | **Yes**, on both client paths (raw JSON-RPC and the PyPI `mcp` 2.3.0 client), identical results |
| Did `tools/call` switch the helper from the host? | **Yes**, with the listed names. After the owner's decision ("allow intent names") the guard accepts exactly `intent__HassTurnOn` and `intent__HassTurnOff`. One On then one Off, each inside `state_guard` (131 watched entities): both HTTP 200, `isError` false, the helper went `off` to `on` to `off`, nothing else changed. The bare names, sent once each earlier, answered "tool not found" |
| HTTPS | **Not run** (no HTTPS address is configured, by the user's choice). Not failed. No certificate, TLS version or cipher is claimed |

So a device failure on `tools/list` or on a helper `tools/call` with the listed names is a client
fault, not a server refusal. A device client must use the names from `tools/list`.

## What was sent and what came back

All steps over HTTP, in this order. Times are the host's round trip; Home Assistant runs on the
same LAN. Every message passed `ha_guard.check_jsonrpc` before it was sent.

| step | path | status | time | note |
| --- | --- | --- | --- | --- |
| `initialize` (protocol 2025-11-25) | raw | 200 | 5.9 ms | JSON answer (not an event stream), no `Mcp-Session-Id`; negotiated protocol 2025-11-25 |
| `notifications/initialized` | raw | 202 | 2.9 ms | empty body, as expected |
| `tools/list` | raw | 200 | 23.1 ms | 11,639 bytes of JSON, 20 tools |
| `tools/list`, `Accept: application/json` only | raw | 200 | 21.1 ms | the event-stream media type is not needed |
| `tools/list`, no `MCP-Protocol-Version` header | raw | 200 | 22.8 ms | the header is not needed (stateless server) |
| `initialize`, `notifications/initialized`, `tools/list` | mcp 2.3.0 client | 3 POSTs sent, all guarded | | protocol 2025-11-25; the same 20 tools as the raw path |
| `tools/call` bare `HassTurnOn` for the helper (first run, before the guard decision) | raw | 200 | 16.5 ms | result `isError` true, "not found" |
| `tools/call` bare `HassTurnOff` for the helper (same) | raw | 200 | 13.0 ms | result `isError` true, "not found" |
| `tools/call` `intent__HassTurnOn` for the helper | raw | 200 | 16.5 ms | `isError` false; helper `off` to `on`, 0 others changed |
| `tools/call` `intent__HassTurnOff` for the helper | raw | 200 | 26.4 ms | `isError` false; helper `on` to `off`, 0 others changed |
| POST `initialize` to `/api/mcp` (non-Assist route) | raw | **200** | 5.8 ms | not the expected 403; see below |
| GET `/api/mcp/assist` | raw | 405 | 3.7 ms | `text/plain`, body `405: Method Not Allowed`, `Allow: OPTIONS, POST` |
| anything over HTTPS | | not run | | no HTTPS address |

Raw path and client agree: same protocol version, same 20 tool names, same server answers. The
client opened no event stream (its three requests were POSTs).

The server's `initialize` answer names the protocol version, `serverInfo.name` (`home-assistant`),
an **empty** `serverInfo.version` (the string `""`), an icon list, and capabilities for tools,
prompts and resources (all with `listChanged` false and no subscriptions). A device client must
accept an empty version string.

## The tool names

Home Assistant 2026.11.3 names every tool `<owning domain>__<IntentName>`:

- the helper actuators are `intent__HassTurnOn` and `intent__HassTurnOff`;
- the other generic ones are `assist_satellite__HassBroadcast`, `climate__HassClimateSetTemperature`,
  `homeassistant__GetLiveContext`, `intent__HassCancelAllTimers`, `light__HassLightSet`, eight
  `media_player__Hass...` tools, three `todo__HassList...` tools, and two more (a date and time
  tool and a to-do reading tool);
- 20 tools in total. Their arguments are `name`, `area`, `floor`, `domain` (an array) and
  `device_class` (an array with a fixed enumeration) for the actuators.

Consequences:

1. The bare names in the plan, the guard and the research note (`HassTurnOn`) are not what this
   server lists. Sent bare, the server answers HTTP 200 with a result whose `isError` is true and
   whose text is `Error calling tool: Tool "HassTurnOn" not found` (and the same for
   `HassTurnOff`). `state_guard` read 131 watched entities before and after each of the two
   calls: nothing changed, the helper stayed `off`.
2. `ha_guard.HELPER_ACTUATORS` is now exactly `("intent__HassTurnOn", "intent__HassTurnOff")`
   (user decision 2026-11-25). Compared by equality only: no prefix, case or look-alike match;
   the bare names, `homeassistant__HassTurnOn`, `intent__HassTurnOnX` and a trailing space are
   refused (`fixtures/guard-helper-names.json`, `spikes/common/test_ha_common.py`). Arguments
   must still be exactly the helper name and `["input_boolean"]`, after the exposure record.
3. The device agent (plan 01-13 and later) must call tools by exactly the listed names, so it
   should take them from `tools/list`, not from a constant.

`GetLiveContext` is listed (as `homeassistant__GetLiveContext`) and was **not** called: the number
of exposed entities is therefore not measured here, and whether the helper is the only
actuating entity visible to the user stays what the user stated (145 exposed, none sensitive).

## The non-Assist route

A POST `initialize` to `/api/mcp` with the non-admin token answered **200** with the same server
description, not 403. The expectation of the research note (403 for non-admins) did not hold for
`initialize`. Whether `tools/list` or a tool call on that route is refused was **not tried**:
the plan allowed one probe and no tool calls there. If it matters, a single read-only
`tools/list` there would settle it (with the user's agreement).

## What the device build must reproduce

- POST to `<base>/api/mcp/assist` with `Authorization: Bearer <token>` and `Content-Type:
  application/json`; `Accept` containing `application/json` is enough.
- `initialize` with protocol 2025-11-25, then `notifications/initialized` (expect 202 with an
  empty body), then `tools/list`. Answers are plain JSON, one object per request, no session id.
  Whether the server also answers `tools/list` without a prior `initialize` was **not** tried;
  the sequence above is the one measured.
- Accept a 405 when opening an optional GET stream; accept an empty `serverInfo.version`; parse
  an 11.6 KB `tools/list` answer (the device buffer must hold it, or the client must stream it).
- Tool names are the listed ones, prefixed by their owning domain.

## Safety record (D-06, D-08)

- Every outbound message went through `ha_guard.check_jsonrpc`, on the raw path directly and on
  the client path through a request hook on the client's HTTP client (`make_guard_hook`).
  A forbidden call (`GetLiveContext`, another tool, another name, another domain, extra
  arguments, another method) is refused with a fixed code on both paths before the network
  (`mcp_control.py refusals`, and `test_mcp_control.py`, which counts the requests a loopback
  server receives: zero).
- Four `tools/call` were made in total, all through the guard and the exposure record: the two
  bare-name probes, then the one listed pair, each inside `state_guard` (nothing but the helper
  may change). No other entity changed; the helper was read `off` at the start and `off` at the
  end of each run.
- The client path never made a `tools/call`: its transport is covered by the hook, but the pair
  through the raw path is the evidence.
- The token came from `ha_env` only. Raw bodies are under the local-only `run-0126` directory
  (mode 600, untracked); fixtures were scrubbed (default deny), checked again, and read in full.
  Their distinct string values are markers, enums, generic tool and domain names and the helper
  name. Tool descriptions and titles are redacted to their length.

## Device half (plan 01-13)

Run on 2026-11-25 on the board, HTTP only (no HTTPS address, by the user's choice). The raw
`esp_http_client` path completed initialize (200), `notifications/initialized` (202), `tools/list`
(200, 11,639 bytes, the host's size) and both helper calls with the listed names (200, `isError`
false). The mcp-c-sdk manager path did not reach the network: the app left the manager's engine
instance unset, so every client post failed locally with `ESP_ERR_INVALID_STATE`. The state of the
131 watched entities was identical before and after, the helper `off` both times. Decision, numbers
and what would change it: `DECISION.md`. Evidence: `fixtures/device-run-http.scrubbed.log`,
`fixtures/device-run-http.mamem.txt`, `fixtures/device-run-state-check.json`.

## Next step

Not covered: HTTPS, `tools/list` on `/api/mcp`, whether `tools/list` works without `initialize`,
and the mcp-c-sdk manager path with its engine instance set.

## Files

| file | what |
| --- | --- |
| `scripts/mcp_control.py` | the client: `handshake` (mcp client, guarded), `raw_jsonrpc` (raw, guarded), `host`, `refusals`, `listed-calls`, `fixtures` |
| `scripts/test_mcp_control.py` | 16 tests against a loopback fake server (stdlib; the client-path cases need `.local/venv-ha`) |
| `fixtures/raw-http-*.json` | initialize, notification, tools list (and its two variants), the two bare-name probes and the two listed-name calls |
| `fixtures/client-http-handshake_initialize_tools_list.json` | the mcp client's handshake |
| `fixtures/endpoint-*.json` | the non-Assist route POST and the GET |
| `fixtures/guard-helper-names.json` | the guard's decision on the listed and the bare names (codes only) |
| `fixtures/device-run-*` | the device run: scrubbed log, parsed memory rows, state check (counts only) |

Run (from the repository folder, with the Home Assistant virtual environment):

```
.local/venv-ha/bin/python spikes/04-mcp/scripts/mcp_control.py refusals
.local/venv-ha/bin/python spikes/04-mcp/scripts/mcp_control.py host
```

`host` makes no `tools/call`; `listed-calls` actuates only the helper (one On, one Off) after the
exposure record check.
