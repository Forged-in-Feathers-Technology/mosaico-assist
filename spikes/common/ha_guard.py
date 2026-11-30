#!/usr/bin/env python3
"""Refusals for everything the spikes send to a real Home Assistant (D-06, T-01-64).

The rule is deny by default. Nothing in a spike may actuate, rename, delete or reconfigure
a device or helper in the user's home, except the one test helper `HA_HELPER_NAME`, and
nothing may reach an LLM agent with a sentence that could make it act. Standard library
only; no optional package is imported.

  check_call(name, args, env)          the single decision: returns what the call may do
                                       ("read", "none", "helper") or raises Refused
  check_ws_message(msg, env)           the same for a Home Assistant WebSocket message
  check_jsonrpc(msg, env)              the same for an MCP JSON-RPC message
  parse_strict(text)                   JSON parser that refuses duplicate keys
  ExposureGate                         .local/ha_exposure.json, at most 24 h old
  snapshot_states / diff_states        before/after comparison of everything that could
  state_guard                          actuate; abort on any change except the helper
  acquire_lock                         one spike at a time against Home Assistant

What is allowed (everything else is refused, with a short code)
  MCP         initialize, notifications/initialized, notifications/cancelled, tools/list,
              tools/call of intent__HassTurnOn or intent__HassTurnOff (the names Home Assistant
              2026.11 lists: owner domain, two underscores, intent; the bare names are not
              accepted) whose arguments are exactly
              {"name": <HA_HELPER_NAME, exact>, "domain": ["input_boolean"]};
              and, as the one read-only probe (D-21, plan 03-01), tools/call of
              homeassistant__GetLiveContext with empty arguments {} (class read; the bare name
              GetLiveContext and any non-empty arguments stay refused)
  WebSocket   auth/current_user, get_config, ping, assist_pipeline/pipeline/list,
              assist_pipeline/pipeline/get, conversation/process, assist_pipeline/run
              and, as the two read-only probes of plan 04-01 (class read, no exposure record):
              subscribe_entities, keys id/type/entity_ids only, entity_ids a non-empty list
              drawn from {HA_HELPER_ENTITY, PROBE_ENTITIES}; and render_template, keys
              id/type/template (optional integer timeout), template exactly SATELLITE_TEMPLATE
              with __NAME__ replaced by a name matching ^[A-Za-z0-9 _-]{1,32}$
  conversation/process, and assist_pipeline/run from start_stage intent, need a text that
  is in the fixed utterance table and whose actuation class is `helper` or `none`; class
  `open` is refused. assist_pipeline/run from stt to intent or tts (recorded audio, so no
  text is visible) needs `utterance_id`, the id of such a row. stt to stt and tts to tts
  runs cannot reach the intent stage and need no row.

The utterance table
  `spikes/03-ha-payloads/scripts/capture.py` (plan 01-11) must define, at module level and
  as a plain literal, a list `UTTERANCES` of dicts with the keys `id`, `text` and
  `actuation` (`helper`, `none` or `open`). The guard reads the file with `ast` and never
  runs it. Until that file exists, or when the table is not a literal, malformed, has a
  duplicate id or text, or a `helper` row that does not name the helper, every call that
  needs the table is refused. Texts are compared exactly (no case folding, no trimming).

Exposure gate
  tools/call and every call that can reach the intent stage also need `.local/ha_exposure.json`
  (owned by the user, not writable by others, written at most 24 hours ago, with
  helper_entity and helper_name equal to the settings file and exposures_confirmed true).

Reasons are fixed codes. A refusal never repeats a value it was given (entity names and
sentences are private).
"""
import ast
import contextlib
import fcntl
import http.client
import json
import math
import os
import re
import ssl
import stat
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import ha_env

