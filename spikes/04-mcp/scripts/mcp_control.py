#!/usr/bin/env python3
"""Host-side MCP control against Home Assistant's Assist endpoint (spike S4, FND-04).

Before any device build, prove from this PC what Home Assistant's MCP server does with the
non-admin spike token, so that a later device failure can be told apart from a server refusal.

Two independent paths reach `{HA_URL}/api/mcp/assist`:

  client   the PyPI `mcp` package (2.3.0 from the approved lock) over its Streamable HTTP
           transport: initialize, notifications/initialized, tools/list. A request hook on its
           HTTP client passes every outbound request through ha_guard before it is sent.
  raw      stdlib JSON-RPC POSTs (Accept names application/json), so a client bug is
           distinguishable from a server refusal: initialize, notifications/initialized
           (expect 202), tools/list. The helper pair (`listed-calls`: exactly one
           intent__HassTurnOn and one intent__HassTurnOff for the test helper, each inside
           ha_guard.state_guard) is a separate command.

Safety (D-05 to D-08, T-01-60, T-01-61)
  * every outbound JSON-RPC message, on both paths, goes through ha_guard.check_jsonrpc first:
    the only tools/call it lets through is intent__HassTurnOn / intent__HassTurnOff (the names
    Home Assistant lists) with arguments exactly
    {"name": <helper name>, "domain": ["input_boolean"]}, after the exposure record check, and
    the one read-only homeassistant__GetLiveContext with empty arguments (D-21, command
    read-live-context). The bare name GetLiveContext and every other tool name are refused and
    never reach the network;
  * tools/call is raw path only (see README): the client path stops after tools/list;
  * the token comes only from ha_env; no output of this script holds it, a host, an address,
    an entity (other than counts) or a name from the home;
  * raw bodies stay in memory and under `.local/run-0126/` (mode 600); a fixture is written
    through tools/ci/scrub.py, checked again, and renamed into place only when it is whole;
  * state_guard reads the watched entities before and after every tools/call and aborts on
    any change but the helper's; on a trip the evidence is kept under `.local/run-0126/`, the
    batch stops and nothing is undone;
  * HTTPS is run only when HA_URL_HTTPS is set; otherwise the leg is recorded as not run.

Usage (run with .local/venv-ha/bin/python from the repository folder)
  mcp_control.py refusals    forbidden calls through both paths: all refused, no network
  mcp_control.py host        the whole host experiment, then the scrubbed fixtures
  mcp_control.py listed-calls  the helper pair with the names the server lists (after the guard accepts them)
  mcp_control.py fixtures    rewrite the fixtures from the private record of the last run
  mcp_control.py read-live-context  one read-only GetLiveContext call (D-21): the full answer
                             privately under .local/p3-01/, a shape-redacted fixture in the repo
Nothing here prints a body, a name, an address or a credential.
"""
import argparse
import asyncio
import contextlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "common"))
import ha_env  # noqa: E402
import ha_guard  # noqa: E402

TOOL_ON = "intent__HassTurnOn"     # as `tools/list` names them (owner domain, two underscores)
TOOL_OFF = "intent__HassTurnOff"
BARE_ON = "HassTurnOn"             # what the plan assumed; the server answers "not found"
BARE_OFF = "HassTurnOff"
ASSIST_PATH = "/api/mcp/assist"
ADMIN_PATH = "/api/mcp"
RUN_DIR_NAME = "run-0126"
FIXTURE_DIR = HERE.parent / "fixtures"
PROTOCOL_VERSION = "2025-11-25"          # what the PyPI client offers (LATEST_HANDSHAKE_VERSION)
CLIENT_INFO = {"name": "mosaico-host-control", "version": "0"}
ACCEPT_FULL = "application/json, text/event-stream"
TIMEOUT_S = 30.0
MAX_BODY = 4 * 1024 * 1024
# Tool names that may be printed or kept by name. Assist exposes scripts as tools named after
# the script, so any other name is counted and never printed. Home Assistant 2026.11 names a
# tool `<owning domain>__<IntentName>`; the prefix is printed only when it is a Home Assistant
# domain from the scrubber's own list (or one of the three generic owners below).
KNOWN_TOOL = re.compile(r"^(?:Hass[A-Z][A-Za-z]{2,40}|GetLiveContext|GetDateTime)$")
GENERIC_OWNERS = frozenset(("intent", "homeassistant", "assist", "conversation"))
PROBE_DIR_NAME = "p3-01"
LIVE_CONTEXT_FIXTURE = "raw-http-tools_call-live-context.json"
LIVE_CONTEXT_HEADER = "Live Context: An overview of the areas and the devices in this smart home:"
_NAME_KEYS = frozenset(("names", "name", "aliases"))
_AREA_KEYS = frozenset(("areas", "area", "floor"))
_ENUM_KEYS = frozenset(("domain", "state"))
_ENTRY_KEYS = _NAME_KEYS | _AREA_KEYS | _ENUM_KEYS | {"attributes"}
_KEYLINE = re.compile(r"( {0,24})(- )?([a-z_]{1,40}):(?: (.*))?")
_ENUM_VALUE = re.compile(r"'?[a-z_]{1,24}'?")
VALUE = "[[value]]"


