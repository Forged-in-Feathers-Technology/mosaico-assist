#!/usr/bin/env python3
"""Loader for the Home Assistant settings file `.local/ha.env` (D-08, T-01-63).

The user writes the token into that file with an editor; this module reads it and nothing
else does. Standard library only.

  env = ha_env.load()            # default path: <local dir>/ha.env
  env.bearer()                   # the only way to reach the token
  env.redact(text)               # text with every occurrence of the token replaced

What the loader enforces
  * the file is a regular file (a symlink is refused), owned by the current user, mode exactly
    0600, in a directory that group and others cannot write to; it is opened once and every
    check is made on that open file;
  * the token comes from the file only, never from the process environment;
  * keys are the fixed set below; duplicates, unknown keys and malformed lines are refused;
  * nothing printed or raised ever contains a value: errors name a line number or a key
    from the fixed set, never the text of a line (a mistyped line may be the token itself);
  * HaEnv hides the token and the hosts in repr, str, format, pickle and copy.

Environment file keys
  HA_URL_HTTP        scheme, host and port of the plain LAN endpoint (http)
  HA_URL_HTTPS       scheme, host and port of the TLS endpoint (https)
  HA_TOKEN           long-lived access token of the dedicated non-admin user
  HA_CA_PEM          path of a CA file for a private CA or a self-signed certificate (optional)
  HA_HELPER_ENTITY   entity id of the test helper, domain input_boolean
  HA_HELPER_NAME     its unique Assist name, exactly as exposed
  HA_PIPELINE_ID     pipeline id to use (optional)
At least one of the two URLs is required.
"""
import importlib.util
import os
import re
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

ENV_KEYS = ("HA_URL_HTTP", "HA_URL_HTTPS", "HA_TOKEN", "HA_CA_PEM", "HA_HELPER_ENTITY",
            "HA_HELPER_NAME", "HA_PIPELINE_ID")
REQUIRED_KEYS = ("HA_TOKEN", "HA_HELPER_ENTITY", "HA_HELPER_NAME")
FILE_MODE = 0o600
HELPER_DOMAIN = "input_boolean"

_TOKEN_SHAPE = re.compile(r"^[\x21-\x7e]{8,4096}$")  # printable ASCII, no space, no control
_ENTITY_SHAPE = re.compile(r"^input_boolean\.[a-z0-9_]{1,80}$")
_PIPELINE_SHAPE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_NAME_SHAPE = re.compile(r"^[^\x00-\x1f\x7f]{1,100}$")
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class HaEnvError(Exception):
    """A settings problem. The message never holds a value from the file."""


def repo_file(*parts):
    """Absolute path of a file in this repository (never created)."""
    return _REPO_ROOT.joinpath(*parts)


_LOADED = {}