# Exact strings, compared with `in` on a tuple of str: no prefix, case, space or look-alike match.
HELPER_ACTUATORS = ("intent__HassTurnOn", "intent__HassTurnOff")
# D-21: the one read-only tool call admitted besides the helper pair; empty arguments only.
READ_PROBE_TOOL = "homeassistant__GetLiveContext"
HELPER_DOMAIN = "input_boolean"
# Plan 04-01 (RESEARCH A4/A5): the two fixed helpers of the question bridge (D-21) and the one
# fixed satellite-discovery template (D-22), the only things subscribe_entities and
# render_template may carry. __NAME__ is replaced by the name the device advertises.
PROBE_ENTITIES = tuple("input_text." + name for name in ("mosaico_question", "mosaico_answer"))  # built: no entity id literal in a tracked file
SATELLITE_TEMPLATE = (
    "{% set ns = namespace(ids=[]) %}"
    "{% for e in integration_entities('wyoming') %}"
    "{% if e.startswith('assist_satellite.') and device_attr(device_id(e), 'name') == '__NAME__' %}"
    "{% set ns.ids = ns.ids + [e] %}{% endif %}{% endfor %}{{ ns.ids | join(',') }}")
TEMPLATE_NAME_SLOT = "__NAME__"
TEMPLATE_MAX_TIMEOUT_S = 60
ACTUATION_CLASSES = ("helper", "none", "open")
MAX_EXPOSURE_AGE_S = 24 * 3600
MAX_PIPELINE_TIMEOUT_S = 60
SAMPLE_RATE = 16000
STAGES = ("wake_word", "stt", "intent", "tts")
UTTERANCE_SOURCE = ("spikes", "03-ha-payloads", "scripts", "capture.py")

# Domains whose entities are compared before and after a run. The first six are the plan's;
# the rest can also act on a home and keep a stable state. Attributes are never read.
WATCHED_DOMAINS = ("light", "switch", "cover", "lock", "alarm_control_panel", "input_boolean",
                   "fan", "climate", "valve", "siren", "humidifier", "water_heater")

_MAX_NODES = 2000
_MAX_DEPTH = 8
_MAX_STRING = 4096
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_TEMPLATE_NAME = re.compile(r"^[A-Za-z0-9 _-]{1,32}$")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8}){0,2}$")


class Refused(Exception):
    """A call the guard will not allow. `code` says why; the message holds no value."""

    def __init__(self, code):
        super().__init__("refused: " + code)
        self.code = code


class StateDiffError(Exception):
    """Something other than the helper changed during a run. `changed` holds the entity
    ids for the caller; the message holds only counts per domain."""

    def __init__(self, changed, detail=None):
        self.changed = tuple(changed)
        domains = {}
        for entity in self.changed:
            domain = entity.partition(".")[0]
            domains[domain] = domains.get(domain, 0) + 1
        text = ", ".join("%s x%d" % (d, n) for d, n in sorted(domains.items()))
        super().__init__("state changed during the run (%s)" % (detail or text or "none"))


class LockBusy(Exception):
    """Another spike script holds the Home Assistant lock."""


class HaError(Exception):
    """A failed request. The message never holds a token, host, entity or sentence."""


# ----------------------------------------------------------------- strict values

def _plain(value, depth=0, budget=None):
    """Refuse anything that is not an exact JSON value: only dict, list, str, int, float,
    bool and None of exactly those types (no subclasses, no tuples, no bytes), dict keys
    that are exact str, bounded depth, size and string length, finite numbers."""
    if budget is None:
        budget = [_MAX_NODES]
    budget[0] -= 1
    if budget[0] < 0 or depth > _MAX_DEPTH:
        raise Refused("too-large")
    kind = type(value)
    if value is None or kind is bool or kind is int:
        return
    if kind is float:
        if not math.isfinite(value):
            raise Refused("bad-json-type")
        return
    if kind is str:
        if len(value) > _MAX_STRING or "\x00" in value:
            raise Refused("bad-string")
        return
    if kind is list:
        for item in value:
            _plain(item, depth + 1, budget)
        return
    if kind is dict:
        for key, item in value.items():
            if type(key) is not str or len(key) > 200:
                raise Refused("bad-json-type")
            _plain(item, depth + 1, budget)
        return
    raise Refused("bad-json-type")