class ControlError(Exception):
    """Something in the experiment failed. The message holds no value from the home."""


class NotListed(ControlError):
    """tools/list does not name the exact read-only probe tool; nothing was called."""


# ------------------------------------------------------------------ messages

def request_message(method, ident, params=None):
    message = {"jsonrpc": "2.0", "id": ident, "method": method}
    if params is not None:
        message["params"] = params
    return message


def notification_message(method, params=None):
    message = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    return message


def initialize_message(ident=1):
    return request_message("initialize", ident, {
        "protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": dict(CLIENT_INFO)})


def helper_call_message(env, tool, ident):
    return request_message("tools/call", ident, {
        "name": tool, "arguments": {"name": env.helper_name, "domain": [ha_guard.HELPER_DOMAIN]}})


# ------------------------------------------------------------------- raw path

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None  # a redirect would carry the credential elsewhere


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _base(env, scheme):
    base = env.url_https if scheme == "https" else env.url_http
    if not base:
        raise ControlError("no %s URL in the settings file" % scheme)
    return base


def _mime(value):
    return (value or "").split(";")[0].strip().lower() or None


def _parse_body(raw, mime):
    """(parsed JSON or None, sse flag). A Streamable HTTP answer is JSON or one SSE event."""
    text = raw.decode("utf-8", "replace")
    if mime == "text/event-stream":
        data = "".join(line[5:].lstrip() for line in text.splitlines() if line.startswith("data:"))
        with contextlib.suppress(ValueError):
            return json.loads(data), True
        return None, True
    if not text.strip():
        return None, False
    with contextlib.suppress(ValueError):
        return json.loads(text), False
    return None, False


def _send(env, scheme, path, method, body, headers, timeout, opener):
    """One request. Returns the answer dict; an HTTP error status is an answer, not a raise."""
    request = urllib.request.Request(_base(env, scheme) + path, data=body, method=method)
    request.add_header("Authorization", "Bearer " + env.bearer())
    for key, value in headers.items():
        request.add_header(key, value)
    started = time.monotonic()
    status, got, raw = None, None, b""
    try:
        with opener.open(request, timeout=timeout) as response:
            status, got, raw = response.status, response.headers, response.read(MAX_BODY + 1)
    except urllib.error.HTTPError as error:
        status, got = error.code, error.headers
        with contextlib.suppress(OSError):
            raw = error.read(MAX_BODY + 1)
        error.close()
    except (urllib.error.URLError, OSError) as error:
        raise ControlError("request failed (%s)" % type(error).__name__) from None
    elapsed = (time.monotonic() - started) * 1000.0
    if len(raw) > MAX_BODY:
        raise ControlError("the answer is too large")
    mime = _mime(got.get("Content-Type"))
    parsed, sse = _parse_body(raw, mime)
    return {"status": status, "elapsed_ms": round(elapsed, 1), "mime_type": mime,
            "sse": sse, "session_header": got.get("Mcp-Session-Id") is not None,
            "allow": got.get("Allow"), "body": parsed, "body_len": len(raw),
            "body_text": raw.decode("utf-8", "replace") if parsed is None else None}


def raw_jsonrpc(env, scheme, path, message, *, protocol_version=PROTOCOL_VERSION,
                accept=ACCEPT_FULL, send_version_header=True, session_id=None,
                timeout=TIMEOUT_S, gate=None, opener=None):
    """POST one JSON-RPC message, authorised from ha_env. The message goes through
    ha_guard.check_jsonrpc first: a refusal raises ha_guard.Refused and nothing is sent.
    Returns {status, elapsed_ms, mime_type, sse, body (parsed or None), ...}."""
    ha_guard.check_jsonrpc(message, env, gate=gate)
    headers = {"Content-Type": "application/json", "Accept": accept}
    if send_version_header and message.get("method") != "initialize":
        headers["MCP-Protocol-Version"] = protocol_version
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    return _send(env, scheme, path, "POST", body, headers, timeout, opener or _opener())


def plain_get(env, scheme, path, *, timeout=TIMEOUT_S, opener=None):
    """One read-only GET of an MCP endpoint (expected to be refused with 405). Only the two
    fixed endpoint paths are allowed."""
    if path not in (ASSIST_PATH, ADMIN_PATH):
        raise ha_guard.Refused("method-not-allowed")
    return _send(env, scheme, path, "GET", None, {"Accept": ACCEPT_FULL}, timeout,
                 opener or _opener())


def result_of(answer):
    body = answer.get("body")
    return body.get("result") if type(body) is dict and type(body.get("result")) is dict else None


