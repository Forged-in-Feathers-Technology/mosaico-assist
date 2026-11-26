---
spike: 04-mcp
requirement: FND-04
status: GO-WITH-FALLBACK
decided: 2026-11-25
reason: the device completed initialize, tools/list and both helper calls over plain HTTP with a hand-written esp_http_client client; the mcp-c-sdk manager path never reached the network (app left its engine instance unset) and HTTPS was not run
fallback: own JSON-RPC client over esp_http_client behind ha_list_tools and ha_call_tool (the measured path); REST backend only if that client later fails
blocking: none
affects_phases: [3]
versions: {idf: 2b10d12, fw: dca144e, mcp-c-sdk: 2.2.0, ha: 2026.11.3}
numbers:
  raw_http_runs_count: 1
  raw_initialize_ms: 17
  raw_initialized_notification_ms: 172
  raw_tools_list_ms: 113
  raw_tools_list_body_bytes: 11639
  raw_tools_call_on_ms: 189
  raw_tools_call_off_ms: 61
  raw_tools_call_body_bytes: 297
  raw_int_free_delta_pre_to_connected_bytes: -148
  raw_int_largest_delta_pre_to_connected_bytes: 0
  raw_dma_largest_delta_pre_to_connected_bytes: 0
  raw_int_free_delta_pre_to_closed_bytes: -36
  raw_dma_largest_delta_pre_to_closed_bytes: 0
  raw_dma_largest_at_connected_bytes: 258048
  baseline_healthy_dma_largest_bytes: 31744
  baseline_healthy_int_free_bytes: 92207
  headroom_int_free_bytes: 92059
  headroom_dma_largest_bytes: 31744
  sdk_manager_runs_count: 3
  sdk_manager_endpoint_alternatives_count: 2
  sdk_initialize_reached_network_count: 0
  sdk_manager_int_free_delta_pre_to_conn_bytes: -176
  sdk_manager_dma_largest_delta_pre_to_conn_bytes: 0
  host_tools_list_ms: 23.1
  tls_runs_count: 0
  state_watched_entities_count: 131
  state_other_entities_changed_count: 0
  selftest_policy_passed_count: 8
reference_only: {}
evidence:
  - spikes/04-mcp/fixtures/device-run-http.scrubbed.log
  - spikes/04-mcp/fixtures/device-run-http.mamem.txt
  - spikes/04-mcp/fixtures/device-run-state-check.json
  - spikes/04-mcp/README.md
what_would_change_this: a rerun of the mcp-c-sdk manager path with its esp_mcp_t engine instance created (it was left unset here), an HTTPS address configured so that the certificate, TLS version and TLS memory cost can be measured, an mcp-c-sdk update, or a Home Assistant change to the Assist endpoint
---

## What was measured

FND-04, MCP item, on the board: whether the device can reach Home Assistant's Assist MCP endpoint
(`api/mcp/assist`, non-admin token) and call the helper. Home Assistant Core 2026.11.3, plain HTTP over
the LAN, the standalone spike build (`spikes/04-mcp/app`, source commit `dca144e`, mcp-c-sdk 2.2.0).
The URL, token and helper name reached the device once, in RAM, through the nonce-gated line of
`push_config.py` (accepted on the first try). Nothing about the home is in the image.

## How

The app runs two client paths for the same messages. Path SDK: `esp_mcp_mgr_*` with the
http-client transport, 3 repetitions, plus the one documented alternative endpoint form (A8,
leading slash). Path raw: one `esp_http_client` pass (initialize, notifications/initialized,
tools/list, then `intent__HassTurnOn` and `intent__HassTurnOff` for the helper). The device call
gate (`mcp_policy.c`) allowed only those two names, with the helper as the only argument, and only
after `tools/list` had listed them. The host held the Home Assistant lock and compared the state of
131 watched entities before the line was sent and after the run: nothing but the helper could change.
The helper was `off` before and `off` after; the On state in between was not observed from the host.
The device self-test of the gate passed 8 of 8 before provisioning. HTTPS was not run, by the user's
choice (no HTTPS address is configured), and the app logged `skipped=no_url`.

## Result

| path | step | result |
| --- | --- | --- |
| raw, http | initialize | HTTP 200, 403 bytes, 17 ms (includes the connect) |
| raw, http | notifications/initialized | HTTP 202, 172 ms |
| raw, http | tools/list | HTTP 200, 11,639 bytes (the host saw the same size), 113 ms (host: 23.1 ms) |
| raw, http | HassTurnOn, HassTurnOff (listed names) | HTTP 200 and `isError` false both, 189 ms and 61 ms |
| SDK, http | mgr init, start, endpoint, auth header | ok, 1 ms, 3 repetitions and the alternative form |
| SDK, http | initialize | **failed locally**, `ESP_ERR_INVALID_STATE`, 7 ms, no request sent; log: `esp_mcp_mgr_post_req: MCP instance not configured` |
| https | all | not run |

`Invalid JSONRPC version: null` did not occur (0 in the log). The SDK failure is not a server
refusal and not an SDK defect that this run shows: `esp_mcp_mgr_post_req` refuses to build a client
request when the manager's `esp_mcp_mgr_config_t.instance` (an `esp_mcp_t` engine) is NULL, and the
app never set it. So the SDK manager path has no valid measurement. Its MAMEM rows (-176 bytes of
internal free memory from pre to conn) cover only the manager object and no connection.

Memory (raw path, internal heap, bytes): pre to connected -148 free, largest block 0 change, DMA
largest block 0 change (258,048 at connected); pre to closed -36 free. These are standalone-build
deltas, see Pitfall 13. Headroom against the product baseline (`spikes/baseline`, healthy row: 92,207
bytes internal free, 31,744 bytes largest DMA block) is 92,059 and 31,744 bytes after the raw HTTP
cost. Plain HTTP has no TLS state, so this is the floor, not the cost of HTTPS.

Certificate type and TLS version: none, no TLS session was made. The host control (README) used
plain HTTP too. The token crossed the LAN in plaintext once for provisioning and on every request,
as accepted in D-07 (T-01-43).

## Decision

GO-WITH-FALLBACK. The device reaches the Assist MCP server and calls the helper with the names that
`tools/list` returned, over HTTP, with a client written on `esp_http_client`; Phase 3 can build
`ha_list_tools` and `ha_call_tool` on that path. Not decided here: whether the mcp-c-sdk manager
works against this server (set the engine instance and rerun), and anything about HTTPS. The REST
fallback (per-entity service calls, no Assist schema mapping) is not needed by this evidence and was
not built.
