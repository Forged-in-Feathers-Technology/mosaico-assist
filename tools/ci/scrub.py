#!/usr/bin/env python3
"""Default-deny scrubber for Home Assistant payloads and serial logs (D-08, T-01-18).

Everything captured from a real home goes through this before it is written
to a tracked path. Standard library only.

  scrub.py --mode ha-json|serial|text IN OUT [--helper NAME] [--deny VALUE ...]
  scrub.py --check FILE [--check FILE ...] [--mode MODE] [--helper NAME]

Modes
  ha-json   default-deny. Object keys, numbers, booleans and null survive.
            A string survives only when its key is on a fixed keep list and the
            value has a safe shape, or it is an allowed enum, a Home Assistant
            service name, an ISO timestamp, or the configured helper. Every
            other string becomes [[redacted:N]] (N = its length) or a typed
            marker. Input must be JSON or JSON lines; a line that is not JSON
            is refused rather than guessed at.
  serial    regex rules for device logs (text rules plus bare 12-hex serials)
  text      regex rules for prose, markdown and logs

Markers: [[token]] [[host]] [[ip]] [[mac]] [[ssid]] [[entity]] [[person]]
[[id]] and [[redacted:N]]. Inside one run, equal inputs get equal markers
([[ip:1]] stays [[ip:1]]), so timing and correlation analysis still works. The
mapping lives in memory only and is never written anywhere.

--check FILE exits 1 if any rule would still change the file. It prints the
rule and the line, never the matched value. A .json/.jsonl file that looks like
a Home Assistant or MCP payload (jsonrpc, WebSocket envelopes, assist events)
is also held to the default-deny rule; a .log file is checked as serial.

Output is written to a temporary file beside the target and renamed, only after
the scrub finished and the result passed its own check. An interrupted run
leaves no file at the target path.

Exit codes: 0 ok, 1 findings (--check) or the output failed its own check,
2 usage or input error.
"""
import argparse
import ipaddress
import json
import os
import re
import sys
import tempfile
from pathlib import Path

DEFAULT_HELPER = "input_boolean.mosaico_test_lamp"
# Fixed identifiers the project itself defines or documents (ma_ha_proto.h and docs/HA-BENCH.md):
# the two question helpers, the two presence helpers (plan 04-19), the documented script, and the public Home Assistant service names the
# docs tell the user to call. They are not a household's data, so the TEXT rule keeps exactly these
# strings; the JSON rules and every other entity id are unchanged.
PROJECT_PUBLIC_IDS = frozenset((
    "input_text.mosaico_question", "input_text.mosaico_answer", "script.mosaico_ask",
    "assist_satellite.announce", "assist_satellite.ask_question",
    "assist_satellite.start_conversation", "input_text.set_value",
    "input_boolean.mosaico_occupied", "input_boolean.mosaico_camera",
))

REDACTIONS = {
    "token": "access tokens, Bearer values, JWTs, passwords, pre-shared keys, long hex/base64 secrets",
    "host": "host names (URL hosts, .local and similar, hostname= values)",
    "ip": "IPv4 and IPv6 addresses",
    "mac": "MAC and Bluetooth addresses, 12-hex USB serials",
    "ssid": "Wi-Fi network names",
    "entity": "entity ids and friendly names other than the helper",
    "person": "person, user and account names, e-mail addresses, home directory names",
    "id": "device ids, user ids, UUIDs, ULIDs",
    "redacted": "any other string in ha-json mode, sized hint [[redacted:N]]",
}
_KINDS = "|".join(sorted(REDACTIONS))
MARKER_RE = re.compile(r"\[\[(?:%s)(?::\d+)?\]\]" % _KINDS)
MARKER_FULL = re.compile(MARKER_RE.pattern + r"\Z")

MODES = ("ha-json", "serial", "text")

# ---------------------------------------------------------------- vocabularies

HA_DOMAINS = frozenset("""
alarm_control_panel assist_satellite automation binary_sensor button calendar camera
climate conversation counter cover date datetime device_tracker event fan group
humidifier input_boolean input_button input_datetime input_number input_select input_text
lawn_mower light lock media_player notify number person remote scene schedule script select
sensor siren stt sun switch text time timer todo tts update vacuum valve wake_word
water_heater weather zone
""".split())
# In prose and logs these collide with ordinary code (time.sleep, text.splitlines).
_TEXT_AMBIGUOUS = frozenset("""
button counter date datetime event group notify number remote schedule select text time update
""".split())
TEXT_DOMAINS = HA_DOMAINS - _TEXT_AMBIGUOUS
# Object ids that are really file extensions or ordinary method names.
_NOT_AN_ENTITY = frozenset("""
c h cc cpp hpp py pyc md json jsonl ndjson yaml yml txt sh log toml cfg csv bin js ts html
css lock lua svg png jpg elf map
acquire release start stop sleep monotonic press open close read write run wait join split
""".split())

SERVICE_VERBS = frozenset("""
turn_on turn_off toggle reload press set_value select_option open_cover close_cover
stop_cover set_cover_position lock unlock trigger start cancel pause resume finish change
increase decrease set_temperature set_hvac_mode volume_set volume_up volume_down
media_play media_pause media_stop play_media announce speak process
""".split())