def tool_names(answer):
    result = result_of(answer) or {}
    tools = result.get("tools")
    if type(tools) is not list:
        return []
    return [t.get("name") for t in tools if type(t) is dict and type(t.get("name")) is str]


def printable_tool(name):
    """True when `name` is `<known owner>__<known tool>` or a bare known tool."""
    owner, sep, tool = name.rpartition("__")
    if not sep:
        return bool(KNOWN_TOOL.match(name))
    domains = ha_env.load_repo_module("scrub", "tools", "ci", "scrub.py").HA_DOMAINS
    return bool(KNOWN_TOOL.match(tool)) and (owner in domains or owner in GENERIC_OWNERS)


def split_names(names):
    """(printable names, count of the others)."""
    known = sorted(n for n in names if printable_tool(n))
    return known, len(names) - len(known)


def listed_helper_tools(names):
    """The names this server lists for the two helper actuators: (on, off), None when absent.
    Home Assistant 2026.11 prefixes them with their owner (`intent__HassTurnOn`)."""
    def find(tool):
        for name in names:
            if name == tool or name.endswith("__" + tool):
                return name
        return None
    return find("HassTurnOn"), find("HassTurnOff")


# ---------------------------------------------------------------- client path

def endpoint_url(env, scheme):
    return _base(env, scheme) + ASSIST_PATH


def make_guard_hook(env, scheme, *, gate=None, log=None):
    """A request hook for the mcp client's HTTP client. Every POST must be a JSON-RPC message
    that ha_guard allows; a GET only opens the optional event stream on the endpoint (read
    only); any other method is refused. `log` receives (method, outcome) per request."""
    endpoint = endpoint_url(env, scheme)

    async def hook(request):
        method, target = request.method, str(request.url)
        try:
            if target != endpoint:
                raise ha_guard.Refused("method-not-allowed")
            if method == "POST":
                ha_guard.check_jsonrpc(request.content.decode("utf-8"), env, gate=gate)
            elif method != "GET":
                raise ha_guard.Refused("method-not-allowed")
        except ha_guard.Refused as refusal:
            if log is not None:
                log.append((method, "refused:" + refusal.code))
            raise
        if log is not None:
            log.append((method, "sent"))

    return hook


async def handshake(env, scheme="http", *, gate=None, timeout=TIMEOUT_S):
    """initialize, notifications/initialized and tools/list with the PyPI mcp client, every
    request passed through ha_guard. Returns {protocol_version, tools (names), result dicts,
    requests: [(method, outcome)]}. tools/call is never made on this path."""
    try:
        import httpx2
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        import importlib.metadata as metadata
        version = metadata.version("mcp")
    except ImportError:
        raise ControlError("the mcp package is not installed (use .local/venv-ha)") from None
    log = []
    hook = make_guard_hook(env, scheme, gate=gate, log=log)
    started = time.monotonic()
    async with httpx2.AsyncClient(
            headers={"Authorization": "Bearer " + env.bearer()}, trust_env=False,
            follow_redirects=False, timeout=httpx2.Timeout(timeout),
            event_hooks={"request": [hook]}) as client:
        async with streamable_http_client(endpoint_url(env, scheme), http_client=client,
                                          terminate_on_close=False) as (read, write):
            async with ClientSession(read, write) as session:
                init = await asyncio.wait_for(session.initialize(), timeout)
                listed = await asyncio.wait_for(session.list_tools(), timeout)
    elapsed = (time.monotonic() - started) * 1000.0
    return {"client_version": version, "elapsed_ms": round(elapsed, 1),
            "protocol_version": init.protocol_version,
            "initialize": init.model_dump(mode="json", by_alias=True, exclude_none=True),
            "tools_list": listed.model_dump(mode="json", by_alias=True, exclude_none=True),
            "tools": [t.name for t in listed.tools], "requests": log}


# ----------------------------------------------------------------- evidence