def load_repo_module(name, *parts):
    """Import a repository file by path (tools/ci/scrub.py, tools/common/local_paths.py)
    without touching sys.path, once per process."""
    if name in _LOADED:
        return _LOADED[name]
    path = repo_file(*parts)
    spec = importlib.util.spec_from_file_location("_ma_" + name, str(path))
    if spec is None or spec.loader is None:
        raise HaEnvError("cannot load a repository module: " + name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(spec.name, None)
        raise
    _LOADED[name] = module
    return module


def local_dir():
    """The gitignored `.local` directory (tools/common/local_paths.py)."""
    return load_repo_module("local_paths", "tools", "common", "local_paths.py").local_dir()


class HaEnv:
    """Validated settings. The token is reachable only through bearer()."""

    __slots__ = ("_token", "url_http", "url_https", "ca_pem", "helper_entity", "helper_name",
                 "pipeline_id")

    def __init__(self, token, url_http, url_https, ca_pem, helper_entity, helper_name,
                 pipeline_id):
        object.__setattr__(self, "_token", token)
        object.__setattr__(self, "url_http", url_http)
        object.__setattr__(self, "url_https", url_https)
        object.__setattr__(self, "ca_pem", ca_pem)
        object.__setattr__(self, "helper_entity", helper_entity)
        object.__setattr__(self, "helper_name", helper_name)
        object.__setattr__(self, "pipeline_id", pipeline_id)

    def __setattr__(self, name, value):
        raise AttributeError("HaEnv is read-only")

    def __delattr__(self, name):
        raise AttributeError("HaEnv is read-only")

    def bearer(self):
        """The long-lived access token. Use it for the auth message and the Authorization
        header and nowhere else; never log, print or record it."""
        return self._token

    def redact(self, text):
        """`text` with every occurrence of the token replaced by [[token]]."""
        text = str(text)
        return text.replace(self._token, "[[token]]") if self._token else text

    def __repr__(self):
        return "HaEnv(token=<hidden>, http=%s, https=%s, ca=%s, helper=<hidden>)" % (
            "set" if self.url_http else "unset", "set" if self.url_https else "unset",
            "set" if self.ca_pem else "unset")

    __str__ = __repr__

    def __format__(self, spec):
        return repr(self)

    def __reduce_ex__(self, protocol):
        raise TypeError("HaEnv cannot be pickled or copied: it holds the token")

    def __reduce__(self):
        raise TypeError("HaEnv cannot be pickled or copied: it holds the token")

    def __copy__(self):
        raise TypeError("HaEnv cannot be pickled or copied: it holds the token")

    def __deepcopy__(self, memo):
        raise TypeError("HaEnv cannot be pickled or copied: it holds the token")


def _check_file(fd, path):
    """Raise HaEnvError unless the open file is ours, mode 600 and a regular file."""
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise HaEnvError("%s is not a regular file" % path)
    if info.st_uid != os.getuid():
        raise HaEnvError("%s is not owned by the current user" % path)
    mode = stat.S_IMODE(info.st_mode)
    if mode != FILE_MODE:
        raise HaEnvError("%s has mode %03o; run: chmod 600 %s" % (path, mode, path))
    parent = os.stat(os.path.dirname(os.path.abspath(path)))
    if stat.S_IMODE(parent.st_mode) & 0o022:
        raise HaEnvError("the directory of %s is writable by group or others" % path)


def _parse(text):
    """{key: value} from the file text. Errors give a line number, never the line."""
    values = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or key not in ENV_KEYS:
            # Not "KEY=VALUE" with a known key. The line may be the token itself, so say
            # only where it is.
            raise HaEnvError("line %d is not KEY=VALUE with a known key" % number)
        if key in values:
            raise HaEnvError("line %d repeats a key" % number)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def _url(key, value, scheme):
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise HaEnvError("%s is not a valid URL" % key) from None
    has_host = bool(parts.hostname)
    if parts.scheme != scheme or not has_host:
        raise HaEnvError("%s must be a %s:// URL with a host" % (key, scheme))
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise HaEnvError("%s must not carry credentials" % key)
    if parts.query or parts.fragment or parts.path not in ("", "/"):
        raise HaEnvError("%s must hold only a scheme, a host and an optional port" % key)
    if port is not None and not 1 <= port <= 65535:
        raise HaEnvError("%s has an invalid port" % key)
    if any(ch.isspace() or ord(ch) < 0x21 or ord(ch) > 0x7e for ch in value):
        raise HaEnvError("%s has characters that a URL cannot hold" % key)
    return "%s://%s" % (scheme, parts.netloc)


def load(path=None):
    """Read the settings file and return a HaEnv. `path` defaults to <local dir>/ha.env."""
    path = str(Path(path) if path is not None else local_dir() / "ha.env")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        raise HaEnvError("%s does not exist" % path) from None
    except OSError as error:
        # ELOOP: a symlink. Anything else: unreadable.
        raise HaEnvError("%s cannot be opened (%s)" % (path, type(error).__name__)) from None
    try:
        _check_file(fd, path)
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(64 * 1024 + 1)
    finally:
        os.close(fd)
    if len(raw) > 64 * 1024:
        raise HaEnvError("%s is larger than 64 KiB" % path)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HaEnvError("%s is not UTF-8" % path) from None
    values = _parse(text)

    for key in REQUIRED_KEYS:
        if not values.get(key):
            raise HaEnvError("%s is missing or empty" % key)
    cred = values["HA_TOKEN"]
    if not _TOKEN_SHAPE.match(cred):
        raise HaEnvError("HA_TOKEN has an invalid shape (printable characters, no spaces)")
    entity = values["HA_HELPER_ENTITY"]
    if not _ENTITY_SHAPE.match(entity):
        raise HaEnvError("HA_HELPER_ENTITY must be an %s entity id" % HELPER_DOMAIN)
    name = values["HA_HELPER_NAME"]
    if not _NAME_SHAPE.match(name) or name != name.strip():
        raise HaEnvError("HA_HELPER_NAME has an invalid shape")
    pipeline = values.get("HA_PIPELINE_ID") or None
    if pipeline is not None and not _PIPELINE_SHAPE.match(pipeline):
        raise HaEnvError("HA_PIPELINE_ID has an invalid shape")
    url_http = _url("HA_URL_HTTP", values["HA_URL_HTTP"], "http") if values.get("HA_URL_HTTP") else None
    url_https = _url("HA_URL_HTTPS", values["HA_URL_HTTPS"], "https") if values.get("HA_URL_HTTPS") else None
    if not url_http and not url_https:
        raise HaEnvError("set HA_URL_HTTP or HA_URL_HTTPS")
    ca = values.get("HA_CA_PEM") or None
    if ca is not None and (not os.path.isabs(ca) or "\x00" in ca):
        raise HaEnvError("HA_CA_PEM must be an absolute path")
    return HaEnv(cred, url_http, url_https, ca, entity, name, pipeline)