def _pairs(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise Refused("duplicate-key")
        seen[key] = value
    return seen


def _no_constant(_name):
    raise Refused("bad-json-type")


def parse_strict(text):
    """json.loads that refuses duplicate object keys and NaN/Infinity: two parsers must
    not be able to read the same text differently."""
    if type(text) is not str:
        raise Refused("bad-json-type")
    try:
        return json.loads(text, object_pairs_hook=_pairs, parse_constant=_no_constant)
    except Refused:
        raise
    except (ValueError, RecursionError):
        raise Refused("bad-json") from None


def _keys(args, required, optional=()):
    """args must hold every key in `required` and no key outside required + optional."""
    for key in required:
        if key not in args:
            raise Refused("missing-" + key.replace("_", "-"))
    for key in args:
        if key not in required and key not in optional:
            raise Refused("extra-args")


def _safe_id(value):
    if value is not None and not (type(value) is str and _SAFE_ID.match(value)):
        raise Refused("bad-id")


# --------------------------------------------------------------- utterance table

class UtteranceTable:
    """Rows of the fixed utterance table, by exact text and by id."""

    def __init__(self, rows):
        self.by_text = {}
        self.by_id = {}
        for row in rows:
            if type(row) is not dict:
                raise Refused("table-unreadable")
            try:
                ident, text, actuation = row["id"], row["text"], row["actuation"]
            except KeyError:
                raise Refused("table-unreadable") from None
            if (type(ident) is not str or type(text) is not str or not text
                    or type(actuation) is not str or actuation not in ACTUATION_CLASSES
                    or not _SAFE_ID.match(ident)):
                raise Refused("table-unreadable")
            if ident in self.by_id or text in self.by_text:
                raise Refused("table-unreadable")
            self.by_id[ident] = (text, actuation)
            self.by_text[text] = (ident, actuation)
        if not self.by_id:
            raise Refused("table-unreadable")


def load_utterances(path=None):
    """The table from capture.py, read as a literal without running the file. Raises
    Refused (fail closed) when the file or the table is missing or malformed."""
    path = Path(path) if path is not None else ha_env.repo_file(*UTTERANCE_SOURCE)
    try:
        with open(path, "rb") as handle:
            raw = handle.read(1024 * 1024 + 1)
    except OSError:
        raise Refused("table-missing") from None
    if len(raw) > 1024 * 1024:
        raise Refused("table-unreadable")
    try:
        tree = ast.parse(raw, filename="capture.py")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise Refused("table-unreadable") from None
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "UTTERANCES" for t in node.targets):
            nodes.append(node)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                and node.target.id == "UTTERANCES" and node.value is not None:
            nodes.append(node)
    if len(nodes) != 1:
        raise Refused("table-missing" if not nodes else "table-unreadable")
    try:
        rows = ast.literal_eval(nodes[0].value)
    except (ValueError, TypeError, SyntaxError, RecursionError, MemoryError):
        raise Refused("table-unreadable") from None
    if type(rows) is not list:
        raise Refused("table-unreadable")
    return UtteranceTable(rows)


def _class_allowed(actuation, text, env):
    if actuation == "open":
        raise Refused("utterance-class-open")
    if actuation == "helper" and env.helper_name.lower() not in text.lower():
        raise Refused("utterance-helper-unnamed")


# ---------------------------------------------------------------- exposure gate