ENUMS = frozenset("""
run-start run-end stt-start stt-end stt-vad-start stt-vad-end intent-start intent-progress
intent-end tts-start tts-end wake_word-start wake_word-end error event result auth
auth_required auth_ok auth_invalid pong ping
action_done query_answer partial_action_done
no_intent_match no_valid_targets failed_to_handle unknown
on off unavailable
initialize notifications/initialized tools/list tools/call ping
object string array boolean number integer null
2.0 stt intent tts wake_word
""".split())

_KEEP_LOWER = re.compile(r"^[a-z0-9][a-z0-9_\-/.:]{0,63}$")
_KEEP_LANG = re.compile(r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8}){0,2}$")
_KEEP_MIME = re.compile(r"^[a-z]+/[a-z0-9.+-]+$")
_TOOL_NAME = re.compile(r"^(?:Hass[A-Z][A-Za-z]{2,40}|GetLiveContext|GetDateTime|todo_[a-z_]{2,40})$")
_ISO_TS = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?$")

# The shape-redacted GetLiveContext answer (plan 03-01, D-16). The text of that tool is one
# multi-line string, so default-deny would reduce it to a length. It is kept only when every
# line is one of: empty, the fixed header, `key: value` / `- key: value` with a value that is a
# numbered placeholder (`Name N`, `Area N`), `[[value]]`, or (keys domain and state only) one
# lower-case word; or a bare list item or line that is a placeholder. A real name, alias, area
# or attribute value cannot take any of these forms. Optionally wrapped in the JSON object
# Home Assistant puts around it ({"success": bool, "result": "<lines>"}).
LIVE_CONTEXT_HEADER = "Live Context: An overview of the areas and the devices in this smart home:"
_LC_NAME_KEYS = frozenset(("names", "name", "aliases"))
_LC_AREA_KEYS = frozenset(("areas", "area", "floor"))
_LC_ENUM_KEYS = frozenset(("domain", "state"))
_LC_ENTRY_KEYS = _LC_NAME_KEYS | _LC_AREA_KEYS | _LC_ENUM_KEYS | {"attributes"}
_LC_KEYLINE = re.compile(r"( {0,24})(- )?([a-z_]{1,40}):(?: (.*))?")
_LC_BARE = re.compile(r"( {0,24})(?:- )?(?:\[\[value\]\]|(?:Name|Area) \d{1,4})")
_LC_ENUM_VALUE = re.compile(r"'?[a-z_]{1,24}'?")


def live_context_shape_ok(text):
    """True when `text` is a shape-redacted GetLiveContext answer (see above)."""
    if type(text) is not str or len(text) > 65536:
        return False
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            return False
        # Home Assistant 2026.x sends {"result": "<text>"} with no "success" key (live probe
        # 03-01); "success" stays accepted when present, but only as a bool.
        if (type(obj) is not dict or set(obj) - {"success", "result"}
                or ("success" in obj and type(obj["success"]) is not bool)
                or type(obj.get("result")) is not str):
            return False
        text = obj["result"]
    attr_col = None
    for line in text.split("\n"):
        if line == "" or line == LIVE_CONTEXT_HEADER or _LC_BARE.fullmatch(line):
            continue
        m = _LC_KEYLINE.fullmatch(line)
        if not m:
            return False
        col = len(m.group(1)) + (2 if m.group(2) else 0)
        key, value = m.group(3), m.group(4)
        if attr_col is not None and col > attr_col:
            if value not in (None, "", "[[value]]"):
                return False
            continue
        attr_col = None
        if key not in _LC_ENTRY_KEYS:
            return False
        if key == "attributes":
            if value not in (None, ""):
                return False
            attr_col = col
        elif value in (None, ""):
            continue
        elif re.fullmatch(r"\[\[value\]\]", value):
            continue
        elif key in _LC_NAME_KEYS and re.fullmatch(r"Name \d{1,4}", value):
            continue
        elif key in _LC_AREA_KEYS and re.fullmatch(r"Area \d{1,4}", value):
            continue
        elif key in _LC_ENUM_KEYS and _LC_ENUM_VALUE.fullmatch(value):
            continue
        else:
            return False
    return True


class _LiveContextShape:
    """KEEP_KEYS entry: matches only a shape-redacted GetLiveContext answer."""

    @staticmethod
    def match(value):
        return live_context_shape_ok(value)


# key (lower case) -> shape its string value must have to survive
KEEP_KEYS = {
    "text": _LiveContextShape(),
    "type": _KEEP_LOWER,
    "event": _KEEP_LOWER,
    "event_type": _KEEP_LOWER,
    "response_type": _KEEP_LOWER,
    "code": _KEEP_LOWER,
    "stage": _KEEP_LOWER,
    "start_stage": _KEEP_LOWER,
    "end_stage": _KEEP_LOWER,
    "method": _KEEP_LOWER,
    "jsonrpc": _KEEP_LOWER,
    "protocolversion": _KEEP_LOWER,
    "format": _KEEP_LOWER,
    "status": _KEEP_LOWER,
    "kind": _KEEP_LOWER,
    "language": _KEEP_LANG,
    "mime_type": _KEEP_MIME,
}