def run_dir():
    path = ha_env.local_dir() / RUN_DIR_NAME
    path.mkdir(mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def write_private(path, text):
    path = Path(path)
    tmp = path.with_name("." + path.name + ".part")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def deny_values(env):
    from urllib.parse import urlsplit
    values = [env.bearer(), "mosaico-spike"]
    for base in (env.url_http, env.url_https):
        if base:
            parts = urlsplit(base)
            values.extend(v for v in (parts.hostname, parts.netloc) if v)
    return tuple(dict.fromkeys(values))


def write_fixture(path, record, helper, deny):
    """Scrub, re-check and write a one-line JSON fixture atomically."""
    scrub = ha_env.load_repo_module("scrub", "tools", "ci", "scrub.py")
    scrubber = scrub.Scrubber(helper, tuple(deny))
    text = scrub.dumps(scrubber.json(record)) + "\n"
    if scrub.verify_output(text, "ha-json", helper, tuple(deny)):
        raise ControlError("the scrubbed fixture still fails the scrub check; nothing written")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    scrub.write_atomic(path, [text])


def step_record(fmt, kind, scheme, request, answer, extra=None):
    """The fixture form of one step. `fmt` is raw-http / client-http and so on; headers are
    reduced to the fields that matter (mime type, SSE, whether a session header came)."""
    record = {"type": "mcp_step", "format": fmt, "kind": kind,
              "https": scheme == "https", "request": request,
              "response": {"status": answer.get("status"), "elapsed_ms": answer.get("elapsed_ms"),
                           "mime_type": answer.get("mime_type"), "sse": answer.get("sse"),
                           "session_header": answer.get("session_header"),
                           "body_len": answer.get("body_len"), "body": answer.get("body")}}
    if extra:
        record.update(extra)
    return record


def public_request(message):
    """The request as recorded: the real message (the helper's name is the only name in it)."""
    return json.loads(json.dumps(message))


# --------------------------------------------------------------- experiment

def split_tool(name):
    owner, sep, tool = name.rpartition("__")
    return (owner, tool) if sep else (None, name)


def tools_summary(names):
    """What a fixture may say about tools/list: the printable names as {domain, name} pairs
    (both survive the scrubber) and the counts of the rest."""
    known, others = split_names(names)
    pairs = []
    for name in known:
        owner, tool = split_tool(name)
        pairs.append({"domain": owner, "name": tool} if owner else {"name": tool})
    return {"tools_total": len(names), "tools_other": others, "tools": pairs}


def decorate(record):
    """Final form of a step record before scrubbing: stable lower-case kinds and the tool
    summary. Idempotent, so a fixture can be rebuilt from the private record."""
    record = json.loads(json.dumps(record))
    kind = record.get("kind")
    if kind == "tools_call_HassTurnOn":
        record["kind"] = "tools_call_on"
    elif kind == "tools_call_HassTurnOff":
        record["kind"] = "tools_call_off"
    listed = None
    body = (record.get("response") or {}).get("body")
    if type(body) is dict and type((body.get("result") or {}).get("tools")) is list:
        listed = body["result"]["tools"]
    elif type((record.get("tools_list") or {}).get("tools")) is list:
        listed = record["tools_list"]["tools"]
    if listed is not None:
        names = [t["name"] for t in listed if type(t) is dict and type(t.get("name")) is str]
        record.update(tools_summary(names))
    return record


class Evidence:
    """Private and public records of one run."""

    def __init__(self, env):
        self.env = env
        self.private = []      # full, never tracked
        self.fixtures = {}     # file name -> record
        self.facts = {}        # counts and enums for the summary

    def step(self, name, record, answer):
        self.private.append({"step": name, "record": record,
                             "body_text": answer.get("body_text")})
        self.fixtures[name] = record

    def save_private(self):
        self.save_private_as("steps.jsonl")

    def save_private_as(self, name):
        text = "".join(json.dumps(r, default=str, sort_keys=True) + "\n" for r in self.private)
        write_private(run_dir() / name, text)

    def save_fixtures(self, directory=FIXTURE_DIR):
        deny = deny_values(self.env)
        for name, record in self.fixtures.items():
            write_fixture(Path(directory) / name, decorate(record), self.env.helper_entity, deny)


def helper_state_of(env, scheme):
    return ha_guard.snapshot_states(env, scheme=scheme)[env.helper_entity]


def guarded_helper_call(env, scheme, tool, ident, session_id=None, *, ev, name):
    """One HassTurnOn / HassTurnOff for the helper inside state_guard. Records the helper's
    state before and after. A state change outside the helper raises ha_guard.StateDiffError
    (the caller stops the batch). Returns the answer."""
    message = helper_call_message(env, tool, ident)
    with ha_guard.state_guard(env, scheme=scheme) as before:
        answer = raw_jsonrpc(env, scheme, ASSIST_PATH, message, session_id=session_id)
    after = ha_guard.snapshot_states(env, scheme=scheme)
    ev.facts[name] = {"before": before[env.helper_entity], "after": after[env.helper_entity],
                      "watched": len(before)}
    record = step_record("raw-http" if scheme == "http" else "raw-https",
                         "tools_call_" + ("on" if tool.endswith("HassTurnOn") else "off"), scheme, public_request(message), answer,
                         {"state": {"helper_before": before[env.helper_entity],
                                    "helper_after": after[env.helper_entity],
                                    "watched_count": len(before), "others_changed": 0}})
    ev.step(name, record, answer)
    return answer


def run_scheme(env, scheme, ev, *, gate=None):
    """The raw sequence for one transport. Returns the facts dict."""
    fmt = "raw-" + scheme
    prefix = "raw-" + scheme

    def post(name, kind, message, **kw):
        answer = raw_jsonrpc(env, scheme, ASSIST_PATH, message, gate=gate, **kw)
        ev.step(name, step_record(fmt, kind, scheme, public_request(message), answer), answer)
        return answer

    init = post(prefix + "-initialize.json", "initialize", initialize_message(1))
    result = result_of(init) or {}
    ev.facts[scheme + "_protocol"] = result.get("protocolVersion")
    session = init.get("session_header")
    note = post(prefix + "-notification.json", "notification_initialized",
                notification_message("notifications/initialized"))
    listed = post(prefix + "-tools_list.json", "tools_list", request_message("tools/list", 2))
    names = tool_names(listed)
    known, others = split_names(names)
    ev.facts[scheme + "_tools_known"] = known
    ev.facts[scheme + "_tools_other"] = others
    ev.facts[scheme + "_tools_total"] = len(names)
    ev.facts[scheme + "_statuses"] = {"initialize": init["status"], "notification": note["status"],
                                      "tools_list": listed["status"]}
    # Two read-only variants of tools/list: what a minimal device client may leave out.
    v1 = post(prefix + "-tools_list-accept-json-only.json", "tools_list_accept_json",
              request_message("tools/list", 3), accept="application/json")
    v2 = post(prefix + "-tools_list-no-version-header.json", "tools_list_no_version",
              request_message("tools/list", 4), send_version_header=False)
    ev.facts[scheme + "_variants"] = {"accept_json_only": v1["status"], "no_version_header": v2["status"]}
    ev.facts[scheme + "_session_header"] = bool(session)
    if scheme == "http":
        listed_on, listed_off = listed_helper_tools(names)
        ev.facts["listed_on"] = listed_on == TOOL_ON
        ev.facts["listed_off"] = listed_off == TOOL_OFF
        # What the guard says about the listed names and about the bare ones (no network).
        for label, tool in (("on", TOOL_ON), ("off", TOOL_OFF), ("bare_on", BARE_ON), ("bare_off", BARE_OFF)):
            ev.facts["guard_" + label] = guard_decision(env, tool, gate)
    return ev.facts


def endpoint_probes(env, scheme, ev, *, gate=None):
    """Read-only: one POST initialize to the admin route /api/mcp, one GET to the Assist route."""
    message = initialize_message(1)
    admin = raw_jsonrpc(env, scheme, ADMIN_PATH, message, gate=gate)
    ev.step("endpoint-admin-initialize.json",
            step_record("raw-" + scheme, "admin_route_initialize", scheme, public_request(message), admin),
            admin)
    got = plain_get(env, scheme, ASSIST_PATH)
    ev.step("endpoint-assist-get.json",
            step_record("raw-" + scheme, "assist_route_get", scheme, {"method": "get"}, got), got)
    ev.facts["admin_route_status"] = admin["status"]
    ev.facts["get_status"] = got["status"]


def client_leg(env, scheme, ev, *, gate=None):
    outcome = asyncio.run(handshake(env, scheme, gate=gate))
    record = {"type": "mcp_step", "format": "client-" + scheme, "kind": "handshake",
              "https": scheme == "https", "elapsed_ms": outcome["elapsed_ms"],
              "protocol_version": outcome["protocol_version"],
              "requests": [{"method": m.lower(), "outcome": o.split(":")[0]} for m, o in outcome["requests"]],
              "initialize": outcome["initialize"], "tools_list": outcome["tools_list"]}
    ev.step("client-%s-handshake_initialize_tools_list.json" % scheme, record, {})
    known, others = split_names(outcome["tools"])
    ev.facts["client_protocol"] = outcome["protocol_version"]
    ev.facts["client_tools_known"] = known
    ev.facts["client_tools_other"] = others
    ev.facts["client_version"] = outcome["client_version"]
    ev.facts["client_requests"] = outcome["requests"]
    return outcome


def host_run(env, *, directory=FIXTURE_DIR):
    ha_guard.ExposureGate().check(env)
    ev = Evidence(env)
    try:
        lock = ha_guard.acquire_lock(wait=120)
    except ha_guard.LockBusy:
        raise ControlError("another spike script holds the Home Assistant lock") from None
    with lock:
        before = ha_guard.snapshot_states(env, scheme="http")
        ev.facts["helper_start"] = before[env.helper_entity]
        ev.facts["watched_count"] = len(before)
        try:
            run_scheme(env, "http", ev)
            client = client_leg(env, "http", ev)
            ev.facts["client_agrees_tools"] = (
                sorted(client["tools"]) == sorted(n for n in tool_names_from(ev, "http")))
            endpoint_probes(env, "http", ev)
        except ha_guard.StateDiffError as trip:
            keep_trip(ev, trip)
            raise
        finally:
            with contextlib.suppress(Exception):
                ev.facts["helper_end"] = helper_state_of(env, "http")
        ev.facts["https"] = "not run" if not env.url_https else "pending"
    ev.save_private()
    ev.save_fixtures(directory)
    return ev


def tool_names_from(ev, scheme):
    for item in ev.private:
        if item["step"] == "raw-%s-tools_list.json" % scheme:
            body = item["record"]["response"]["body"]
            return [t["name"] for t in (body or {}).get("result", {}).get("tools", [])]
    return []


def refusals(env, gate=None):
    """Forbidden calls through both paths. Returns [(label, code)]; raises if any is allowed.
    No request is sent: a refusal happens before the network."""
    target = {"name": env.helper_name, "domain": [ha_guard.HELPER_DOMAIN]}
    cases = [
        ("live-context", request_message("tools/call", 1, {"name": "GetLiveContext", "arguments": {}})),
        ("live-context-args", request_message("tools/call", 1, {
            "name": ha_guard.READ_PROBE_TOOL, "arguments": {"name": "x"}})),
        ("bare-name", request_message("tools/call", 2, {"name": BARE_ON, "arguments": dict(target)})),
        ("other-owner", request_message("tools/call", 2, {
            "name": "light__HassTurnOn", "arguments": dict(target)})),
        ("other-tool", request_message("tools/call", 2, {
            "name": "light__HassLightSet", "arguments": dict(target)})),
        ("lookalike", request_message("tools/call", 2, {
            "name": TOOL_ON + " ", "arguments": dict(target)})),
        ("other-name", request_message("tools/call", 3, {
            "name": TOOL_ON, "arguments": dict(target, name=env.helper_name + "x")})),
        ("other-domain", request_message("tools/call", 4, {
            "name": TOOL_ON, "arguments": dict(target, domain=["light"])})),
        ("extra-args", request_message("tools/call", 5, {
            "name": TOOL_ON, "arguments": dict(target, area="x")})),
        ("other-method", request_message("resources/read", 6, {"uri": "x"})),
    ]
    out = []
    for label, message in cases:
        for path_name, run in (("raw", lambda m: raw_jsonrpc(env, "http", ASSIST_PATH, m, gate=gate)),
                               ("client", lambda m: make_guard_check(env, m, gate))):
            try:
                run(message)
            except ha_guard.Refused as refusal:
                out.append((path_name + ":" + label, refusal.code))
                continue
            raise ControlError("a forbidden call was allowed: " + label)
    return out


def make_guard_check(env, message, gate=None):
    """What the client hook does for a POST, without a network or the mcp package."""
    ha_guard.check_jsonrpc(json.dumps(message), env, gate=gate)


def guard_decision(env, tool, gate=None):
    """"allowed" or the refusal code for a helper tools/call with this tool name (no network)."""
    try:
        ha_guard.check_jsonrpc(helper_call_message(env, tool, 9), env, gate=gate)
    except ha_guard.Refused as refusal:
        return "refused:" + refusal.code
    return "allowed"


def guard_fixture_record(env, gate=None):
    """What the guard says about the listed and the bare names (codes only)."""
    out = {}
    for label, tool in (("on", TOOL_ON), ("off", TOOL_OFF), ("bare_on", BARE_ON), ("bare_off", BARE_OFF)):
        decision = guard_decision(env, tool, gate)
        out[label] = {"code": decision.split(":", 1)[1] if ":" in decision else decision}
    return {"type": "mcp_step", "format": "guard", "kind": "guard_helper_names", "https": False,
            "decision": out}


def keep_trip(ev, trip):
    """Keep the evidence of a state trip (private, mode 600), print kind and time, undo nothing."""
    write_private(run_dir() / "trip.json", json.dumps(
        {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "changed": list(trip.changed)}, sort_keys=True))
    ev.save_private_as("steps-trip.jsonl")
    domains = {}
    for entity in trip.changed:
        domains[entity.partition(".")[0]] = domains.get(entity.partition(".")[0], 0) + 1
    print("STATE TRIP at %s: %s; evidence kept under the run directory; nothing undone"
          % (time.strftime("%H:%M:%S"), ", ".join("%s x%d" % kv for kv in sorted(domains.items()))))


def listed_calls(env, *, gate=None, directory=FIXTURE_DIR):
    """The helper pair with the names the server lists: one intent__HassTurnOn and one
    intent__HassTurnOff, each inside state_guard, after the guard and the exposure record
    agree (a refusal raises ha_guard.Refused before any network use). Stops at the first
    unexpected state change and leaves everything as it is. Raises ControlError when the
    helper does not end `off`."""
    for tool in (TOOL_ON, TOOL_OFF):
        ha_guard.check_jsonrpc(helper_call_message(env, tool, 9), env, gate=gate)  # may raise
    ev = Evidence(env)
    with ha_guard.acquire_lock(wait=120):
        init = raw_jsonrpc(env, "http", ASSIST_PATH, initialize_message(1), gate=gate)
        listing = raw_jsonrpc(env, "http", ASSIST_PATH, request_message("tools/list", 2), gate=gate)
        if (listed_helper_tools(tool_names(listing)) != (TOOL_ON, TOOL_OFF)) or init["status"] != 200:
            raise ControlError("the server does not list the expected helper actuators")
        ev.facts["helper_start"] = helper_state_of(env, "http")
        if ev.facts["helper_start"] != "off":
            raise ControlError("the helper is not off at the start; no tools/call")
        try:
            for ident, (tool, label) in enumerate(((TOOL_ON, "on"), (TOOL_OFF, "off")), 3):
                answer = guarded_helper_call(env, "http", tool, ident, ev=ev,
                                             name="raw-http-tools_call-listed-%s.json" % label)
                body = answer.get("body") if type(answer.get("body")) is dict else {}
                result = body.get("result") if type(body.get("result")) is dict else {}
                ev.facts["call_" + label] = {"status": answer["status"], "rpc_error": "error" in body,
                                             "is_error": result.get("isError")}
        except ha_guard.StateDiffError as trip:
            keep_trip(ev, trip)
            raise
        finally:
            with contextlib.suppress(Exception):
                ev.facts["helper_end"] = helper_state_of(env, "http")
    ev.save_private_as("steps-listed-calls.jsonl")
    ev.save_fixtures(directory)
    if ev.facts.get("helper_end") != "off":
        raise ControlError("the helper did not end off")
    return ev


def _placeholder(table, label, value):
    """`Name N` / `Area N`, numbered in order of first appearance; equal values share one."""
    key = value.strip().strip("'\"")
    if key not in table:
        table[key] = "%s %d" % (label, len(table) + 1)
    return table[key]


def _redact_lines(text):
    """The line-based shape redaction of the yaml-like Live Context text. Keys, indentation,
    entry boundaries, domain values and state values (one lower-case word) survive; names,
    aliases, areas and every attribute value become placeholders; every other line becomes
    [[value]]. The output always satisfies scrub.live_context_shape_ok."""
    names, areas, out, attr_col = {}, {}, [], None
    for line in text.split("\n"):
        if line == "" or line == LIVE_CONTEXT_HEADER:
            out.append(line)
            continue
        m = _KEYLINE.fullmatch(line)
        if not m:
            indent = re.match(r" *", line).group(0)[:24]
            dash = "- " if line[len(re.match(r" *", line).group(0)):].startswith("- ") else ""
            out.append(indent + dash + VALUE)
            continue
        prefix = m.group(1) + (m.group(2) or "")
        col, key, value = len(prefix), m.group(3), m.group(4)
        if attr_col is not None and col > attr_col:      # inside attributes: keep the key only
            out.append("%s%s:%s" % (prefix, key, " " + VALUE if value else ""))
            continue
        attr_col = None
        if key == "attributes":
            attr_col = col
            out.append(prefix + "attributes:")
        elif key not in _ENTRY_KEYS:
            out.append(m.group(1) + (m.group(2) or "") + VALUE)
        elif not value:
            out.append("%s%s:" % (prefix, key))
        elif key in _NAME_KEYS:
            out.append("%s%s: %s" % (prefix, key, _placeholder(names, "Name", value)))
        elif key in _AREA_KEYS:
            out.append("%s%s: %s" % (prefix, key, _placeholder(areas, "Area", value)))
        elif key in _ENUM_KEYS and _ENUM_VALUE.fullmatch(value):
            out.append("%s%s: %s" % (prefix, key, value))
        else:
            out.append("%s%s: %s" % (prefix, key, VALUE))
    return "\n".join(out)


def shape_redact_live_context(text):
    """Keep the structure of a GetLiveContext text and drop every real value (D-16, A1).
    Home Assistant's MCP server puts the yaml-like text inside {"result": "<text>"} (live
    probe 03-01: no "success" key). A "success" bool is kept when a version sends one; other
    members are dropped and the result is redacted."""
    if type(text) is not str:
        raise ControlError("the live context answer has no text")
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
        if type(obj) is dict:
            out = {}
            if type(obj.get("success")) is bool:
                out["success"] = obj["success"]
            if type(obj.get("result")) is str:
                out["result"] = _redact_lines(obj["result"])
            return json.dumps(out)
    return _redact_lines(text)


def redact_live_context_answer(answer):
    """A copy of the raw answer body with every text block shape-redacted and
    structuredContent dropped (noted by a flag). Returns (body, stats)."""
    body = json.loads(json.dumps(answer.get("body")))
    result = (body or {}).get("result") if type(body) is dict else None
    if type(result) is not dict or type(result.get("content")) is not list:
        raise ControlError("the live context answer has no content list")
    stats = {"blocks": 0, "text_bytes": 0, "json_wrapped": False}
    for item in result["content"]:
        if type(item) is dict and type(item.get("text")) is str:
            stats["blocks"] += 1
            stats["text_bytes"] += len(item["text"].encode("utf-8"))
            stats["json_wrapped"] = stats["json_wrapped"] or item["text"].startswith("{")
            item["text"] = shape_redact_live_context(item["text"])
        elif type(item) is dict:
            item.pop("text", None)
    if "structuredContent" in result:
        del result["structuredContent"]
        result["structured_content_dropped"] = True
    return body, stats


def read_live_context(env, *, gate=None, directory=FIXTURE_DIR, private_dir=None, lock_path=None):
    """The one read-only probe (D-21): initialize, notifications/initialized, tools/list, and
    one tools/call of homeassistant__GetLiveContext with {}; nothing else is sent. Stops before
    the call (NotListed) when tools/list lacks the exact tool name. The full answer is kept
    privately (mode 600); the fixture gets the shape-redacted form. Returns the stats dict."""
    def post(message):
        return raw_jsonrpc(env, "http", ASSIST_PATH, message, gate=gate)

    scrub = ha_env.load_repo_module("scrub", "tools", "ci", "scrub.py")
    message = request_message("tools/call", 3, {"name": ha_guard.READ_PROBE_TOOL, "arguments": {}})
    ha_guard.check_jsonrpc(message, env, gate=gate)   # no exposure record: refuse before any request
    with ha_guard.acquire_lock(lock_path, wait=120):
        init = post(initialize_message(1))
        if init["status"] != 200:
            raise ControlError("initialize answered %s" % init["status"])
        post(notification_message("notifications/initialized"))
        listing = post(request_message("tools/list", 2))
        if ha_guard.READ_PROBE_TOOL not in tool_names(listing):
            raise NotListed("live context tool not listed")
        answer = post(message)
    private = Path(private_dir) if private_dir is not None else ha_env.local_dir() / PROBE_DIR_NAME
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(private, 0o700)
    write_private(private / "live-context.raw.json",
                  json.dumps(step_record("raw-http", "tools_call_live_context", "http",
                                         public_request(message), answer), sort_keys=True) + "\n")
    if answer["status"] != 200:
        raise ControlError("tools/call answered %s" % answer["status"])
    body, stats = redact_live_context_answer(answer)
    record = step_record("raw-http", "tools_call_live_context", "http", public_request(message),
                         dict(answer, body=body))
    for item in body["result"]["content"]:
        if type(item) is dict and type(item.get("text")) is str and not scrub.live_context_shape_ok(item["text"]):
            raise ControlError("the redacted text would not survive the scrub check; nothing written")
    write_fixture(Path(directory) / LIVE_CONTEXT_FIXTURE, record, env.helper_entity, deny_values(env))
    return stats


def rebuild_fixtures(env, directory=FIXTURE_DIR):
    """Rewrite every fixture from the private records of the runs (no network)."""
    deny = deny_values(env)
    count = 0
    for name in ("steps.jsonl", "steps-listed-calls.jsonl"):
        path = run_dir() / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            write_fixture(Path(directory) / item["step"], decorate(item["record"]), env.helper_entity, deny)
            count += 1
    write_fixture(Path(directory) / "guard-helper-names.json", guard_fixture_record(env),
                  env.helper_entity, deny)
    return count + 1


def summary_lines(ev):
    f = ev.facts
    lines = []
    for key in sorted(f):
        if key in ("client_requests",):
            continue
        lines.append("%s = %s" % (key, json.dumps(f[key], sort_keys=True)))
    lines.append("client_requests = %s" % ", ".join("%s:%s" % (m, o) for m, o in f.get("client_requests", [])))
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=("refusals", "host", "fixtures", "listed-calls",
                                                   "read-live-context"))
    args = parser.parse_args(argv)
    try:
        env = ha_env.load()
        if args.command == "refusals":
            for label, code in refusals(env):
                print("refused %-28s %s" % (label, code))
            return 0
        if args.command == "fixtures":
            print("rebuilt %d fixtures" % rebuild_fixtures(env))
            return 0
        if args.command == "read-live-context":
            stats = read_live_context(env)
            print("text blocks = %d, text bytes = %d, json wrapped = %s"
                  % (stats["blocks"], stats["text_bytes"], stats["json_wrapped"]))
            print("read-live-context: ok, redacted fixture written")
            return 0
        if args.command == "listed-calls":
            ev = listed_calls(env)
            for line in summary_lines(ev):
                print(line)
            return 0
        ev = host_run(env)
        for line in summary_lines(ev):
            print(line)
        return 0
    except ha_guard.StateDiffError:
        return 3
    except NotListed as error:
        print("mcp_control: %s" % error, file=sys.stderr)
        return 3
    except (ControlError, ha_guard.Refused, ha_guard.HaError, ha_env.HaEnvError) as error:
        print("mcp_control: %s" % ha_env_safe(env if "env" in locals() else None, error), file=sys.stderr)
        return 2


def ha_env_safe(env, error):
    text = str(error)
    return env.redact(text) if env is not None else text


if __name__ == "__main__":
    sys.exit(main())