class ExposureGate:
    """`.local/ha_exposure.json`: the record that the user checked what Assist exposes."""

    def __init__(self, path=None, max_age_s=MAX_EXPOSURE_AGE_S, clock=time.time):
        self._path = path
        self.max_age_s = max_age_s
        self._clock = clock

    @property
    def path(self):
        if self._path is not None:
            return Path(self._path)
        return ha_env.local_dir() / "ha_exposure.json"

    def check(self, env):
        """Return the record or raise Refused('no-exposure')."""
        try:
            path = self.path
            fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except (OSError, RuntimeError):
            raise Refused("no-exposure") from None
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) & 0o022 or info.st_size > 64 * 1024):
                raise Refused("no-exposure")
            age = self._clock() - info.st_mtime
            if age > self.max_age_s or age < -300:
                raise Refused("no-exposure")
            with os.fdopen(fd, "rb", closefd=False) as handle:
                raw = handle.read(64 * 1024 + 1)
        finally:
            os.close(fd)
        try:
            record = parse_strict(raw.decode("utf-8"))
        except (UnicodeDecodeError, Refused):
            raise Refused("no-exposure") from None
        if type(record) is not dict or record.get("exposures_confirmed") is not True:
            raise Refused("no-exposure")
        if (type(record.get("helper_entity")) is not str or type(record.get("helper_name")) is not str
                or record["helper_entity"] != env.helper_entity
                or record["helper_name"] != env.helper_name):
            raise Refused("no-exposure")
        stamp = record.get("written_at")
        if stamp is not None:
            if type(stamp) not in (int, float) or isinstance(stamp, bool):
                raise Refused("no-exposure")
            age = self._clock() - stamp
            if age > self.max_age_s or age < -300:
                raise Refused("no-exposure")
        return record

    def write(self, env, counts):
        """Write the record (mode 600, atomically). `counts` is {domain: number exposed}."""
        if type(counts) is not dict or not all(
                type(k) is str and type(v) is int and v >= 0 for k, v in counts.items()):
            raise ValueError("counts must be {domain: non-negative int}")
        record = {"helper_entity": env.helper_entity, "helper_name": env.helper_name,
                  "exposures_confirmed": True, "written_at": int(self._clock()),
                  "counts": dict(sorted(counts.items()))}
        path = self.path
        fd, tmp = tempfile.mkstemp(prefix=".ha_exposure.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(record, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            raise
        return path


# ------------------------------------------------------------------- the decision

def _check_text_run(text, utterance_table, env, gate):
    if utterance_table is None:
        utterance_table = load_utterances()
    row = utterance_table.by_text.get(text) if type(text) is str else None
    if row is None:
        raise Refused("utterance-not-in-table")
    _class_allowed(row[1], text, env)
    gate.check(env)
    return row[1]


def _check_process(args, env, gate, utterances):
    _keys(args, ("text",), ("language", "conversation_id", "agent_id", "device_id",
                            "satellite_id"))
    language = args.get("language")
    if language is not None and not (type(language) is str and _LANGUAGE.match(language)):
        raise Refused("bad-id")
    for key in ("conversation_id", "agent_id", "device_id", "satellite_id"):
        _safe_id(args.get(key))
    return _check_text_run(args["text"], utterances, env, gate)


def _check_run(args, env, gate, utterances, utterance_id):
    _keys(args, ("start_stage", "end_stage", "input", "timeout"),
          ("pipeline", "conversation_id", "device_id"))
    start, end = args["start_stage"], args["end_stage"]
    if type(start) is not str or type(end) is not str or start not in STAGES or end not in STAGES:
        raise Refused("run-stage-not-allowed")
    if STAGES.index(end) < STAGES.index(start):
        raise Refused("run-stage-not-allowed")
    timeout = args["timeout"]
    if (type(timeout) not in (int, float) or isinstance(timeout, bool)
            or not 0 < timeout <= MAX_PIPELINE_TIMEOUT_S):
        raise Refused("bad-timeout")
    _safe_id(args.get("pipeline"))
    _safe_id(args.get("conversation_id"))
    _safe_id(args.get("device_id"))
    given = args["input"]
    if type(given) is not dict:
        raise Refused("bad-args-type")

    if (start, end) == ("stt", "stt"):
        _keys(given, ("sample_rate",))
        if given["sample_rate"] != SAMPLE_RATE or type(given["sample_rate"]) is not int:
            raise Refused("bad-input")
        return "none"  # stops before the intent stage: nothing can be acted on
    if (start, end) == ("tts", "tts"):
        _keys(given, ("text",))
        if type(given["text"]) is not str or not given["text"] or len(given["text"]) > 1000:
            raise Refused("bad-input")
        return "none"  # speaks a string: no intent stage
    if start == "intent":
        _keys(given, ("text",))
        return _check_text_run(given["text"], utterances, env, gate)
    if start == "stt" and end in ("intent", "tts"):
        _keys(given, ("sample_rate",))
        if given["sample_rate"] != SAMPLE_RATE or type(given["sample_rate"]) is not int:
            raise Refused("bad-input")
        # Recorded audio: the guard cannot hear it, so the caller names the table row the
        # recording belongs to and the row decides.
        if type(utterance_id) is not str:
            raise Refused("utterance-id-required")
        table = utterances if utterances is not None else load_utterances()
        row = table.by_id.get(utterance_id)
        if row is None:
            raise Refused("utterance-not-in-table")
        _class_allowed(row[1], row[0], env)
        gate.check(env)
        return row[1]
    raise Refused("run-stage-not-allowed")


def satellite_template(name):
    """SATELLITE_TEMPLATE for a device name, or Refused('template-name-invalid')."""
    if type(name) is not str or not _TEMPLATE_NAME.match(name):
        raise Refused("template-name-invalid")
    return SATELLITE_TEMPLATE.replace(TEMPLATE_NAME_SLOT, name)


def _check_subscribe_entities(args, env):
    _keys(args, ("entity_ids",))
    ids = args["entity_ids"]
    if type(ids) is not list:
        raise Refused("bad-args-type")
    if not ids:
        raise Refused("subscribe-empty")
    allowed = (env.helper_entity,) + PROBE_ENTITIES
    for entity in ids:
        if type(entity) is not str or entity not in allowed:
            raise Refused("subscribe-entity-not-allowed")
    return "read"


def _check_render_template(args):
    _keys(args, ("template",), ("timeout",))
    if "timeout" in args:
        timeout = args["timeout"]
        if type(timeout) is not int or not 0 < timeout <= TEMPLATE_MAX_TIMEOUT_S:
            raise Refused("bad-timeout")
    template = args["template"]
    if type(template) is not str:
        raise Refused("bad-args-type")
    head, _, tail = SATELLITE_TEMPLATE.partition(TEMPLATE_NAME_SLOT)
    if (len(template) < len(head) + len(tail) or not template.startswith(head)
            or not template.endswith(tail)):
        raise Refused("template-not-allowed")
    satellite_template(template[len(head):len(template) - len(tail)])
    return "read"


def _check_tools_call(args, env, gate):
    _keys(args, ("name", "arguments"))
    tool = args["name"]
    if type(tool) is str and tool == READ_PROBE_TOOL:
        arguments = args["arguments"]
        if type(arguments) is not dict:
            raise Refused("bad-args-type")
        if len(arguments) != 0:
            raise Refused("bad-args")
        gate.check(env)
        return "read"
    if type(tool) is not str or tool not in HELPER_ACTUATORS:
        raise Refused("tool-not-allowed")
    arguments = args["arguments"]
    if type(arguments) is not dict:
        raise Refused("bad-args-type")
    _keys(arguments, ("name", "domain"))
    target = arguments["name"]
    if type(target) is not str or target != env.helper_name:
        raise Refused("name-mismatch")
    domain = arguments["domain"]
    if type(domain) is not list or len(domain) != 1 or type(domain[0]) is not str \
            or domain[0] != HELPER_DOMAIN:
        raise Refused("domain-mismatch")
    gate.check(env)
    return "helper"


_NOTIFICATIONS = ("notifications/initialized", "notifications/cancelled")

# Which names each wire format may carry. check_call accepts the union (its `name` is either
# a method or a type); the two wrappers hold a message to its own list, so an MCP method sent
# as a WebSocket type, or the other way round, is refused.
RPC_METHODS = frozenset(("initialize", "tools/list", "tools/call") + _NOTIFICATIONS)
WS_TYPES = frozenset((
    "auth/current_user", "get_config", "ping", "assist_pipeline/pipeline/list",
    "assist_pipeline/pipeline/get", "conversation/process", "assist_pipeline/run",
    "subscribe_entities", "render_template"))


def check_call(name, args, env, *, gate=None, utterances=None, utterance_id=None):
    """Decide one call. `name` is an MCP method or a WebSocket message type, `args` its
    parameters (the message without `type` and `id`, or the JSON-RPC `params`). Returns
    "read" (cannot change anything), "none" (a pipeline step that cannot reach an intent)
    or "helper" (may toggle the helper), or raises Refused. Structure is checked before
    the exposure record, so a refusal code always names the real reason.

    `gate` and `utterances` are for tests; by default the gate reads `.local/` and the
    table comes from capture.py. `utterance_id` names the table row of a recorded-audio run.
    """
    if type(env) is not ha_env.HaEnv:
        raise Refused("no-env")
    if type(name) is not str:
        raise Refused("bad-name-type")
    if args is None:
        args = {}
    if type(args) is not dict:
        raise Refused("bad-args-type")
    _plain(args)
    if gate is None:
        gate = ExposureGate()

    if name == "tools/call":
        return _check_tools_call(args, env, gate)
    if name == "tools/list":
        _keys(args, (), ("cursor",))
        if "cursor" in args and type(args["cursor"]) is not str:
            raise Refused("bad-args-type")
        return "read"
    if name == "initialize":
        _keys(args, (), ("protocolVersion", "capabilities", "clientInfo"))
        return "read"
    if name in _NOTIFICATIONS:
        _keys(args, (), ("requestId", "reason", "_meta"))
        return "read"
    if name in ("auth/current_user", "get_config", "ping", "assist_pipeline/pipeline/list"):
        _keys(args, ())
        return "read"
    if name == "assist_pipeline/pipeline/get":
        _keys(args, ("pipeline_id",))
        _safe_id(args["pipeline_id"])
        if type(args["pipeline_id"]) is not str:
            raise Refused("bad-id")
        return "read"
    if name == "subscribe_entities":
        return _check_subscribe_entities(args, env)
    if name == "render_template":
        return _check_render_template(args)
    if name == "conversation/process":
        return _check_process(args, env, gate, utterances)
    if name == "assist_pipeline/run":
        return _check_run(args, env, gate, utterances, utterance_id)
    raise Refused("method-not-allowed")


def check_ws_message(message, env, **kwargs):
    """check_call for a WebSocket message (a dict or JSON text) with `id` and `type`."""
    if type(message) is str:
        message = parse_strict(message)
    if type(message) is not dict:
        raise Refused("bad-args-type")
    _plain(message)
    if "type" not in message:
        raise Refused("missing-type")
    msg_id = message.get("id")
    if type(msg_id) is not int or msg_id < 1:
        raise Refused("bad-id")
    if type(message["type"]) is not str or message["type"] not in WS_TYPES:
        raise Refused("method-not-allowed")
    rest = {k: v for k, v in message.items() if k not in ("id", "type")}
    return check_call(message["type"], rest, env, **kwargs)


def check_jsonrpc(message, env, **kwargs):
    """check_call for an MCP JSON-RPC message (a dict or JSON text). Batches, responses
    and any key outside jsonrpc/id/method/params are refused."""
    if type(message) is str:
        message = parse_strict(message)
    if type(message) is not dict:
        raise Refused("batch-or-bad-message")
    _plain(message)
    if set(message) - {"jsonrpc", "id", "method", "params"}:
        raise Refused("extra-args")
    if type(message.get("jsonrpc")) is not str or message["jsonrpc"] != "2.0":
        raise Refused("bad-jsonrpc")
    method = message.get("method")
    if type(method) is not str:
        raise Refused("bad-name-type")
    if method not in RPC_METHODS:
        raise Refused("method-not-allowed")
    if "params" in message and message["params"] is None:
        raise Refused("bad-args-type")
    if method.startswith("notifications/"):
        if "id" in message:
            raise Refused("bad-id")
    elif type(message.get("id")) not in (int, str):
        raise Refused("bad-id")
    return check_call(method, message.get("params", {}), env, **kwargs)


# ----------------------------------------------------------------- state guard

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None  # a redirect would carry the credential elsewhere


def _opener(env):
    handlers = [urllib.request.ProxyHandler({}), _NoRedirect()]
    if env.url_https and env.ca_pem:
        handlers.append(urllib.request.HTTPSHandler(
            context=ssl.create_default_context(cafile=env.ca_pem)))
    return urllib.request.build_opener(*handlers)


def snapshot_states(env, *, scheme=None, timeout=10.0, opener=None):
    """{entity_id: state} for the watched domains, read with one GET of /api/states.
    Only ids and states are kept; attributes are dropped on arrival and nothing is written
    to disk. Raises HaError (no values in the message) on any failure, and when the helper
    is not in the answer."""
    scheme = scheme or ("https" if env.url_https else "http")
    base = env.url_https if scheme == "https" else env.url_http
    if not base:
        raise HaError("no %s URL in the settings file" % scheme)
    request = urllib.request.Request(
        base + "/api/states", method="GET",
        headers={"Authorization": "Bearer " + env.bearer(), "Accept": "application/json"})
    try:
        with (opener or _opener(env)).open(request, timeout=timeout) as response:
            if response.status != 200:
                raise HaError("GET /api/states answered %d" % response.status)
            raw = response.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024:
            raise HaError("GET /api/states answer is too large")
        body = json.loads(raw)
    except HaError:
        raise
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        raise HaError("GET /api/states answered %d" % code) from None
    except (urllib.error.URLError, OSError, ssl.SSLError, http.client.HTTPException,
            ValueError) as error:
        raise HaError("GET /api/states failed (%s)" % type(error).__name__) from None
    if type(body) is not list:
        raise HaError("GET /api/states did not return a list")
    snapshot = {}
    for item in body:
        if type(item) is not dict:
            continue
        entity, state = item.get("entity_id"), item.get("state")
        if type(entity) is str and type(state) is str and entity.partition(".")[0] in WATCHED_DOMAINS:
            snapshot[entity] = state
    if env.helper_entity not in snapshot:
        raise HaError("the helper is not in the states answer")
    return snapshot


def diff_states(before, after, helper_entity):
    """Compare two snapshots. Only the helper may differ; an entity that appeared or
    vanished counts as a change. Raises StateDiffError, otherwise returns True when the
    helper itself changed and False when nothing did."""
    if helper_entity not in before or helper_entity not in after:
        raise StateDiffError([], "the helper is missing from a snapshot")
    changed = sorted(entity for entity in set(before) | set(after)
                     if entity != helper_entity and before.get(entity) != after.get(entity))
    if changed:
        raise StateDiffError(changed)
    return before[helper_entity] != after[helper_entity]


@contextlib.contextmanager
def state_guard(env, **kwargs):
    """Snapshot, run the body, snapshot again and abort on any change but the helper's.
    The comparison also runs when the body fails; a state change wins over that error."""
    before = snapshot_states(env, **kwargs)
    try:
        yield before
    except BaseException as error:
        try:
            diff_states(before, snapshot_states(env, **kwargs), env.helper_entity)
        except StateDiffError as diff:
            raise diff from error
        raise
    diff_states(before, snapshot_states(env, **kwargs), env.helper_entity)


# ------------------------------------------------------------------------- lock

class HaLock:
    """An exclusive flock on the lock file; released by release(), the with-block or exit."""

    def __init__(self, fd):
        self._fd = fd

    def release(self):
        if self._fd is not None:
            fd, self._fd = self._fd, None
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.release()

    def __del__(self):
        with contextlib.suppress(Exception):
            self.release()


def acquire_lock(path=None, wait=0.0, poll=0.1):
    """Take the exclusive lock `.local/ha.lock`, waiting up to `wait` seconds. Raises
    LockBusy when another script holds it. The kernel drops the lock when the holder dies."""
    path = Path(path) if path is not None else ha_env.local_dir() / "ha.lock"
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return HaLock(fd)
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise LockBusy("another spike script holds the Home Assistant lock") from None
            time.sleep(poll)
        except BaseException:
            os.close(fd)
            raise