TOKEN_KEYS = frozenset("""
token access_token refresh_token id_token auth_token bearer_token authorization password
passwd pwd passphrase psk secret client_secret api_key apikey long_lived_access_token llat
pre_shared_key wifi_password
""".split())
SSID_KEYS = frozenset(["ssid", "wifi_ssid", "sta_ssid", "ap_ssid"])
PERSON_KEYS = frozenset("""
user username user_name person owner display_name author first_name last_name email
created_by
""".split())
ENTITY_KEYS = frozenset("""
entity_id entity_ids entity friendly_name device device_name area floor room zone target
""".split())
ENGINE_KEYS = frozenset("""
engine engine_id stt_engine tts_engine wake_word_engine conversation_engine agent_id
""".split())

PUBLIC_HOST_SUFFIXES = (
    "github.com", "githubusercontent.com", "github.io", "gitlab.com", "espressif.com",
    "esp-claw.com", "mosaico.ai", "home-assistant.io", "python.org", "pypi.org",
    "pythonhosted.org", "npmjs.com", "npmjs.org", "docker.com", "docker.io", "readthedocs.io",
    "w3.org", "ietf.org", "gnu.org", "mozilla.org", "wikipedia.org", "cloudflare.com",
    "anthropic.com", "example.com", "example.org", "example.net", "forgedinfeatherstechnology.com",
)

_PLACEHOLDER = re.compile(
    r"""^(?:
        |<[^>]*>|\$\{?\w*\}?|%[sd]|\.{2,}|…|\*+|x{3,}|X{3,}|-+|REDACTED|redacted
        |none|null|nil|unset|empty|n/a|true|false|changeme
        |\[\[[^\]]*\]\]
    )$""", re.X)


def _placeholder(value):
    return bool(_PLACEHOLDER.match(value.strip().strip("\"'").strip()))


# ----------------------------------------------------------------- raw numbers

class RawNumber:
    """A JSON number that remembers its source text, so timings stay byte-equal."""
    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text

    def __repr__(self):
        return "RawNumber(%r)" % self.text


def load_json_text(text):
    return json.loads(text, parse_int=RawNumber, parse_float=RawNumber)


def dumps(value, indent=None, _level=0):
    """JSON text with RawNumber written back verbatim."""
    if isinstance(value, RawNumber):
        return value.text
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        items = [dumps(v, indent, _level + 1) for v in value]
        if indent is None:
            return "[" + ", ".join(items) + "]"
        pad = " " * (indent * (_level + 1))
        end = " " * (indent * _level)
        return "[\n" + ",\n".join(pad + i for i in items) + "\n" + end + "]"
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = [json.dumps(k, ensure_ascii=False) + ": " + dumps(v, indent, _level + 1)
                 for k, v in value.items()]
        if indent is None:
            return "{" + ", ".join(items) + "}"
        pad = " " * (indent * (_level + 1))
        end = " " * (indent * _level)
        return "{\n" + ",\n".join(pad + i for i in items) + "\n" + end + "}"
    raise TypeError("cannot serialise %r" % type(value))


# -------------------------------------------------------------------- mapping

class _Mapper:
    """Per-run marker numbering. Never persisted."""

    def __init__(self):
        self._seen = {}
        self._count = {}

    def marker(self, kind, value):
        if kind == "token":
            return "[[token]]"
        if kind == "redacted":
            return "[[redacted:%d]]" % len(value)
        norm = value.lower() if kind in ("ip", "mac", "host", "entity") else value
        key = (kind, norm)
        if key not in self._seen:
            self._count[kind] = self._count.get(kind, 0) + 1
            self._seen[key] = "[[%s:%d]]" % (kind, self._count[kind])
        return self._seen[key]


# ---------------------------------------------------------------- the scrubber

_HEX = re.compile(r"^[0-9a-fA-F]+$")
_HASH_LENGTHS = (32, 40, 64, 96, 128)
_HASH_CONTEXT = re.compile(
    r"(?:sha-?\d*|md5|hash|digest|checksum|commit|rev|pin|sum|base|ref|tree|blob|archive|"
    r"release|tag|@)\W{0,6}$", re.I)
_SERIAL_CONTEXT = re.compile(r"(?:serial|mac|usb|address|addr|uid|eui|sn|bssid|chip|device)\W{0,6}$", re.I)

_IP_EXEMPT_NAMES = {"0.0.0.0", "255.255.255.255"}


def _is_netmask(addr):
    try:
        value = int(ipaddress.IPv4Address(addr))
    except ValueError:
        return False
    inverted = (~value) & 0xFFFFFFFF
    return (inverted + 1) & inverted == 0


def _entity_regex(domains):
    pattern = r"(?<![\w.\-/\[:])\b(?:%s)\.([a-z_][a-z0-9_]+)\b(?!\.[A-Za-z0-9])" % "|".join(
        sorted(domains))
    return re.compile(pattern)


_ENTITY_TEXT = _entity_regex(TEXT_DOMAINS)
_ENTITY_JSON_FULL = re.compile(r"^(?:%s)\.[a-z0-9_]+$" % "|".join(sorted(HA_DOMAINS)))
_SERVICE_NAME = re.compile(r"^(?:%s)\.(?:%s)$" % ("|".join(sorted(HA_DOMAINS)), "|".join(sorted(SERVICE_VERBS))))

