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
| Did `tools/call` switch the helper from the host? | **No, not proven.** The server lists the actuators as `intent__HassTurnOn` and `intent__HassTurnOff`. `ha_guard` accepts only the bare names and was not edited, so it refuses the listed names. The bare names, which the guard does allow, were sent once each and the server answered "tool not found"; the helper did not change. See "The tool names" |
| HTTPS | **Not run** (no HTTPS address is configured, by the user's choice). Not failed. No certificate, TLS version or cipher is claimed |

So a device failure on `tools/list` is a client fault, not a server refusal. For `tools/call`
the server side is not yet known to work for the helper: the one thing still needed is the guard
accepting the listed names (a decision for the guard's owner, see "Next step").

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
| `tools/call` bare `HassTurnOn` for the helper | raw | 200 | 16.5 ms | result `isError` true |
| `tools/call` bare `HassTurnOff` for the helper | raw | 200 | 13.0 ms | result `isError` true |
| POST `initialize` to `/api/mcp` (non-Assist route) | raw | **200** | 5.8 ms | not the expected 403; see below |
| GET `/api/mcp/assist` | raw | 405 | 3.7 ms | `text/plain`, body `405: Method Not Allowed`, `Allow: OPTIONS, POST` |
| anything over HTTPS | | not run | | no HTTPS address |

Raw path and client agree: same protocol version, same 20 tool names, same server answers. The
client opened no event stream (its three requests were POSTs).

The server's `initialize` answer names the protocol version, `serverInfo.name` (`home-assistant`),
an **empty** `serverInfo.version` (the string `""`), an icon list, and capabilities for tools,
prompts and resources (all with `listChanged` false and no subscriptions). A device client must
accept an empty version string.

## The tool names (the finding that stops `tools/call`)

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
2. `ha_guard.HELPER_ACTUATORS` is `("HassTurnOn", "HassTurnOff")`, so for the listed names the
   guard says `tool-not-allowed` (`fixtures/guard-listed-names.json`). It was not changed.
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
- Exactly two `tools/call` were made, both through the guard and the exposure record, each inside
  `state_guard` (before and after reads of the watched domains: nothing but the helper may
  change). No other entity changed; the helper was read `off` at the start and `off` at the end.
- The client path never made a `tools/call`: its transport is covered by the hook, but one pair of
  calls through the raw path is the evidence.
- The token came from `ha_env` only. Raw bodies are under the local-only `run-0126` directory
  (mode 600, untracked); fixtures were scrubbed (default deny), checked again, and read in full.
  Their distinct string values are markers, enums, generic tool and domain names and the helper
  name. Tool descriptions and titles are redacted to their length.

## Next step

Plan 01-13 (or the user) should decide whether `ha_guard.HELPER_ACTUATORS` may accept exactly
`intent__HassTurnOn` and `intent__HassTurnOff` (nothing else changes: the arguments must still be
exactly the helper name and `["input_boolean"]`, after the exposure record). With that one change
`python spikes/04-mcp/scripts/mcp_control.py listed-calls` runs the helper pair with the listed
names inside `state_guard` and writes two more fixtures. Until then the guard refuses it before
any network use.

## Files

| file | what |
| --- | --- |
| `scripts/mcp_control.py` | the client: `handshake` (mcp client, guarded), `raw_jsonrpc` (raw, guarded), `host`, `refusals`, `listed-calls`, `fixtures` |
| `scripts/test_mcp_control.py` | 16 tests against a loopback fake server (stdlib; the client-path cases need `.local/venv-ha`) |
| `fixtures/raw-http-*.json` | initialize, notification, tools list (and its two variants), the two bare-name calls |
| `fixtures/client-http-handshake_initialize_tools_list.json` | the mcp client's handshake |
| `fixtures/endpoint-*.json` | the non-Assist route POST and the GET |
| `fixtures/guard-listed-names.json` | the guard's decision on the listed names (codes only) |

Run (from the repository folder, with the Home Assistant virtual environment):

```
.local/venv-ha/bin/python spikes/04-mcp/scripts/mcp_control.py refusals
.local/venv-ha/bin/python spikes/04-mcp/scripts/mcp_control.py host
```

`host` actuates only the helper and only after the exposure record check; do not run it twice in
a row without a reason, it sends the bare-name pair again.