_ULID_BODY = r"[0-7][0-9A-HJKMNP-TV-Z]{25}"
_UUID_BODY = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_HEX32_BODY = r"[0-9a-fA-F]{32}"
_EDGE = (r"(?<![0-9A-Za-z])", r"(?![0-9A-Za-z])")
_ULID = _EDGE[0] + _ULID_BODY + _EDGE[1]
_UUID = _EDGE[0] + _UUID_BODY + _EDGE[1]
_HEX32 = _EDGE[0] + _HEX32_BODY + _EDGE[1]
# The two structural keys of a subscribe_entities change; no other punctuation key survives.
_DIFF_KEYS = frozenset(("+", "-"))
_ID_SHAPES = re.compile("^(?:%s|%s|%s)$" % (_ULID_BODY, _UUID_BODY, _HEX32_BODY))

_SECRET_SUFFIX = (r"(?:token|secret|password|passwd|pwd|passphrase|psk|apikey|api[_-]?key|llat|"
                  r"secret[_-]?key|access[_-]?key|private[_-]?key)")
_MARK = r"\[\[(?:%s)(?::\d+)?\]\]" % _KINDS
_VAL = (r"""(?P<v>""" + _MARK + r"""|"[^"\n]*"|'[^'\n]*'|(?![{\[])[^\s,;&}\])"']+)""")
_VAL_LAZY = (r"""(?P<v>""" + _MARK + r"""|"[^"\n]*"|'[^'\n]*'|(?![{\[])[^\n]+?(?=\s+(?:psk|pass\w*|pwd|key|bssid|"""
             r"""channel|rssi|auth\w*|aid|mac|ip)\s*[:=]|[,;&}\]]|\s*$))""")


_ID_KEYS = (r"(?:device_id|user_id|config_entry_id|area_id|unique_id|context_id|satellite_id|"
            r"conversation_id|entry_id|uuid)")


class Scrubber:
    """One scrub run. Equal inputs get equal markers for the life of the object."""

    def __init__(self, helper=DEFAULT_HELPER, deny=(), keep_keys=None, extra_keep_keys=()):
        self.helper = helper
        self.deny = [d for d in deny if d]
        self.mapper = _Mapper()
        self.findings = []
        self.keep_keys = dict(KEEP_KEYS)
        for key in extra_keep_keys:
            self.keep_keys[key.lower()] = _KEEP_LOWER
        if keep_keys:
            self.keep_keys.update({k.lower(): v for k, v in keep_keys.items()})
        object_id = helper.split(".", 1)[1] if "." in helper else helper
        self._helper_friendly = object_id.replace("_", " ").lower()
        self._rules_cache = {}
        self._probe = None

    # ------------------------------------------------------------ text rules

    def mark(self, kind, value):
        return self.mapper.marker(kind, value)

    def _record(self, name, string, pos):
        self.findings.append((string.count("\n", 0, pos) + 1, name))

    def _rules(self, mode):
        if mode in self._rules_cache:
            return self._rules_cache[mode]
        flags = re.M
        R = lambda p, f=0: re.compile(p, flags | f)  # noqa: E731
        secret_kv = R(r"(?P<k>(?<![\w])(?P<q>[\"']?)[\w.-]*?%s(?P=q)\s*[:=]\s*)%s" % (_SECRET_SUFFIX, _VAL), re.I)
        ssid_kv = R(r"(?P<k>(?<![\w\[])(?P<q>[\"']?)(?:[\w]+_)?ssid(?P=q)\s*[:=]\s*)%s" % _VAL_LAZY, re.I)
        quoted_or_eq = r"(?P<k>(?:(?P<q>[\"'])%s(?P=q)\s*:|(?<![\w\"'])%s\s*=)\s*)"
        domains = _ENTITY_TEXT
        rules = [
            ("pem", R(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
             lambda m: "[[token]]" + "\n" * m.group(0).count("\n")),
            ("url-credentials",
             R(r"(?P<scheme>\b[A-Za-z][A-Za-z0-9+.\-]*://)[^/@\s:]+:[^/@\s]+@"),
             lambda m: m.group("scheme") + "[[token]]@"),
            ("jwt", R(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),
             lambda m: "[[token]]"),
            ("bearer", R(r"\b(?P<w>bearer)\s+(?P<v>[^\s\"',;]+)", re.I), self._bearer),
            ("authorization",
             R(r"(?P<k>\bauthorization[\"']?\s*[:=]\s*[\"']?)(?:basic|digest|token|apikey)\s+(?P<v>[^\s\"',;]+)", re.I),
             lambda m: m.group("k") + "[[token]]"),
            ("mac", R(r"(?<![0-9A-Fa-f:\-])[0-9A-Fa-f]{2}(?P<sep>[:-])(?:[0-9A-Fa-f]{2}(?P=sep)){4}"
                      r"[0-9A-Fa-f]{2}(?![0-9A-Fa-f])(?!(?P=sep)[0-9A-Fa-f]{2})"),
             lambda m: self.mark("mac", m.group(0))),
            ("mac", R(r"(?<![0-9A-Fa-f.])[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}(?![0-9A-Fa-f.])"),
             lambda m: self.mark("mac", m.group(0))),
            ("ipv4", R(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)"), self._ipv4),
            ("ipv6", R(r"(?<![\w:.])[0-9A-Fa-f:]{2,45}(?:%\w+)?(?![\w:])"), self._ipv6),
            ("url-host",
             R(r"(?P<scheme>\b[A-Za-z][A-Za-z0-9+.\-]*://)(?P<auth>[^/\s@]*@)?"
               r"(?P<host>\[[0-9A-Fa-f:.%]+\]|[^/\s:?#@\[\]\"'<>)]+)"), self._url_host),
            ("secret", secret_kv, self._kv("token")),
            ("ssid", ssid_kv, self._kv("ssid")),
            ("wifi-connected", R(r"(?P<k>wifi:connected with )(?P<v>[^,\n]+)(?=,)"), self._kv("ssid")),
            ("hostname",
             R(r"(?P<k>(?<![\w])(?:[\w]+[_.-])?hostname(?:[\"']?)\s*[:=]\s*)%s" % _VAL, re.I),
             self._kv("host")),
            ("hostname",
             R(quoted_or_eq % (r"(?:host|server|ha_host|ha_url|base_url)", r"(?:host|server|ha_host|ha_url|base_url)")
               + _VAL, re.I), self._kv("host")),
            ("person",
             R(quoted_or_eq % (r"(?:user|username|user_name|display_name|owner|person|author|first_name|last_name)",
                               r"(?:user|username|user_name|display_name|owner|person|author|first_name|last_name)")
               + _VAL, re.I), self._kv("person")),
            ("friendly-name",
             R(quoted_or_eq % (r"friendly_name", r"friendly_name") + _VAL, re.I), self._friendly),
            ("id-field",
             R(r"(?P<k>(?<![\w])(?P<q>[\"']?)%s(?P=q)\s*[:=]\s*)" % _ID_KEYS + _VAL, re.I),
             self._kv("id")),
            ("speech",
             R(quoted_or_eq % (r"(?:transcript|utterance|stt_text|stt_output|query)",
                               r"(?:transcript|utterance|stt_text|stt_output|query)") + _VAL, re.I),
             self._kv("redacted")),
            ("home-path",
             R(r"(?P<p>/home/|/Users/|[A-Za-z]:\\Users\\)(?P<n>[^/\\\s:\"']+)"), self._home),
            ("email", R(r"(?<![\w.+-])(?P<local>[\w.+-]+)@(?P<domain>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"),
             self._email),
            ("hostname",
             R(r"(?<![\w.\-/$])[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)*\."
               r"(?:local|lan|home\.arpa|internal|localdomain|intranet|corp|duckdns\.org|nabu\.casa|ts\.net)"
               r"(?![\w-])", re.I),
             lambda m: self.mark("host", m.group(0))),
            ("uuid", R(_UUID), lambda m: self.mark("id", m.group(0))),
            ("device-id", R(_HEX32), lambda m: None if self._is_hash(m, mode)
             else self.mark("id", m.group(0))),
            ("hex-secret", R(r"(?<![0-9A-Za-z])[0-9a-fA-F]{33,}(?![0-9A-Za-z])"),
             lambda m: None if self._is_hash(m, mode) else "[[token]]"),
            ("serial", R(r"(?<![0-9A-Za-z])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{12}(?![0-9A-Za-z])"),
             lambda m: self._serial(m, mode)),
            ("ulid", R(_ULID), lambda m: self.mark("id", m.group(0))),
            ("long-secret", R(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_-]{32,}={0,2}"), self._long),
            ("entity", domains, self._entity),
        ]
        if self.deny:
            alternation = "|".join(re.escape(d) for d in sorted(self.deny, key=len, reverse=True))
            rules.insert(0, ("deny-list", re.compile(alternation, re.I),
                             lambda m: self.mark("redacted", m.group(0))))
        self._rules_cache[mode] = rules
        return rules

    def text(self, s, mode="text", record=True):
        """Scrub free text. In check use, findings (line, rule) collect on self."""
        if mode not in ("text", "serial"):
            raise ValueError("text() takes mode text or serial, not %r" % mode)
        for name, rx, fn in self._rules(mode):
            def sub(m, name=name, fn=fn):
                new = fn(m)
                if new is None or new == m.group(0):
                    return m.group(0)
                if record:
                    self._record(name, m.string, m.start())
                return new
            s = rx.sub(sub, s)
        return s

    # rule callbacks ----------------------------------------------------------

    def _bearer(self, m):
        value = m.group("v")
        if value.startswith("[[") or value.startswith("<") or _placeholder(value):
            return None
        plain_word = re.fullmatch(r"[a-z]+", value) and value in (
            "token", "tokens", "auth", "authentication", "authorization", "header", "scheme",
            "credentials", "value", "string", "access", "and", "or", "the", "is", "in", "to")
        if plain_word:
            return None
        return m.group("w") + " [[token]]"

    def _ipv4(self, m):
        text = m.group(0)
        octets = text.split(".")
        if any(not 0 <= int(o) <= 255 or (len(o) > 1 and o.startswith("0") and len(o) > 3) for o in octets):
            return None
        if text in _IP_EXEMPT_NAMES or text.startswith("127.") or _is_netmask(text):
            return None
        return self.mark("ip", text)

    def _ipv6(self, m):
        text = m.group(0)
        core = text.split("%", 1)[0]
        if core.count(":") < 2:
            return None
        try:
            addr = ipaddress.IPv6Address(core)
        except ValueError:
            return None
        if addr.is_unspecified or addr.is_loopback:
            return None
        if not any(len(g) >= 3 for g in core.split(":")) and core.count(":") < 7:
            return None  # a::b style scope or namespace, not an address
        return self.mark("ip", core)

    @staticmethod
    def _public(host):
        host = host.lower()
        return any(host == s or host.endswith("." + s) for s in PUBLIC_HOST_SUFFIXES)

    def _url_host(self, m):
        host = m.group("host")
        if "[[" in host or not re.fullmatch(r"[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.%]+\]", host):
            return None
        bare = host.strip("[]").lower()
        if bare == "localhost" or self._public(bare):
            return None
        try:
            ipaddress.ip_address(bare.split("%", 1)[0])
            kind = "ip"
        except ValueError:
            kind = "host"
        return m.group("scheme") + (m.group("auth") or "") + self.mark(kind, bare)

    def _kv(self, kind):
        def fn(m):
            value = m.group("v")
            inner = value.strip("\"'")
            if _placeholder(value) or MARKER_RE.search(inner):
                return None
            quote = value[0] if value and value[0] in "\"'" else ""
            return m.group("k") + quote + self.mark(kind, inner) + quote
        return fn

    def _friendly(self, m):
        value = m.group("v")
        inner = value.strip("\"'")
        if _placeholder(value) or MARKER_RE.search(inner) or inner.lower() == self._helper_friendly:
            return None
        quote = value[0] if value and value[0] in "\"'" else ""
        return m.group("k") + quote + self.mark("entity", inner) + quote

    def _home(self, m):
        name = m.group("n")
        if name.startswith("[[") or MARKER_RE.search(name) or name in ("user", "runner", "root", "ubuntu", "vscode", "node") \
                or name.startswith(("<", "$", "~", "{")) or name.upper() in ("USER", "USERNAME", "NAME"):
            return None
        return m.group("p") + self.mark("person", name)

    def _email(self, m):
        local, domain = m.group("local"), m.group("domain").lower()
        if local == "git" or local.startswith("noreply") or domain.endswith("noreply.github.com") \
                or domain in ("example.com", "example.org", "example.net", "example.invalid") \
                or domain.endswith(".invalid") or domain == "anthropic.com":
            return None
        return self.mark("person", m.group(0))

    def _is_hash(self, m, mode):
        if mode != "text":
            return False
        run = m.group(0)
        if len(run) not in _HASH_LENGTHS or not _HEX.match(run):
            return False
        return bool(_HASH_CONTEXT.search(m.string[max(0, m.start() - 30):m.start()]))

    def _serial(self, m, mode):
        before = m.string[max(0, m.start() - 30):m.start()]
        if _HASH_CONTEXT.search(before):
            return None
        if mode == "serial" or _SERIAL_CONTEXT.search(before):
            return self.mark("mac", m.group(0))
        return None

    def _long(self, m):
        def mode_is_text_hash(run, match):
            return bool(_HEX.match(run) and len(run) in _HASH_LENGTHS and _HASH_CONTEXT.search(
                match.string[max(0, match.start() - 30):match.start()]))

        run = m.group(0).rstrip("=")
        if len(run) < 32:
            return None
        if re.match(r"sha(?:256|384|512)-", run):
            return None  # npm / SRI integrity string
        if mode_is_text_hash(run, m):
            return None
        has_digit = any(c.isdigit() for c in run)
        has_upper = any(c.isupper() for c in run)
        has_lower = any(c.islower() for c in run)
        has_sep = any(c in "_-/" for c in run)
        if not has_sep:
            secret = (has_digit and (has_upper or has_lower)) or (has_upper and has_lower and len(run) >= 40)
        else:
            secret = has_digit and has_upper and has_lower
        return "[[token]]" if secret else None

    def _entity(self, m):
        text = m.group(0)
        if text == self.helper or text in PROJECT_PUBLIC_IDS or m.group(1) in _NOT_AN_ENTITY:
            return None
        return self.mark("entity", text)

    # ------------------------------------------------------------ json rules

    def _probe_clean(self, value):
        """True when the text rules leave `value` alone (no side effects on this run)."""
        if self._probe is None:
            self._probe = Scrubber(self.helper, self.deny)
        return self._probe.text(value, "text", record=False) == value

    def key(self, key):
        if MARKER_FULL.match(key):
            return key
        if key in _DIFF_KEYS:
            return key  # subscribe_entities change: the "+" added and "-" removed members (04-01)
        if _ID_SHAPES.match(key):
            return self.mark("id", key)
        if _ENTITY_JSON_FULL.match(key):
            return key if key == self.helper else self.mark("entity", key)
        if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_\-:/.@]{0,80}", key) and self._probe_clean(key):
            return key
        return self.mark("id", key)

    def string(self, s, key):
        k = (key or "").lower()
        if s == "" or MARKER_FULL.match(s):
            return s  # an empty string holds nothing (an empty input_text state, 04-01)
        if _ID_SHAPES.match(s):
            return self.mark("id", s)
        if k in TOKEN_KEYS or k.endswith(("_token", "_secret", "_password", "_psk")):
            return "[[token]]"
        if k in SSID_KEYS:
            return self.mark("ssid", s)
        if k in PERSON_KEYS:
            return self.mark("person", s)
        if k in ENTITY_KEYS or k.endswith("friendly_name"):
            if s == self.helper or s.lower() == self._helper_friendly:
                return s
            return self.mark("entity", s)
        if k == "name":
            if _TOOL_NAME.match(s) or s == self.helper or s.lower() == self._helper_friendly:
                return s
            return self.mark("redacted", s)
        if k in ENGINE_KEYS:
            domain = s.split(".", 1)[0]
            if "." in s and re.fullmatch(r"[a-z_]{2,32}", domain):
                return domain
            if s in ("homeassistant", "none") or s in HA_DOMAINS:
                return s
            return self.mark("id", s)
        if k.endswith("_id") or k == "id":
            return self.mark("id", s)
        if _ENTITY_JSON_FULL.match(s) and not _SERVICE_NAME.match(s):
            return s if s == self.helper else self.mark("entity", s)
        if s == self.helper:
            return s
        if k == "domain" and s in HA_DOMAINS:
            return s
        if k == "service" and s in SERVICE_VERBS:
            return s
        if _SERVICE_NAME.match(s) or s in ENUMS or _ISO_TS.match(s):
            return s
        shape = self.keep_keys.get(k)
        if shape is not None and shape.match(s) and self._probe_clean(s):
            return s
        self._probe_clean(s)  # makes sure the probe exists
        cleaned = self._probe.text(s, "text", record=False)
        if MARKER_FULL.match(cleaned) and cleaned != s:
            return self.mark(re.match(r"\[\[(\w+)", cleaned).group(1), s)
        return self.mark("redacted", s)

    def json(self, value, key=None):
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                new_key = self.key(k)
                while new_key in out:
                    new_key = self.mark("id", new_key + "#")
                out[new_key] = self.json(v, k)
            return out
        if isinstance(value, list):
            return [self.json(v, key) for v in value]
        if isinstance(value, str):
            return self.string(value, key)
        return value  # numbers, booleans, null survive


# ------------------------------------------------------------------ public api

def scrub_json(obj, helper=DEFAULT_HELPER, deny=(), keep_keys=None):
    """Default-deny scrub of a parsed JSON value. New value; the input is untouched."""
    return Scrubber(helper, deny, keep_keys).json(obj)


def scrub_text(text, mode="text", helper=DEFAULT_HELPER, deny=()):
    """Regex scrub of free text (mode text or serial)."""
    return Scrubber(helper, deny).text(text, mode)


def scrub(data, mode, helper=DEFAULT_HELPER, deny=()):
    """Dispatch: ha-json takes a parsed value, text and serial take a string."""
    if mode == "ha-json":
        return scrub_json(data, helper, deny)
    return scrub_text(data, mode, helper, deny)


# ----------------------------------------------------------------------- check

HA_ENVELOPE_KEYS = frozenset("""
jsonrpc start_stage end_stage response_type intent_output tts_output runner_data stt_output
processed_locally
""".split())
HA_WS_TYPES = frozenset("result event auth auth_required auth_ok auth_invalid pong ping".split())
HA_WS_PREFIXES = ("assist_pipeline/", "conversation/", "subscribe_", "call_service", "get_states",
                  "config/", "mcp")
JSON_SUFFIXES = (".json", ".jsonl", ".ndjson")


def looks_like_ha(value):
    if isinstance(value, dict):
        if HA_ENVELOPE_KEYS & {k for k in value}:
            return True
        t = value.get("type")
        if isinstance(t, str) and (t in HA_WS_TYPES or t.startswith(HA_WS_PREFIXES)):
            return True
        return any(looks_like_ha(v) for v in value.values())
    if isinstance(value, list):
        return any(looks_like_ha(v) for v in value)
    return False


def parse_json_docs(text, strict):
    """List of (line, value). strict: any non-JSON line raises ValueError."""
    stripped = text.strip()
    if not stripped:
        return []
    try:
        return [(1, load_json_text(stripped))]
    except ValueError:
        pass
    docs = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            docs.append((number, load_json_text(line)))
        except ValueError:
            if strict:
                raise ValueError("line %d is not JSON" % number)
    return docs


def _diff(a, b, path, line, out):
    if isinstance(a, dict) and isinstance(b, dict):
        for (ka, va), (kb, vb) in zip(a.items(), b.items()):
            shown = ka if ka == kb else "<key>"
            if ka != kb:
                out.append((line, "ha-json", "%s.%s key would be redacted" % (path, shown)))
                continue
            _diff(va, vb, "%s.%s" % (path, shown), line, out)
    elif isinstance(a, list) and isinstance(b, list):
        for i, (va, vb) in enumerate(zip(a, b)):
            _diff(va, vb, "%s[%d]" % (path, i), line, out)
    elif isinstance(a, str):
        if a != b:
            out.append((line, "ha-json", "%s string would be redacted" % path))


def check_text(text, mode="text", helper=DEFAULT_HELPER, deny=()):
    """Findings (line, rule, detail) of the text rules over `text`."""
    s = Scrubber(helper, deny)
    s.text(text, mode)
    return [(line, rule, "matches the %s rule" % rule) for line, rule in s.findings]


def check_json_docs(docs, helper=DEFAULT_HELPER, deny=()):
    out = []
    for line, doc in docs:
        scrubbed = Scrubber(helper, deny).json(doc)
        _diff(doc, scrubbed, "$", line, out)
    return out


def check_file(path, mode=None, helper=DEFAULT_HELPER, deny=()):
    """Findings for one file. Raises OSError when it cannot be read."""
    data = Path(path).read_bytes()
    if b"\0" in data:
        return [(1, "binary", "binary file cannot be checked; keep it out of tracked evidence")]
    text = data.decode("utf-8", errors="replace")
    suffix = Path(path).suffix.lower()
    text_mode = "serial" if (mode == "serial" or (mode is None and suffix == ".log")) else "text"
    findings = check_text(text, text_mode, helper, deny)
    if mode == "ha-json" or (mode is None and suffix in JSON_SUFFIXES):
        try:
            docs = parse_json_docs(text, strict=(mode == "ha-json"))
        except ValueError as err:
            findings.append((1, "ha-json", str(err)))
            docs = []
        if mode == "ha-json" or looks_like_ha([d for _, d in docs]):
            findings += check_json_docs(docs, helper, deny)
    return sorted(set(findings))


# ----------------------------------------------------------------- atomic write

def write_atomic(path, chunks):
    """Write an iterable of strings to `path` through a temporary file in the same
    directory. The target appears only if every chunk was written and synced; on any
    failure the temporary file is removed and an existing target is left untouched."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=".%s." % path.name, suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            for chunk in chunks:
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def scrub_to_text(raw, mode, helper=DEFAULT_HELPER, deny=()):
    """Scrub decoded input and return the output text. Raises ValueError when the
    input cannot be scrubbed in this mode (ha-json needs JSON)."""
    if mode != "ha-json":
        return Scrubber(helper, deny).text(raw, mode)
    docs = parse_json_docs(raw, strict=True)
    if not docs:
        raise ValueError("no JSON found in the input")
    scrubber = Scrubber(helper, deny)
    single = len(docs) == 1 and docs[0][0] == 1 and "\n" in raw.strip()
    lines = [dumps(scrubber.json(doc), indent=2 if single else None) for _, doc in docs]
    return "\n".join(lines) + "\n"


def verify_output(text, mode, helper=DEFAULT_HELPER, deny=()):
    """The scrubbed result must itself pass the check, or it is not written."""
    if mode == "ha-json":
        findings = check_json_docs(parse_json_docs(text, strict=True), helper, deny)
        findings += check_text(text, "text", helper, deny)
        return findings
    return check_text(text, mode, helper, deny)


# ------------------------------------------------------------------------ main

def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="scrub.py", description="Default-deny scrubber for HA payloads and serial logs.")
    parser.add_argument("files", nargs="*", metavar="IN OUT", help="input and output path")
    parser.add_argument("--mode", choices=MODES, help="scrub mode (default ha-json; --check detects)")
    parser.add_argument("--check", action="append", metavar="FILE", default=[],
                        help="exit 1 if any rule would still match FILE (repeatable)")
    parser.add_argument("--helper", default=DEFAULT_HELPER,
                        help="the one entity that may keep its id (default %(default)s)")
    parser.add_argument("--deny", action="append", default=[], metavar="VALUE",
                        help="extra literal to redact, e.g. the household SSID (repeatable)")
    args = parser.parse_args(argv)

    if args.check:
        if args.files:
            parser.error("--check takes no IN OUT")
        failed = False
        for name in args.check:
            try:
                findings = check_file(name, args.mode, args.helper, args.deny)
            except OSError as err:
                print("scrub: cannot read %s: %s" % (name, err), file=sys.stderr)
                return 2
            for line, rule, detail in findings:
                failed = True
                print("%s:%d: [%s] %s" % (name, line, rule, detail))
        if not failed:
            print("scrub: OK (%d file%s clean)" % (len(args.check), "" if len(args.check) == 1 else "s"))
        return 1 if failed else 0

    if len(args.files) != 2:
        parser.error("need IN and OUT (or --check FILE)")
    src, dst = Path(args.files[0]), Path(args.files[1])
    mode = args.mode or "ha-json"
    try:
        same = src.resolve() == dst.resolve()
    except OSError:
        same = False
    if same:
        print("scrub: refusing to overwrite the input %s; write to a different path" % src, file=sys.stderr)
        return 2
    try:
        data = src.read_bytes()
    except OSError as err:
        print("scrub: cannot read %s: %s" % (src, err), file=sys.stderr)
        return 2
    if b"\0" in data:
        print("scrub: %s is binary; nothing was written" % src, file=sys.stderr)
        return 2
    raw = data.decode("utf-8", errors="replace")
    try:
        out = scrub_to_text(raw, mode, args.helper, args.deny)
    except ValueError as err:
        print("scrub: %s: %s; nothing was written" % (src, err), file=sys.stderr)
        return 2
    leftovers = verify_output(out, mode, args.helper, args.deny)
    if leftovers:
        for line, rule, detail in leftovers:
            print("scrub: output line %d still fails the check: [%s] %s" % (line, rule, detail), file=sys.stderr)
        print("scrub: nothing was written to %s" % dst, file=sys.stderr)
        return 1
    try:
        write_atomic(dst, [out])
    except OSError as err:
        print("scrub: cannot write %s: %s" % (dst, err), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
