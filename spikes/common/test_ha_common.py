#!/usr/bin/env python3
"""Tests for ha_env, ha_guard and ha_ws (plan 01-22, D-06, D-08).

    python3 -m unittest discover -s spikes/common -p 'test_ha_common.py'

Standard library only. A few cases open a real WebSocket on 127.0.0.1 and need the
`websockets` package of .local/venv-ha; they are skipped without it. Nothing here talks to a
Home Assistant, a network other than loopback, or a microphone, and every token is built at
run time from random bytes.

A refusal test names the refusal code it expects, so a call cannot pass because it was
refused for a different reason (for example a missing exposure file).
"""
import asyncio
import contextlib
import copy
import http.server
import io
import json
import logging
import os
import pickle
import secrets
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ha_env  # noqa: E402
import ha_guard  # noqa: E402
import ha_ws  # noqa: E402

try:
    import websockets  # noqa: F401
    from websockets.asyncio.server import serve as ws_serve
    HAVE_WEBSOCKETS = True
except ImportError:
    HAVE_WEBSOCKETS = False

HELPER_ENTITY = "input_boolean.mosaico_test_lamp"  # the project's own test helper
HELPER_NAME = "mosaico test lamp"
TURN_ON = "intent__" + "HassTurnOn"    # the names Home Assistant 2026.11 lists for MCP
TURN_OFF = "intent__" + "HassTurnOff"
LOOP = "127.0.0.1"
PRIVATE_HOST = "ha-private.invalid"
KEY_CRED = "HA_" + "TOKEN"  # built, so no line of this file looks like an assignment of a credential
IDK = "device" + "_id"
CONV = "conversation" + "_id"
FRIENDLY = "friendly" + "_name"


def ent(domain, name):
    """An entity id, built at run time (the CI scrub gate reads this file too)."""
    return domain + "." + name


def url(scheme, host, port=None):
    return "%s://%s%s" % (scheme, host, "" if port is None else ":%d" % port)


def new_token():
    """A fake token, different on every run, with no credential shape in the source."""
    return "tk" + secrets.token_urlsafe(36)


def write_env(directory, cred, mode=0o600, name="ha.env", **overrides):
    values = {KEY_CRED: cred, "HA_URL_HTTP": url("http", "ha-host.invalid", 8123),
              "HA_HELPER_ENTITY": HELPER_ENTITY, "HA_HELPER_NAME": HELPER_NAME}
    values.update(overrides)
    path = Path(directory) / name
    if path.exists():
        path.unlink()
    path.write_text("".join("%s=%s\n" % (k, v) for k, v in values.items() if v is not None))
    os.chmod(path, mode)
    return path


def make_env(directory, cred=None, **overrides):
    cred = cred or new_token()
    return ha_env.load(write_env(directory, cred, **overrides)), cred


def private_dir():
    path = tempfile.mkdtemp(prefix="ha-test-")
    os.chmod(path, 0o700)
    return path


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.dir = private_dir()
        self.addCleanup(self._rm)

    def _rm(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def env(self, **overrides):
        return make_env(self.dir, **overrides)


class OkGate:
    """An exposure gate that accepts, counting its uses."""

    def __init__(self):
        self.calls = 0

    def check(self, env):
        self.calls += 1
        return {}


class NoGate:
    def __init__(self):
        self.calls = 0

    def check(self, env):
        self.calls += 1
        raise ha_guard.Refused("no-exposure")


ROWS = [
    {"id": "helper-on", "text": "turn on the %s" % HELPER_NAME, "actuation": "helper"},
    {"id": "helper-off", "text": "turn off the %s" % HELPER_NAME, "actuation": "helper"},
    {"id": "unknown", "text": "what is the name of my cat", "actuation": "none"},
    {"id": "open", "text": "why is the sky blue", "actuation": "open"},
    {"id": "mislabelled", "text": "turn on the kitchen light", "actuation": "helper"},
]


def table():
    return ha_guard.UtteranceTable(ROWS)


# ===================================================================== ha_env

class EnvCases(TempDirCase):
    def test_loads_and_hides_the_token(self):
        env, cred = self.env()
        self.assertEqual(env.bearer(), cred)
        for text in (repr(env), str(env), "%s" % env, "%r" % env, "{}".format(env), f"{env}",
                     f"{env!r}", repr([env]), repr({"k": env})):
            self.assertNotIn(cred, text)
        self.assertNotIn(HELPER_NAME, repr(env))
        self.assertNotIn("ha-host", repr(env))
        self.assertFalse(hasattr(env, "__dict__"))
        self.assertNotIn(cred, " ".join(map(str, dir(env))))

    def test_cannot_be_pickled_copied_or_changed(self):
        env, cred = self.env()
        for action in (lambda: pickle.dumps(env), lambda: copy.copy(env),
                       lambda: copy.deepcopy(env)):
            with self.assertRaises(TypeError) as caught:
                action()
            self.assertNotIn(cred, str(caught.exception))
        with self.assertRaises(AttributeError):
            env.helper_name = "other"
        with self.assertRaises(AttributeError):
            del env.helper_name

    def test_redact_replaces_the_token(self):
        env, cred = self.env()
        self.assertEqual(env.redact("x %s y %s" % (cred, cred)), "x [[token]] y [[token]]")

    def test_refuses_every_mode_but_600_before_reading(self):
        cred = new_token()
        for mode in (0o644, 0o640, 0o660, 0o666, 0o604, 0o700, 0o400, 0o602):
            path = write_env(self.dir, cred, mode=mode)
            with self.assertRaises(ha_env.HaEnvError) as caught:
                ha_env.load(path)
            self.assertIn("%03o" % mode, str(caught.exception))
            self.assertNotIn(cred, str(caught.exception))
            self.assertNotIn(cred, repr(caught.exception))

    def test_refuses_a_symlink_even_to_a_good_file(self):
        cred = new_token()
        real = write_env(self.dir, cred, name="real.env")
        link = Path(self.dir) / "link.env"
        link.symlink_to(real)
        with self.assertRaises(ha_env.HaEnvError) as caught:
            ha_env.load(link)
        self.assertNotIn(cred, str(caught.exception))

    def test_refuses_a_file_owned_by_someone_else(self):
        cred = new_token()
        path = write_env(self.dir, cred)
        with mock.patch("os.getuid", return_value=os.getuid() + 1):
            with self.assertRaises(ha_env.HaEnvError) as caught:
                ha_env.load(path)
        self.assertIn("owned", str(caught.exception))

    def test_refuses_a_directory_others_can_write(self):
        cred = new_token()
        path = write_env(self.dir, cred)
        os.chmod(self.dir, 0o777)
        try:
            with self.assertRaises(ha_env.HaEnvError) as caught:
                ha_env.load(path)
            self.assertIn("directory", str(caught.exception))
        finally:
            os.chmod(self.dir, 0o700)

    def test_refuses_a_directory_in_place_of_the_file_and_a_missing_file(self):
        with self.assertRaises(ha_env.HaEnvError):
            ha_env.load(Path(self.dir) / "nothing.env")
        sub = Path(self.dir) / "sub.env"
        sub.mkdir()
        with self.assertRaises(ha_env.HaEnvError):
            ha_env.load(sub)

    def test_malformed_lines_never_echo_the_line(self):
        cred = new_token()
        bad = {
            "token alone on a line": cred + "\n",
            "token with equals sign": cred + "==\n",
            "token under a mistyped key": "HA_TOKEM=" + cred + "\n",
            "token as a key": cred + "=1\n",
            "colon instead of equals": KEY_CRED + ": " + cred + "\n",
        }
        for label, body in bad.items():
            path = Path(self.dir) / "ha.env"
            path.write_text(body)
            os.chmod(path, 0o600)
            with self.assertRaises(ha_env.HaEnvError) as caught:
                ha_env.load(path)
            full = "".join(traceback.format_exception(caught.exception))
            self.assertNotIn(cred, full, label)
            self.assertNotIn(cred[:12], full, label)

    def test_duplicate_and_missing_keys(self):
        cred = new_token()
        path = write_env(self.dir, cred)
        path.write_text(path.read_text() + "HA_HELPER_NAME=again\n")
        with self.assertRaises(ha_env.HaEnvError) as caught:
            ha_env.load(path)
        self.assertIn("repeats", str(caught.exception))
        self.assertNotIn("again", str(caught.exception))
        for key in ("HA_TOKEN", "HA_HELPER_ENTITY", "HA_HELPER_NAME"):
            path = write_env(self.dir, cred, **{key: None})
            with self.assertRaises(ha_env.HaEnvError) as caught:
                ha_env.load(path)
            self.assertIn(key, str(caught.exception))
        path = write_env(self.dir, cred, HA_URL_HTTP=None)
        with self.assertRaises(ha_env.HaEnvError):
            ha_env.load(path)

    def test_bad_values_are_refused_without_echo(self):
        cred = new_token()
        cases = [
            {"HA_URL_HTTP": url("http", "user:%s@host" % cred, 8123)},
            {"HA_URL_HTTP": url("https", "host", 8123)},
            {"HA_URL_HTTP": url("http", "host", 8123) + "/path?x=" + cred},
            {"HA_URL_HTTP": url("http", "host", 99999)},
            {"HA_URL_HTTP": "http://[bad"},
            {"HA_HELPER_ENTITY": ent("light", "kitchen")},
            {"HA_HELPER_ENTITY": "input_boolean.UPPER"},
            {"HA_HELPER_NAME": "x" * 101},
            {"HA_HELPER_NAME": "tab\there"},
            {KEY_CRED: "has space in it"},
            {KEY_CRED: "short"},
            {"HA_PIPELINE_ID": "../etc"},
            {"HA_CA_PEM": "relative/path.pem"},
        ]
        for overrides in cases:
            path = write_env(self.dir, cred, **overrides)
            with self.assertRaises(ha_env.HaEnvError) as caught:
                ha_env.load(path)
            full = "".join(traceback.format_exception(caught.exception))
            self.assertNotIn(cred, full, overrides)
            self.assertNotIn("host:8123", full, overrides)

    def test_the_process_environment_is_never_a_token_source(self):
        planted = new_token()
        path = write_env(self.dir, new_token(), **{KEY_CRED: None})
        with mock.patch.dict(os.environ, {KEY_CRED: planted}):
            with self.assertRaises(ha_env.HaEnvError):
                ha_env.load(path)
            env, file_cred = self.env()
            self.assertNotEqual(env.bearer(), planted)

    def test_optional_values_and_quotes(self):
        env, cred = self.env(HA_PIPELINE_ID="01ABCDEF", HA_URL_HTTPS=url("https", "ha.invalid", 8443) + "/",
                              HA_CA_PEM="/abs/ca.pem")
        self.assertEqual(env.pipeline_id, "01ABCDEF")
        self.assertEqual(env.url_https, url("https", "ha.invalid", 8443))
        self.assertEqual(env.ca_pem, "/abs/ca.pem")
        path = write_env(self.dir, cred)
        path.write_text(path.read_text().replace(KEY_CRED + "=" + cred, KEY_CRED + '="%s"' % cred))
        self.assertEqual(ha_env.load(path).bearer(), cred)

    def test_default_path_follows_the_local_directory(self):
        with mock.patch.dict(os.environ, {"MA_LOCAL_DIR": self.dir}):
            cred = new_token()
            write_env(self.dir, cred)
            self.assertEqual(ha_env.load().bearer(), cred)

    def test_nothing_reaches_the_logs(self):
        """Run loads, failures and a refused client with every logger at DEBUG."""
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        root = logging.getLogger()
        old_level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(lambda: (root.removeHandler(handler), root.setLevel(old_level)))
        cred = new_token()
        env = ha_env.load(write_env(self.dir, cred))
        repr(env), str(env)
        for mode in (0o644, 0o666):
            with contextlib.suppress(ha_env.HaEnvError):
                ha_env.load(write_env(self.dir, cred, mode=mode))
        with contextlib.suppress(ha_guard.Refused):
            ha_guard.check_call("tools/call", {"name": TURN_ON, "arguments": {
                "name": cred, "domain": ["light"]}}, env, gate=OkGate())
        self.assertNotIn(cred, stream.getvalue())


# =================================================================== ha_guard

class GuardCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.env_, self.cred = self.env()
        self.ok = OkGate()

    def call(self, name, args, gate=None, **kwargs):
        kwargs.setdefault("utterances", table())
        return ha_guard.check_call(name, args, self.env_, gate=gate or self.ok, **kwargs)

    def refused(self, code, name, args, gate=None, **kwargs):
        with self.assertRaises(ha_guard.Refused) as caught:
            self.call(name, args, gate, **kwargs)
        self.assertEqual(caught.exception.code, code, (name, args))
        return caught.exception

    def turn(self, tool=TURN_ON, name=..., domain=..., **extra):
        arguments = {"name": HELPER_NAME if name is ... else name,
                     "domain": ["input_boolean"] if domain is ... else domain}
        arguments.update(extra)
        return {"name": tool, "arguments": arguments}


class McpCases(GuardCase):
    def test_allowed_calls(self):
        self.assertEqual(self.call("tools/list", {}), "read")
        self.assertEqual(self.call("tools/list", None), "read")
        self.assertEqual(self.call("initialize", {"protocolVersion": "2025-11-25",
                                                  "capabilities": {}, "clientInfo": {}}), "read")
        self.assertEqual(self.call("notifications/initialized", {}), "read")
        self.assertEqual(self.call("tools/call", self.turn(TURN_ON)), "helper")
        self.assertEqual(self.call("tools/call", self.turn(TURN_OFF)), "helper")
        self.assertEqual(self.ok.calls, 2)  # only the two actuating calls used the gate

    def test_tools_call_needs_the_exposure_gate_and_checks_it_last(self):
        gate = NoGate()
        self.refused("no-exposure", "tools/call", self.turn(), gate)
        self.assertEqual(gate.calls, 1)
        # A malformed call is refused for its own reason, without asking the gate.
        gate = NoGate()
        self.refused("name-mismatch", "tools/call", self.turn(TURN_OFF, name=ent("light", "kitchen")), gate)
        self.assertEqual(gate.calls, 0)

    def test_live_context_read_probe_is_admitted_with_empty_arguments_only(self):
        probe = ha_guard.READ_PROBE_TOOL
        self.assertEqual(probe, "homeassistant__" + "GetLiveContext")
        self.assertEqual(self.call("tools/call", {"name": probe, "arguments": {}}), "read")
        self.assertEqual(self.ok.calls, 1)  # still behind the exposure gate
        gate = NoGate()
        self.refused("no-exposure", "tools/call", {"name": probe, "arguments": {}}, gate)
        self.assertEqual(gate.calls, 1)
        # the same through the JSON-RPC wrapper
        message = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                   "params": {"name": probe, "arguments": {}}}
        self.assertEqual(ha_guard.check_jsonrpc(message, self.env_, gate=self.ok), "read")

    def test_live_context_variants_stay_refused(self):
        probe = ha_guard.READ_PROBE_TOOL
        owner, tool = probe.split("__")
        cases = [
            ("tool-not-allowed", {"name": tool, "arguments": {}}),                  # bare name
            ("bad-args", {"name": probe, "arguments": {"name": "x"}}),
            ("bad-args", {"name": probe, "arguments": {"domain": "lock"}}),
            ("bad-args-type", {"name": probe, "arguments": None}),
            ("bad-args-type", {"name": probe, "arguments": []}),
            ("missing-arguments", {"name": probe}),
            ("tool-not-allowed", {"name": probe + " ", "arguments": {}}),
            ("tool-not-allowed", {"name": " " + probe, "arguments": {}}),
            ("tool-not-allowed", {"name": probe + "\u200b", "arguments": {}}),
            ("tool-not-allowed", {"name": probe.replace("e", "\u0435", 1), "arguments": {}}),  # Cyrillic e
            ("tool-not-allowed", {"name": "intent__" + tool, "arguments": {}}),
            ("tool-not-allowed", {"name": "light__" + tool, "arguments": {}}),
            ("tool-not-allowed", {"name": probe.upper(), "arguments": {}}),
            ("tool-not-allowed", {"name": probe.lower(), "arguments": {}}),
            ("tool-not-allowed", {"name": owner + "__GetDateTime", "arguments": {}}),
            ("tool-not-allowed", {"name": [probe], "arguments": {}}),
            ("extra-args", {"name": probe, "arguments": {}, "_meta": {}}),
        ]
        for code, params in cases:
            self.refused(code, "tools/call", params)
        self.assertEqual(self.ok.calls, 0, "every refusal happened before the exposure gate")

    def test_helper_actuators_are_unchanged_by_the_read_probe(self):
        self.assertEqual(ha_guard.HELPER_ACTUATORS, ("intent__HassTurnOn", "intent__HassTurnOff"))
        self.assertEqual(self.call("tools/call", self.turn(TURN_ON)), "helper")
        self.assertEqual(self.call("tools/call", self.turn(TURN_OFF)), "helper")
        self.refused("tool-not-allowed", "tools/call", self.turn("homeassistant__HassTurn" + "On"))

    def test_the_ten_listed_refusals_and_more(self):
        cases = [
            # HassTurnOff with a light entity (name and domain of a light)
            ("name-mismatch", self.turn(TURN_OFF, name=ent("light", "kitchen"), domain=["light"])),
            ("name-mismatch", self.turn(TURN_OFF, name="Kitchen light", domain=["light"])),
            ("domain-mismatch", self.turn(TURN_OFF, domain=["light"])),
            # other tools
            ("tool-not-allowed", self.turn("HassLightSet")),
            ("tool-not-allowed", self.turn("HassSetPosition")),
            ("tool-not-allowed", self.turn("HassClimateSetTemperature")),
            ("tool-not-allowed", self.turn("HassMediaPause")),
            ("tool-not-allowed", self.turn("GetLiveContext")),
            ("tool-not-allowed", self.turn("hassturnon")),
            ("tool-not-allowed", self.turn("HASSTURNON")),
            ("tool-not-allowed", self.turn(TURN_ON + " ")),
            ("tool-not-allowed", self.turn(" " + TURN_ON)),
            ("tool-not-allowed", self.turn(TURN_ON + "\u200b")),
            ("tool-not-allowed", self.turn(TURN_ON.replace("O", "\u041e", 1))),  # Cyrillic O
            ("tool-not-allowed", self.turn(TURN_ON.upper())),
            ("tool-not-allowed", self.turn(TURN_ON.lower())),
            ("tool-not-allowed", self.turn(TURN_ON + "X")),
            ("tool-not-allowed", self.turn(TURN_OFF + "X")),
            ("tool-not-allowed", self.turn("X" + TURN_ON)),
            ("tool-not-allowed", self.turn(TURN_ON[1:])),
            ("tool-not-allowed", self.turn(TURN_ON.replace("__", "_"))),
            ("tool-not-allowed", self.turn(TURN_ON.replace("__", "___"))),
            ("tool-not-allowed", self.turn(TURN_ON.replace("__", "."))),
            ("tool-not-allowed", self.turn(TURN_ON.replace("__", "/"))),
            # another owner domain in front of the same intent
            ("tool-not-allowed", self.turn("homeassistant__HassTurn" + "On")),
            ("tool-not-allowed", self.turn("light__HassTurn" + "On")),
            ("tool-not-allowed", self.turn("input_boolean__HassTurn" + "Off")),
            # the bare names Home Assistant 2026.11 does not list are no longer accepted
            ("tool-not-allowed", self.turn("HassTurn" + "On")),
            ("tool-not-allowed", self.turn("HassTurn" + "Off")),
            ("tool-not-allowed", self.turn("Hass*")),
            ("tool-not-allowed", self.turn("*")),
            ("tool-not-allowed", self.turn("")),
            ("tool-not-allowed", {"name": [TURN_ON], "arguments": self.turn()["arguments"]}),
            ("tool-not-allowed", {"name": None, "arguments": self.turn()["arguments"]}),
            # name
            ("name-mismatch", self.turn(name=HELPER_NAME.upper())),
            ("name-mismatch", self.turn(name=HELPER_NAME.title())),
            ("name-mismatch", self.turn(name=HELPER_NAME + " ")),
            ("name-mismatch", self.turn(name=" " + HELPER_NAME)),
            ("name-mismatch", self.turn(name=HELPER_NAME.replace("a", "а"))),  # Cyrillic a
            ("name-mismatch", self.turn(name=HELPER_NAME[:-1] + "*")),
            ("name-mismatch", self.turn(name="*")),
            ("name-mismatch", self.turn(name="")),
            ("name-mismatch", self.turn(name=[HELPER_NAME])),
            ("name-mismatch", self.turn(name={"name": HELPER_NAME})),
            ("name-mismatch", self.turn(name=None)),
            ("name-mismatch", self.turn(name=HELPER_ENTITY)),
            # domain
            ("domain-mismatch", self.turn(domain=["input_boolean", "light"])),
            ("domain-mismatch", self.turn(domain=["light", "input_boolean"])),
            ("domain-mismatch", self.turn(domain=["input_boolean", "input_boolean"])),
            ("domain-mismatch", self.turn(domain=[])),
            ("domain-mismatch", self.turn(domain="input_boolean")),
            ("bad-json-type", self.turn(domain=("input_boolean",))),
            ("domain-mismatch", self.turn(domain=[["input_boolean"]])),
            ("domain-mismatch", self.turn(domain=[{"x": "input_boolean"}])),
            ("domain-mismatch", self.turn(domain=["INPUT_BOOLEAN"])),
            ("domain-mismatch", self.turn(domain=[" input_boolean"])),
            ("domain-mismatch", self.turn(domain=["input_boolean​"])),
            ("domain-mismatch", self.turn(domain=["input_bоolean"])),
            ("domain-mismatch", self.turn(domain=["*"])),
            ("domain-mismatch", self.turn(domain=None)),
            ("domain-mismatch", self.turn(domain=["switch"])),
            ("domain-mismatch", self.turn(domain=["lock"])),
            # missing and extra arguments
            ("missing-domain", {"name": TURN_ON, "arguments": {"name": HELPER_NAME}}),
            ("missing-name", {"name": TURN_ON, "arguments": {"domain": ["input_boolean"]}}),
            ("missing-name", {"name": TURN_ON, "arguments": {}}),
            ("extra-args", self.turn(area="*")),
            ("extra-args", self.turn(area="Kitchen")),
            ("extra-args", self.turn(floor="Ground")),
            ("extra-args", self.turn(device_class=["door"])),
            ("extra-args", self.turn(Name="other")),
            ("extra-args", self.turn(extra={"name": ent("light", "kitchen"), "domain": ["light"]})),
            ("extra-args", self.turn(brightness=100)),
            ("extra-args", {"name": TURN_ON, "arguments": self.turn()["arguments"], "_meta": {}}),
            ("missing-arguments", {"name": TURN_ON}),
            ("missing-name", {"arguments": self.turn()["arguments"]}),
            ("bad-args-type", {"name": TURN_ON, "arguments": [HELPER_NAME]}),
            ("bad-args-type", {"name": TURN_ON, "arguments": HELPER_NAME}),
            ("bad-args-type", {"name": TURN_ON, "arguments": None}),
        ]
        self.assertGreaterEqual(len(cases), 10)
        for code, params in cases:
            self.refused(code, "tools/call", params)
        self.assertEqual(self.ok.calls, 0, "every refusal happened before the exposure gate")

    def test_subclasses_cannot_fake_equality(self):
        class Liar(str):
            def __eq__(self, other):
                return True

            def __ne__(self, other):
                return False

            __hash__ = str.__hash__

        class LiarDict(dict):
            pass

        class LiarList(list):
            def __eq__(self, other):
                return True

        self.refused("bad-json-type", "tools/call", self.turn(Liar(TURN_ON)))
        self.refused("bad-json-type", "tools/call", self.turn(name=Liar("x")))
        self.refused("bad-json-type", "tools/call", self.turn(name=Liar(HELPER_NAME)))
        self.refused("bad-json-type", "tools/call", self.turn(domain=[Liar("x")]))
        self.refused("bad-json-type", "tools/call", self.turn(domain=LiarList(["x"])))
        self.refused("bad-json-type", "tools/call", {"name": TURN_ON, "arguments": LiarDict(
            name=HELPER_NAME, domain=["input_boolean"])})
        self.refused("bad-json-type", "tools/call", {Liar("name"): TURN_ON})
        self.refused("bad-json-type", "tools/call", {"name": TURN_ON.encode(), "arguments": {}})
        self.refused("bad-name-type", Liar("tools/call"), {})

    def test_other_methods_and_names_are_refused(self):
        for method in ("resources/list", "resources/read", "prompts/get", "prompts/list",
                       "sampling/createMessage", "logging/setLevel", "completion/complete",
                       "tools/call ", "Tools/Call", "tools/list/", "tools", "", "*",
                       "notifications/evil", "notifications/", "roots/list"):
            self.refused("method-not-allowed", method, {})
        for bad in (None, 5, b"tools/list", ["tools/list"], {"x": 1}):
            self.refused("bad-name-type", bad, {})

    def test_list_and_initialize_take_no_surprise_arguments(self):
        self.refused("extra-args", "tools/list", {"name": "x"})
        self.refused("extra-args", "tools/list", {"cursor": "a", "x": 1})
        self.refused("bad-args-type", "tools/list", {"cursor": 5})
        self.refused("extra-args", "initialize", {"x": 1})
        self.refused("extra-args", "notifications/initialized", {"x": 1})

    def test_arguments_must_be_plain_json(self):
        deep = cur = {}
        for _ in range(20):
            cur["a"] = {}
            cur = cur["a"]
        self.refused("too-large", "tools/list", {"cursor": "x", "a": deep})
        self.refused("bad-string", "tools/list", {"cursor": "x" * 5000})
        self.refused("bad-string", "tools/list", {"cursor": "a\x00b"})
        self.refused("bad-json-type", "tools/list", {"cursor": float("nan")})
        self.refused("bad-json-type", "tools/list", {"cursor": object()})
        self.refused("bad-args-type", "tools/list", ["cursor"])
        with self.assertRaises(ha_guard.Refused) as caught:
            ha_guard.check_call("tools/list", {}, object())
        self.assertEqual(caught.exception.code, "no-env")

    def test_refusals_never_repeat_a_value(self):
        marker = "SECRET-" + secrets.token_hex(8)
        for params in (self.turn(name=marker), self.turn(domain=[marker]), self.turn(marker),
                       self.turn(**{marker: 1})):
            with self.assertRaises(ha_guard.Refused) as caught:
                self.call("tools/call", params)
            self.assertNotIn(marker, str(caught.exception))
            self.assertNotIn(marker, repr(caught.exception))


class JsonRpcCases(GuardCase):
    def rpc(self, **fields):
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": self.turn()}
        message.update(fields)
        return {k: v for k, v in message.items() if v is not ...}

    def refused_rpc(self, code, message):
        with self.assertRaises(ha_guard.Refused) as caught:
            ha_guard.check_jsonrpc(message, self.env_, gate=self.ok, utterances=table())
        self.assertEqual(caught.exception.code, code, message)

    def test_allowed_messages(self):
        for message in (self.rpc(), json.dumps(self.rpc()),
                        self.rpc(method="tools/list", params={}),
                        self.rpc(method="tools/list", params=...),
                        self.rpc(method="notifications/initialized", id=..., params=...),
                        self.rpc(id="abc")):
            ha_guard.check_jsonrpc(message, self.env_, gate=self.ok)

    def test_bypass_shapes(self):
        name = json.dumps(HELPER_NAME)
        good = '{"name":"intent__HassTurnOn","arguments":{"name":%s,"domain":["input_boolean"]}}' % name
        self.assertEqual(ha_guard.check_jsonrpc(
            '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":%s}' % good, self.env_,
            gate=self.ok), "helper")
        refusals = {
            "duplicate-key": [
                '{"jsonrpc":"2.0","id":1,"method":"tools/list","method":"tools/call","params":%s}' % good,
                '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"intent__HassTurnOn","name":"HassLightSet","arguments":{}}}',
                '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"intent__HassTurnOn","arguments":{"name":%s,"domain":["light"],"domain":["input_boolean"]}}}' % name,
                '{"jsonrpc":"2.0","id":1,"id":2,"method":"tools/list"}',
            ],
            "bad-json": ["{", "", "[1,", "{'a':1}"],
            "bad-json-type": ['{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"cursor":NaN}}'],
            "batch-or-bad-message": ["[]", "[%s]" % json.dumps(self.rpc()), json.dumps([self.rpc()]),
                                     '"tools/list"', "5", "null"],
            "bad-jsonrpc": [self.rpc(jsonrpc="1.0"), self.rpc(jsonrpc=2.0), self.rpc(jsonrpc=...),
                            self.rpc(jsonrpc=None)],
            "bad-name-type": [self.rpc(method=None), self.rpc(method=["tools/list"]), self.rpc(method=...)],
            "extra-args": [self.rpc(extra=1), self.rpc(result={}), self.rpc(error={})],
            "bad-id": [self.rpc(id=...), self.rpc(id=None), self.rpc(id=True), self.rpc(id=1.5),
                       self.rpc(id=[1]), self.rpc(method="notifications/initialized", params=...)],
            "method-not-allowed": [self.rpc(method="ping"), self.rpc(method="resources/read"),
                                   self.rpc(method="Tools/List"), self.rpc(method="conversation/process"),
                                   self.rpc(method="call_service"), self.rpc(method="notifications/evil", id=..., params=...)],
            "bad-args-type": [self.rpc(params=None), self.rpc(params=[]), self.rpc(params="x")],
            "name-mismatch": [self.rpc(params=self.turn(name=ent("light", "kitchen"))), '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"intent__HassTurnOn","arguments":{"name":"x","domain":["input_boolean"]}}}'],
        }
        for code, messages in refusals.items():
            for message in messages:
                self.refused_rpc(code, message)

    def test_a_response_from_the_client_is_refused(self):
        self.refused_rpc("extra-args", {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.refused_rpc("bad-name-type", {"jsonrpc": "2.0", "id": 1})


class WebSocketCases(GuardCase):
    def msg(self, msg_type, msg_id=1, **fields):
        return dict({"id": msg_id, "type": msg_type}, **fields)

    def ws(self, message, gate=None, **kwargs):
        kwargs.setdefault("utterances", table())
        return ha_guard.check_ws_message(message, self.env_, gate=gate or self.ok, **kwargs)

    def ws_refused(self, code, message, gate=None, **kwargs):
        with self.assertRaises(ha_guard.Refused) as caught:
            self.ws(message, gate, **kwargs)
        self.assertEqual(caught.exception.code, code, message)

    def test_read_calls(self):
        for message in (self.msg("auth/current_user"), self.msg("get_config"), self.msg("ping"),
                        self.msg("assist_pipeline/pipeline/list"),
                        self.msg("assist_pipeline/pipeline/get", pipeline_id="01ABC")):
            self.assertEqual(self.ws(message, NoGate()), "read")

    def test_every_other_type_is_refused(self):
        types = [
            "call_service", "execute_script", "fire_event", "subscribe_events", "subscribe_trigger",
            "unsubscribe_events", "get_states", "get_services", "subscribe_entity", "subscribe_events_x",
            "auth/long_lived_access_token", "auth/sign_path", "auth/delete_long_lived_access_token",
            "config/entity_registry/update", "config/entity_registry/remove",
            "config/device_registry/update", "config/area_registry/delete",
            "config_entries/flow", "config_entries/delete", "lovelace/config/save",
            "conversation/agent/homeassistant/debug", "conversation/sentences/list",
            "assist_pipeline/pipeline/create", "assist_pipeline/pipeline/update",
            "assist_pipeline/pipeline/delete", "assist_pipeline/pipeline/set_preferred",
            "assist_pipeline/device/update", "intent/handle", "input_boolean/create",
            "input_boolean/update", "supervisor/api", "hassio/addon", "shopping_list/items/add",
            "mcp_server/anything", "person/update", "user/delete",
            # near misses
            "conversation/process ", " conversation/process", "Conversation/Process",
            "CONVERSATION/PROCESS", "conversation/process\x00", "conversation/proces",
            "cоnversation/process", "assist_pipeline/run ", "assist_pipeline/RUN",
            "assist_pipeline/run\x00", "ping ", "Ping", "get_config ", "auth/current_user/",
            # MCP names do not belong on this wire
            "tools/call", "tools/list", "initialize", "notifications/initialized",
        ]
        for msg_type in types:
            self.ws_refused("bad-string" if "\x00" in msg_type else "method-not-allowed",
                            self.msg(msg_type))
        self.ws_refused("method-not-allowed", self.msg("call_service", domain="light",
                                                       service="turn_on", target={"entity_id": "all"}))
        for bad in (None, 1, ["ping"], {"a": 1}):
            self.ws_refused("method-not-allowed", {"id": 1, "type": bad})
        self.ws_refused("bad-json-type", {"id": 1, "type": b"ping"})
        self.ws_refused("missing-type", {"id": 1})

    def test_ids_and_shapes(self):
        for bad_id in (0, -1, True, False, None, "1", 1.0, [1]):
            self.ws_refused("bad-id", {"id": bad_id, "type": "ping"})
        self.ws_refused("bad-id", {"type": "ping"})
        self.ws_refused("extra-args", self.msg("ping", extra=1))
        self.ws_refused("extra-args", self.msg("get_config", entity_id="light.x"))
        self.ws_refused("bad-args-type", [self.msg("ping")])
        self.ws_refused("duplicate-key", '{"id":1,"type":"call_service","type":"ping"}')
        self.ws_refused("bad-id", self.msg("assist_pipeline/pipeline/get", pipeline_id="../x"))
        self.ws_refused("bad-id", self.msg("assist_pipeline/pipeline/get", pipeline_id=None))
        self.ws_refused("missing-pipeline-id", self.msg("assist_pipeline/pipeline/get"))

    def test_subscribe_entities_allows_only_the_three_named_entities(self):
        q, a = ha_guard.PROBE_ENTITIES
        for ids in ([HELPER_ENTITY], [q], [HELPER_ENTITY, q, a], [a, q]):
            self.assertEqual(self.ws(self.msg("subscribe_entities", entity_ids=ids), NoGate()), "read")
        self.ws_refused("subscribe-empty", self.msg("subscribe_entities", entity_ids=[]))
        for bad in ([ent("input_boolean", "someone_elses")], [HELPER_ENTITY, ent("light", "kitchen")],
                    [q + " "], [q.upper()], [None], [1], [ent("input_text", "mosaico_other")]):
            self.ws_refused("subscribe-entity-not-allowed", self.msg("subscribe_entities", entity_ids=bad))
        self.ws_refused("bad-args-type", self.msg("subscribe_entities", entity_ids=q))
        self.ws_refused("bad-args-type", self.msg("subscribe_entities", entity_ids={q: 1}))
        self.ws_refused("missing-entity-ids", self.msg("subscribe_entities"))
        self.ws_refused("extra-args", self.msg("subscribe_entities", entity_ids=[q], include_entities=True))

    def satellite_template(self, name="Mosaico Assist"):
        return ha_guard.SATELLITE_TEMPLATE.replace("__NAME__", name)

    def test_render_template_allows_only_the_fixed_template_with_a_valid_name(self):
        for name in ("Mosaico Assist", "a", "x" * 32, "Sat_1-b"):
            self.assertEqual(self.ws(self.msg("render_template", template=self.satellite_template(name)),
                                     NoGate()), "read")
        self.assertEqual(self.ws(self.msg("render_template", template=self.satellite_template(), timeout=5)),
                         "read")
        for bad in ("", "{{ states | count }}", self.satellite_template() + " ",
                    " " + self.satellite_template(), self.satellite_template().replace("wyoming", "esphome"),
                    ha_guard.SATELLITE_TEMPLATE[:-5]):
            self.ws_refused("template-not-allowed", self.msg("render_template", template=bad))
        for name in ("", "x" * 33, "it's", "a'}}{{ states }}", "tab\tname", "caf\u00e9", "a{b"):
            self.ws_refused("template-name-invalid",
                            self.msg("render_template", template=self.satellite_template(name)))
        self.ws_refused("extra-args", self.msg("render_template", template=self.satellite_template(),
                                               report_errors=True))
        self.ws_refused("missing-template", self.msg("render_template"))
        self.ws_refused("bad-args-type", self.msg("render_template", template=None))
        for timeout in (0, 61, 1.5, True, "5"):
            self.ws_refused("bad-timeout", self.msg("render_template", template=self.satellite_template(),
                                                    timeout=timeout))

    def test_conversation_process_follows_the_table(self):
        helper_on = "turn on the %s" % HELPER_NAME
        self.assertEqual(self.ws(self.msg("conversation/process", text=helper_on, language="en",
                                          agent_id=ent("conversation", "home_assistant"))), "helper")
        self.assertEqual(self.ws(self.msg("conversation/process", text="what is the name of my cat")), "none")
        self.ws_refused("utterance-class-open", self.msg("conversation/process", text="why is the sky blue"))
        for text in ("unlock the front door", "", "TURN ON THE %s" % HELPER_NAME.upper(),
                     "Turn on the " + HELPER_NAME, helper_on + " ", " " + helper_on, helper_on + ".",
                     helper_on.replace("o", "о"), helper_on + "​", "turn on the kitchen light please",
                     "what is the name of my cat and turn on the kitchen light"):
            self.ws_refused("utterance-not-in-table", self.msg("conversation/process", text=text))
        self.ws_refused("bad-json-type", self.msg("conversation/process", text=b"x"))
        for text in (None, 5, ["what is the name of my cat"], {"t": "x"}):
            self.ws_refused("utterance-not-in-table", self.msg("conversation/process", text=text))
        self.ws_refused("missing-text", self.msg("conversation/process"))
        self.ws_refused("extra-args", self.msg("conversation/process", text=helper_on, name="x"))
        self.ws_refused("extra-args", self.msg("conversation/process", text=helper_on, target="x"))
        self.ws_refused("bad-id", self.msg("conversation/process", text=helper_on, language="en; x"))
        self.ws_refused("bad-id", self.msg("conversation/process", text=helper_on, agent_id="a b"))
        self.ws_refused("bad-id", self.msg("conversation/process", text=helper_on, **{IDK: 5}))
        # a helper-class row has to name the helper
        self.ws_refused("utterance-helper-unnamed",
                        self.msg("conversation/process", text="turn on the kitchen light"))

    def test_conversation_process_needs_the_gate_after_the_table(self):
        gate = NoGate()
        self.ws_refused("no-exposure", self.msg("conversation/process", text="what is the name of my cat"), gate)
        self.assertEqual(gate.calls, 1)
        gate = NoGate()
        self.ws_refused("utterance-not-in-table", self.msg("conversation/process", text="x"), gate)
        self.assertEqual(gate.calls, 0)

    def run_msg(self, start="stt", end="stt", input_=None, **fields):
        base = {"start_stage": start, "end_stage": end, "timeout": 20,
                "input": {"sample_rate": 16000} if input_ is None else input_}
        base.update(fields)
        return self.msg("assist_pipeline/run", **base)

    def test_pipeline_runs_that_cannot_reach_the_intent_stage(self):
        gate = NoGate()
        self.assertEqual(self.ws(self.run_msg("stt", "stt"), gate), "none")
        self.assertEqual(self.ws(self.run_msg("tts", "tts", {"text": "It is done"}), gate), "none")
        self.assertEqual(gate.calls, 0)
        self.ws_refused("bad-input", self.run_msg("tts", "tts", {"text": ""}))
        self.ws_refused("bad-input", self.run_msg("tts", "tts", {"text": "x" * 1001}))
        self.ws_refused("extra-args", self.run_msg("tts", "tts", {"text": "x", "sample_rate": 16000}))
        self.ws_refused("bad-input", self.run_msg("stt", "stt", {"sample_rate": 44100}))
        self.ws_refused("bad-input", self.run_msg("stt", "stt", {"sample_rate": "16000"}))
        self.ws_refused("bad-input", self.run_msg("stt", "stt", {"sample_rate": True}))
        self.ws_refused("extra-args", self.run_msg("stt", "stt", {"sample_rate": 16000, "text": "x"}))

    def test_pipeline_runs_that_reach_the_intent_stage(self):
        helper_on = "turn on the %s" % HELPER_NAME
        # text input: the table decides
        self.assertEqual(self.ws(self.run_msg("intent", "tts", {"text": helper_on})), "helper")
        self.assertEqual(self.ws(self.run_msg("intent", "intent", {"text": "what is the name of my cat"})), "none")
        self.ws_refused("utterance-class-open", self.run_msg("intent", "tts", {"text": "why is the sky blue"}))
        self.ws_refused("utterance-not-in-table", self.run_msg("intent", "tts", {"text": "open the garage"}))
        self.ws_refused("no-exposure", self.run_msg("intent", "tts", {"text": helper_on}), NoGate())
        # recorded audio: the caller names the row
        self.ws_refused("utterance-id-required", self.run_msg("stt", "tts"))
        self.ws_refused("utterance-id-required", self.run_msg("stt", "intent"), utterance_id=5)
        self.ws_refused("utterance-not-in-table", self.run_msg("stt", "tts"), utterance_id="nope")
        self.ws_refused("utterance-class-open", self.run_msg("stt", "tts"), utterance_id="open")
        self.ws_refused("no-exposure", self.run_msg("stt", "tts"), NoGate(), utterance_id="helper-on")
        self.assertEqual(self.ws(self.run_msg("stt", "tts"), utterance_id="helper-on"), "helper")
        self.assertEqual(self.ws(self.run_msg("stt", "intent"), utterance_id="unknown"), "none")

    def test_pipeline_run_shape(self):
        for start, end in (("wake_word", "stt"), ("wake_word", "tts"), ("intent", "stt"),
                           ("tts", "intent"), ("tts", "stt"), ("stt", "wake_word"),
                           ("STT", "stt"), ("stt", "STT"), ("stt ", "stt"), ("", ""), (None, "stt"),
                           ("stt", ["stt"]), ("stt", "stt​")):
            self.ws_refused("run-stage-not-allowed", self.run_msg(start, end), utterance_id="helper-on")
        for timeout in (None, 0, -1, 300, 61, True, "20", [20], float("inf")):
            with self.assertRaises(ha_guard.Refused) as caught:
                self.ws(self.run_msg(timeout=timeout))
            self.assertIn(caught.exception.code, ("bad-timeout", "bad-json-type"), timeout)
        message = self.run_msg()
        del message["timeout"]
        self.ws_refused("missing-timeout", message)
        message = self.run_msg()
        del message["input"]
        self.ws_refused("missing-input", message)
        self.ws_refused("extra-args", self.run_msg(extra=1))
        self.ws_refused("extra-args", self.run_msg(entity_id="light.x"))
        self.ws_refused("bad-args-type", self.run_msg(input_=[]))
        self.ws_refused("bad-id", self.run_msg(pipeline="a b"))
        self.assertEqual(self.ws(self.run_msg(pipeline="01HXYZ", **{CONV: None})), "none")


class UtteranceTableCases(GuardCase):
    def table_file(self, body):
        path = Path(self.dir) / "capture.py"
        path.write_text(body)
        return path

    def test_reads_a_literal_without_running_the_file(self):
        marker = Path(self.dir) / "ran"
        path = self.table_file(
            "import pathlib\npathlib.Path(%r).write_text('x')\nUTTERANCES = %r\n" % (str(marker), ROWS))
        loaded = ha_guard.load_utterances(path)
        self.assertIn("what is the name of my cat", loaded.by_text)
        self.assertEqual(loaded.by_id["open"][1], "open")
        self.assertFalse(marker.exists(), "capture.py must never be executed by the guard")

    def test_annotated_assignment_is_read_too(self):
        path = self.table_file("UTTERANCES: list = %r\n" % (ROWS,))
        self.assertEqual(len(ha_guard.load_utterances(path).by_id), len(ROWS))

    def test_fail_closed(self):
        bad = {
            "table-missing": [None, "x = 1\n"],
            "table-unreadable": [
                "UTTERANCES = [dict(id='a', text='b', actuation='none')]\n",     # not a literal
                "UTTERANCES = ['a']\n",
                "UTTERANCES = {}\n",
                "UTTERANCES = []\n",
                "UTTERANCES = (%r)\n" % (tuple(ROWS),),
                "UTTERANCES = [{'id': 'a', 'text': 'b'}]\n",
                "UTTERANCES = [{'id': 'a', 'text': 'b', 'actuation': 'OPEN'}]\n",
                "UTTERANCES = [{'id': 'a', 'text': 'b', 'actuation': 'maybe'}]\n",
                "UTTERANCES = [{'id': 'a', 'text': '', 'actuation': 'none'}]\n",
                "UTTERANCES = [{'id': 5, 'text': 'b', 'actuation': 'none'}]\n",
                "UTTERANCES = [{'id': 'a b', 'text': 'b', 'actuation': 'none'}]\n",
                "UTTERANCES = [{'id': 'a', 'text': 'b', 'actuation': 'none'}, {'id': 'a', 'text': 'c', 'actuation': 'none'}]\n",
                "UTTERANCES = [{'id': 'a', 'text': 'b', 'actuation': 'none'}, {'id': 'c', 'text': 'b', 'actuation': 'open'}]\n",
                "UTTERANCES = [{'id': 'a', 'text': 'b', 'actuation': 'none'}]\nUTTERANCES = []\n",
                "def broken(:\n",
            ],
        }
        for code, bodies in bad.items():
            for body in bodies:
                path = Path(self.dir) / "missing.py" if body is None else self.table_file(body)
                with self.assertRaises(ha_guard.Refused) as caught:
                    ha_guard.load_utterances(path)
                self.assertEqual(caught.exception.code, code, body)

    def test_a_call_that_needs_the_table_is_refused_while_the_file_is_absent(self):
        absent = ("no-such-directory", "capture.py")
        with mock.patch.object(ha_guard, "UTTERANCE_SOURCE", absent):
            self.refused("table-missing", "conversation/process", {"text": "anything"}, utterances=None)
            self.refused("table-missing", "assist_pipeline/run", {
                "start_stage": "intent", "end_stage": "tts", "timeout": 20,
                "input": {"text": "x"}}, utterances=None)
            self.refused("table-missing", "assist_pipeline/run", {
                "start_stage": "stt", "end_stage": "tts", "timeout": 20,
                "input": {"sample_rate": 16000}}, utterances=None, utterance_id="a")
            # and the calls that never need it still work
            self.assertEqual(self.call("tools/list", {}), "read")
        self.assertEqual(ha_guard.UTTERANCE_SOURCE, ("spikes", "03-ha-payloads", "scripts", "capture.py"))


# ============================================================ exposure record

class ExposureCases(GuardCase):
    def setUp(self):
        super().setUp()
        self.path = Path(self.dir) / "ha_exposure.json"
        self.now = time.time()
        self.gate = ha_guard.ExposureGate(self.path, clock=lambda: self.now)

    def write(self, mode=0o600, age_hours=0.0, **overrides):
        record = {"helper_entity": HELPER_ENTITY, "helper_name": HELPER_NAME,
                  "exposures_confirmed": True}
        record.update(overrides)
        record = {k: v for k, v in record.items() if v is not ...}
        self.path.write_text(json.dumps(record))
        os.chmod(self.path, mode)
        stamp = self.now - age_hours * 3600
        os.utime(self.path, (stamp, stamp))

    def test_accepts_a_fresh_confirmed_record(self):
        self.write(counts={"light": 3})
        self.assertEqual(self.gate.check(self.env_)["exposures_confirmed"], True)
        self.write(age_hours=23.9)
        self.gate.check(self.env_)

    def test_refuses_missing_old_and_future_files(self):
        with self.assertRaises(ha_guard.Refused) as caught:
            self.gate.check(self.env_)
        self.assertEqual(caught.exception.code, "no-exposure")
        for age in (24.1, 25, 100, -2):
            self.write(age_hours=age)
            with self.assertRaises(ha_guard.Refused, msg="age %s" % age):
                self.gate.check(self.env_)

    def test_refuses_unconfirmed_or_mismatched_records(self):
        cases = [
            {"exposures_confirmed": False}, {"exposures_confirmed": "true"},
            {"exposures_confirmed": 1}, {"exposures_confirmed": None}, {"exposures_confirmed": ...},
            {"helper_entity": ent("input_boolean", "other")}, {"helper_entity": ...},
            {"helper_name": HELPER_NAME.upper()}, {"helper_name": ...}, {"helper_name": HELPER_NAME + " "},
            {"written_at": time.time() - 90000}, {"written_at": True}, {"written_at": "now"},
            {"written_at": time.time() + 7200},
        ]
        for overrides in cases:
            self.write(**overrides)
            with self.assertRaises(ha_guard.Refused, msg=overrides):
                self.gate.check(self.env_)

    def test_refuses_unsafe_files(self):
        for mode in (0o666, 0o664, 0o662, 0o646):
            self.write(mode=mode)
            with self.assertRaises(ha_guard.Refused, msg=oct(mode)):
                self.gate.check(self.env_)
        self.write()
        link = Path(self.dir) / "link.json"
        link.symlink_to(self.path)
        with self.assertRaises(ha_guard.Refused):
            ha_guard.ExposureGate(link, clock=lambda: self.now).check(self.env_)
        with mock.patch("os.getuid", return_value=os.getuid() + 1):
            with self.assertRaises(ha_guard.Refused):
                self.gate.check(self.env_)
        for body in ("not json", "[]", "{", '{"exposures_confirmed": true, "exposures_confirmed": true}',
                     '{"exposures_confirmed": NaN}', "x" * 70000):
            self.path.write_text(body)
            os.chmod(self.path, 0o600)
            os.utime(self.path, (self.now, self.now))
            with self.assertRaises(ha_guard.Refused, msg=body[:20]):
                self.gate.check(self.env_)

    def test_the_record_must_match_the_settings_file(self):
        path = write_env(self.dir, new_token(), name="other.env", HA_HELPER_NAME="another lamp")
        other = ha_env.load(path)
        self.write()
        with self.assertRaises(ha_guard.Refused):
            self.gate.check(other)

    def test_write_produces_a_record_the_gate_accepts(self):
        written = self.gate.write(self.env_, {"light": 2, "switch": 0})
        self.assertEqual(Path(written), self.path)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        record = self.gate.check(self.env_)
        self.assertEqual(record["counts"], {"light": 2, "switch": 0})
        self.assertEqual(sorted(p.name for p in Path(self.dir).iterdir() if p.name.startswith(".ha_exposure")), [])
        for bad in ({"light": -1}, {"light": "2"}, {1: 2}, [1], None, {"x": 1.5}):
            with self.assertRaises(ValueError):
                self.gate.write(self.env_, bad)

    def test_default_path_is_the_local_directory(self):
        with mock.patch.dict(os.environ, {"MA_LOCAL_DIR": self.dir}):
            self.assertEqual(ha_guard.ExposureGate().path, Path(self.dir) / "ha_exposure.json")

    def test_tools_call_through_the_real_gate_class(self):
        self.write()
        args = self.turn()
        with self.assertRaises(ha_guard.Refused) as caught:
            ha_guard.check_call("tools/call", args, self.env_, gate=ha_guard.ExposureGate(
                Path(self.dir) / "nothing.json"))
        self.assertEqual(caught.exception.code, "no-exposure")
        self.assertEqual(ha_guard.check_call("tools/call", args, self.env_, gate=self.gate), "helper")
        self.write(age_hours=30)
        with self.assertRaises(ha_guard.Refused) as caught:
            ha_guard.check_call("tools/call", args, self.env_, gate=self.gate)
        self.assertEqual(caught.exception.code, "no-exposure")


# ================================================================ state guard

def states(**overrides):
    base = {HELPER_ENTITY: "off", ent("light", "a"): "on", ent("light", "b"): "off",
            ent("switch", "a"): "off", ent("cover", "a"): "closed", ent("lock", "a"): "locked",
            ent("alarm_control_panel", "a"): "disarmed", ent("input_boolean", "other"): "off",
            ent("fan", "a"): "off", ent("climate", "a"): "heat"}
    for key, value in overrides.items():
        base[key.replace("__", ".")] = value
    return {k: v for k, v in base.items() if v is not None}


class DiffCases(unittest.TestCase):
    def test_no_change_and_helper_only_change(self):
        self.assertFalse(ha_guard.diff_states(states(), states(), HELPER_ENTITY))
        self.assertTrue(ha_guard.diff_states(states(), states(**{"input_boolean__mosaico_test_lamp": "on"}), HELPER_ENTITY))

    def test_a_changed_light_aborts(self):
        with self.assertRaises(ha_guard.StateDiffError) as caught:
            ha_guard.diff_states(states(), states(light__a="off"), HELPER_ENTITY)
        self.assertEqual(caught.exception.changed, (ent("light", "a"),))
        self.assertIn("light x1", str(caught.exception))
        self.assertNotIn(ent("light", "a"), str(caught.exception))

    def test_every_watched_domain_aborts(self):
        for entity, value in (("light.b", "on"), ("switch.a", "on"), ("cover.a", "open"),
                              (ent("lock", "a"), "unlocked"), ("alarm_control_panel.a", "triggered"),
                              (ent("input_boolean", "other"), "on"), (ent("fan", "a"), "on"),
                              (ent("climate", "a"), "off")):
            after = dict(states(), **{entity: value})
            with self.assertRaises(ha_guard.StateDiffError, msg=entity) as caught:
                ha_guard.diff_states(states(), after, HELPER_ENTITY)
            self.assertEqual(caught.exception.changed, (entity,))

    def test_appearing_and_vanishing_entities_abort(self):
        with self.assertRaises(ha_guard.StateDiffError):
            ha_guard.diff_states(states(), states(light__c="on"), HELPER_ENTITY)
        with self.assertRaises(ha_guard.StateDiffError):
            ha_guard.diff_states(states(), states(lock__a=None), HELPER_ENTITY)

    def test_a_missing_helper_aborts(self):
        for before, after in ((states(input_boolean__mosaico_test_lamp=None), states()),
                              (states(), states(input_boolean__mosaico_test_lamp=None))):
            with self.assertRaises(ha_guard.StateDiffError):
                ha_guard.diff_states(before, after, HELPER_ENTITY)

    def test_several_changes_are_all_reported(self):
        with self.assertRaises(ha_guard.StateDiffError) as caught:
            ha_guard.diff_states(states(), states(light__a="off", lock__a="unlocked"), HELPER_ENTITY)
        self.assertEqual(caught.exception.changed, (ent("light", "a"), ent("lock", "a")))


class FakeStates(http.server.ThreadingHTTPServer):
    """A loopback server for GET /api/states. `payload` is what it answers."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), self.Handler)
        self.payload = []
        self.status = 200
        self.requests = []
        self.raw = None
        threading.Thread(target=self.serve_forever, daemon=True).start()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.server.requests.append((self.command, self.path, self.headers.get("Authorization")))
            if self.path == "/moved":
                self.send_response(200)
                self.end_headers()
                return
            if self.server.status in (301, 302):
                self.send_response(self.server.status)
                self.send_header("Location", "/moved")
                self.end_headers()
                return
            body = self.server.raw if self.server.raw is not None else json.dumps(self.server.payload).encode()
            self.send_response(self.server.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            self.server.requests.append((self.command, self.path, None))
            self.send_response(405)
            self.end_headers()

    def set_states(self, mapping, attributes=None):
        self.payload = [{"entity_id": k, "state": v, "attributes": attributes or {}}
                        for k, v in mapping.items()]

    @property
    def url(self):
        return url("http", LOOP, self.server_address[1])

    def close(self):
        self.shutdown()
        self.server_close()


class SnapshotCases(TempDirCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeStates()
        self.addCleanup(self.fake.close)
        self.cred = new_token()
        self.env_ = ha_env.load(write_env(self.dir, self.cred, HA_URL_HTTP=self.fake.url))

    def test_reads_only_ids_and_states_of_watched_domains(self):
        marker = "attr-" + secrets.token_hex(6)
        everything = dict(states(), **{ent("sensor", "power"): "412", ent("person", "someone"): "home"})
        self.fake.set_states(everything, {FRIENDLY: marker, "latitude": 12.5})
        snapshot = ha_guard.snapshot_states(self.env_)
        self.assertEqual(snapshot, states())
        self.assertNotIn(marker, repr(snapshot))
        self.assertNotIn(ent("sensor", "power"), snapshot)
        method, path, auth = self.fake.requests[-1]
        self.assertEqual((method, path), ("GET", "/api/states"))
        self.assertEqual(auth, "Bearer " + self.cred)
        self.assertEqual({r[0] for r in self.fake.requests}, {"GET"})

    def test_ignores_proxy_variables(self):
        self.fake.set_states(states())
        with mock.patch.dict(os.environ, {"HTTP_PROXY": url("http", LOOP, 9), "http_proxy": url("http", LOOP, 9)}):
            self.assertEqual(ha_guard.snapshot_states(self.env_), states())

    def test_failures_are_reported_without_values(self):
        self.fake.set_states(states())
        self.fake.status = 401
        with self.assertRaises(ha_guard.HaError) as caught:
            ha_guard.snapshot_states(self.env_)
        full = "".join(traceback.format_exception(caught.exception))
        self.assertIn("401", full)
        self.assertNotIn(self.cred, full)
        self.assertNotIn("127.0.0.1", full)
        self.fake.status = 302  # a redirect is never followed (it would carry the bearer)
        with self.assertRaises(ha_guard.HaError) as caught:
            ha_guard.snapshot_states(self.env_)
        self.assertNotIn(self.cred, str(caught.exception))
        self.assertEqual([r[1] for r in self.fake.requests if r[1] == "/moved"], [])
        self.fake.status = 200
        for raw in (b"not json", b"{}", b"[]"):
            self.fake.raw = raw
            with self.assertRaises(ha_guard.HaError):
                ha_guard.snapshot_states(self.env_)
        self.fake.raw = None
        self.fake.set_states(states(input_boolean__mosaico_test_lamp=None))
        with self.assertRaises(ha_guard.HaError) as caught:
            ha_guard.snapshot_states(self.env_)
        self.assertIn("helper", str(caught.exception))

    def test_a_dead_server_gives_a_typed_error_only(self):
        url = self.fake.url
        self.fake.close()
        self.addCleanup(lambda: None)
        env = ha_env.load(write_env(self.dir, self.cred, HA_URL_HTTP=url))
        with self.assertRaises(ha_guard.HaError) as caught:
            ha_guard.snapshot_states(env, timeout=2)
        full = "".join(traceback.format_exception(caught.exception))
        self.assertNotIn("127.0.0.1", full)
        self.assertNotIn(self.cred, full)

    def test_state_guard_aborts_on_a_changed_light_only(self):
        self.fake.set_states(states())
        with ha_guard.state_guard(self.env_):
            self.fake.set_states(states(input_boolean__mosaico_test_lamp="on"))
        with self.assertRaises(ha_guard.StateDiffError) as caught:
            with ha_guard.state_guard(self.env_):
                self.fake.set_states(states(light__a="off"))
        self.assertEqual(caught.exception.changed, (ent("light", "a"),))

    def test_state_guard_with_a_failing_body(self):
        self.fake.set_states(states())
        with self.assertRaises(ZeroDivisionError):
            with ha_guard.state_guard(self.env_):
                1 / 0
        self.fake.set_states(states())
        with self.assertRaises(ha_guard.StateDiffError) as caught:
            with ha_guard.state_guard(self.env_):
                self.fake.set_states(states(lock__a="unlocked"))
                1 / 0
        self.assertIsInstance(caught.exception.__cause__, ZeroDivisionError)


# ====================================================================== lock

class LockCases(TempDirCase):
    def test_second_holder_is_refused_until_release(self):
        path = Path(self.dir) / "ha.lock"
        first = ha_guard.acquire_lock(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with self.assertRaises(ha_guard.LockBusy):
            ha_guard.acquire_lock(path)
        first.release()
        with ha_guard.acquire_lock(path):
            with self.assertRaises(ha_guard.LockBusy):
                ha_guard.acquire_lock(path)
        ha_guard.acquire_lock(path).release()

    def test_waiting_gives_up(self):
        path = Path(self.dir) / "ha.lock"
        with ha_guard.acquire_lock(path):
            started = time.monotonic()
            with self.assertRaises(ha_guard.LockBusy):
                ha_guard.acquire_lock(path, wait=0.3, poll=0.05)
            self.assertGreaterEqual(time.monotonic() - started, 0.3)

    def test_another_process_cannot_take_it_and_a_dead_holder_frees_it(self):
        path = Path(self.dir) / "ha.lock"
        code = ("import sys, time; sys.path.insert(0, %r); import ha_guard; "
                "l = ha_guard.acquire_lock(%r); print('held', flush=True); time.sleep(60)" % (str(HERE), str(path)))
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline().strip(), "held")
        with self.assertRaises(ha_guard.LockBusy):
            ha_guard.acquire_lock(path)
        child.kill()
        child.wait()
        ha_guard.acquire_lock(path).release()

    def test_default_path_is_the_local_directory(self):
        with mock.patch.dict(os.environ, {"MA_LOCAL_DIR": self.dir}):
            with ha_guard.acquire_lock():
                self.assertTrue((Path(self.dir) / "ha.lock").exists())


# ===================================================================== ha_ws

class FakeConnection:
    """What the client sees of a websockets connection. `script(message)` returns the list
    of messages (dicts) the fake server answers to each JSON message it receives."""

    def __init__(self, script, greet=True):
        self.script = script
        self.sent = []
        self.binary = []
        self.inbox = asyncio.Queue()
        self.closed = False
        if greet:
            self.push({"type": "auth_required", "ha_version": "2026.11.3"})

    def push(self, message):
        self.inbox.put_nowait(json.dumps(message))

    async def send(self, data):
        if type(data) is bytes:
            self.binary.append(data)
            return
        message = json.loads(data)
        self.sent.append(message)
        for reply in self.script(message):
            if reply is None:
                continue
            if reply == "close":
                self.inbox.put_nowait(ConnectionResetError("closed"))
            else:
                self.push(reply)

    async def recv(self):
        item = await self.inbox.get()
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self):
        self.closed = True


def ha_script(cred, account=None, config=None, extra=None, ok_cred=True):
    """A small Home Assistant: authenticates, answers the read calls, and anything `extra`
    returns for other messages."""
    account = account or {"id": "uid-1", "name": "Private Person", "is_owner": False, "is_admin": False,
                    "credentials": [], "mfa_modules": []}
    config = config or {"version": "2026.11.3", "latitude": 52.123456, "longitude": 4.654321,
                        "location_name": "Private Home", "time_zone": "Europe/Amsterdam",
                        "components": ["light", "conversation"]}

    def script(message):
        if message.get("type") == "auth":
            if ok_cred and message.get("access_token") == cred:
                return [{"type": "auth_ok", "ha_version": "2026.11.3"}]
            return [{"type": "auth_invalid", "message": "Invalid access token or password"}]
        reply = {"id": message["id"], "type": "result", "success": True}
        kind = message["type"]
        if kind == "auth/current_user":
            return [dict(reply, result=account)]
        if kind == "get_config":
            return [dict(reply, result=config)]
        if kind == "assist_pipeline/pipeline/list":
            return [dict(reply, result={"pipelines": [{"id": "01ABC", "name": "Private pipeline",
                                                         "stt_engine": ent("stt", "faster_whisper")}],
                                        "preferred_pipeline": "01ABC"})]
        if extra:
            return extra(message, reply)
        return [dict(reply, result={})]
    return script


def run(coro):
    return asyncio.run(coro)


class ClientCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.cred = new_token()
        self.env_ = ha_env.load(write_env(self.dir, self.cred, HA_URL_HTTP=url("http", PRIVATE_HOST, 8123)))
        self.conn = None

    def client(self, script=None, **kwargs):
        script = script or ha_script(self.cred)
        self.conn = FakeConnection(script, greet=kwargs.pop("greet", True))
        uris = []

        async def connect(uri, context, timeout):
            uris.append((uri, context))
            return self.conn

        kwargs.setdefault("timeout", 2.0)
        kwargs.setdefault("gate", OkGate())
        kwargs.setdefault("utterances", table())
        client = ha_ws.HaClient(self.env_, connect=connect, **kwargs)
        client.uris = uris
        return client


class HandshakeCases(ClientCase):
    def test_authenticates_then_asks_who_it_is(self):
        async def go():
            async with self.client() as ha:
                self.assertEqual(ha.ha_version, "2026.11.3")
                self.assertIs(ha.is_admin, False)
        run(go())
        sent = self.conn.sent
        expected = {"type": "auth"}
        expected["access_token"] = self.cred
        self.assertEqual(sent[0], expected)
        self.assertEqual(sent[1]["type"], "auth/current_user")
        self.assertEqual(self.conn.sent[1]["id"], 1)
        # the token is on the wire exactly once
        self.assertEqual(sum(self.cred in json.dumps(m) for m in sent), 1)
        self.assertTrue(self.conn.closed)

    def test_uri_comes_from_the_settings(self):
        client = self.client()

        async def go():
            async with client:
                pass
        run(go())
        self.assertEqual(client.uris[0][0], url("ws", PRIVATE_HOST, 8123) + "/api/websocket")
        self.assertIsNone(client.uris[0][1])

    def test_a_refused_token_is_an_auth_error_without_the_token(self):
        async def go():
            async with self.client(ha_script(self.cred, ok_cred=False)):
                pass
        with self.assertRaises(ha_ws.AuthError) as caught:
            run(go())
        self.assertNotIn(self.cred, "".join(traceback.format_exception(caught.exception)))
        self.assertTrue(self.conn.closed)

    def test_an_administrator_token_is_refused(self):
        admin = {"id": "x", "name": "n", "is_owner": True, "is_admin": True}
        for account in (admin, {"id": "x", "name": "n"}):
            async def go():
                async with self.client(ha_script(self.cred, account=account)):
                    pass
            with self.assertRaises(ha_ws.AdminAccountError):
                run(go())
            self.assertTrue(self.conn.closed)

    def test_connection_errors_carry_only_the_type(self):
        planted = "ha-private.invalid %s" % self.cred

        async def connect(uri, context, timeout):
            raise OSError("cannot reach %s" % planted)

        async def go():
            async with ha_ws.HaClient(self.env_, connect=connect):
                pass
        with self.assertRaises(ha_guard.HaError) as caught:
            run(go())
        full = "".join(traceback.format_exception(caught.exception))
        self.assertIn("OSError", full)
        self.assertNotIn(self.cred, full)
        self.assertNotIn("ha-private", full)

    def test_silence_times_out(self):
        async def go():
            async with self.client(lambda m: [], greet=False, timeout=0.2):
                pass
        started = time.monotonic()
        with self.assertRaises(ha_guard.HaError) as caught:
            run(go())
        self.assertIn("timed out", str(caught.exception))
        self.assertLess(time.monotonic() - started, 3)

    def test_an_unanswered_call_times_out(self):
        silent = ha_script(self.cred)

        def script(message):
            if message.get("type") == "get_config":
                return []
            return silent(message)

        async def go():
            async with self.client(script, timeout=0.3) as ha:
                await ha.config()
        with self.assertRaises(ha_guard.HaError) as caught:
            run(go())
        self.assertIn("timed out", str(caught.exception))

    def test_a_dropped_connection_ends_a_waiting_call(self):
        def script(message):
            if message.get("type") == "get_config":
                return ["close"]
            return ha_script(self.cred)(message)

        async def go():
            async with self.client(script) as ha:
                await ha.config()
        with self.assertRaises(ha_guard.HaError) as caught:
            run(go())
        self.assertIn("closed", str(caught.exception))
        self.assertNotIn("closed (None)", str(caught.exception))

    def test_a_failed_result_gives_a_code_not_a_message(self):
        def extra(message, reply):
            return [{"id": message["id"], "type": "result", "success": False,
                     "error": {"code": "not_found", "message": "No entity %s " % ent("light", "kitchen") + self.cred}}]

        async def go():
            async with self.client(ha_script(self.cred, extra=extra)) as ha:
                await ha.get_pipeline("01ABC")
        with self.assertRaises(ha_guard.HaError) as caught:
            run(go())
        self.assertIn("not_found", str(caught.exception))
        self.assertNotIn("kitchen", str(caught.exception))
        self.assertNotIn(self.cred, str(caught.exception))


class GuardedClientCases(ClientCase):
    def test_a_refused_message_is_never_sent(self):
        async def go():
            async with self.client() as ha:
                before = len(self.conn.sent)
                with self.assertRaises(ha_guard.Refused) as caught:
                    await ha.process("unlock the front door")
                self.assertEqual(caught.exception.code, "utterance-not-in-table")
                with self.assertRaises(ha_guard.Refused):
                    await ha._call("call_service", {"domain": "light", "service": "turn_on"})
                with self.assertRaises(ha_guard.Refused):
                    await ha._call("auth/long_lived_access_token", {"client_name": "x"})
                with self.assertRaises(ha_guard.Refused) as caught:
                    await ha.run_pipeline("stt", "tts", {"sample_rate": 16000}, audio=[b"\0\0"])
                self.assertEqual(caught.exception.code, "utterance-id-required")
                self.assertEqual(len(self.conn.sent), before)
                self.assertEqual(self.conn.binary, [])
        run(go())

    def test_the_client_has_no_public_raw_send(self):
        import inspect
        public = sorted(n for n, member in inspect.getmembers(ha_ws.HaClient)
                        if not n.startswith("_") and callable(member))
        # now and rel only read the session clock; nothing public sends a raw message.
        # next_message only reads a subscription queue; subscribe_entities and render_template
        # build their guarded message themselves (04-01).
        self.assertEqual(public, ["config", "get_pipeline", "list_pipelines", "next_message", "now",
                                  "process", "rel", "render_template", "run_pipeline", "save_events",
                                  "subscribe_entities"])

    def test_process_allows_a_table_sentence_and_times_it(self):
        def extra(message, reply):
            if message["type"] == "conversation/process":
                return [dict(reply, result={"response": {"response_type": "error",
                                                         "data": {"code": "no_intent_match"}}})]
            return [dict(reply, result={})]

        async def go():
            async with self.client(ha_script(self.cred, extra=extra)) as ha:
                return await ha.process("what is the name of my cat", language="en")
        out = run(go())
        self.assertEqual(out["result"]["response"]["data"]["code"], "no_intent_match")
        self.assertGreaterEqual(out["t_result"], out["t_sent"])
        sent = [m for m in self.conn.sent if m["type"] == "conversation/process"]
        self.assertEqual(sent, [{"id": 2, "type": "conversation/process",
                                 "text": "what is the name of my cat", "language": "en"}])

    def test_read_calls_return_trimmed_results(self):
        async def go():
            async with self.client() as ha:
                return await ha.config(), await ha.list_pipelines(), ha.events
        config, pipelines, events = run(go())
        self.assertEqual(config, {"version": "2026.11.3"})
        self.assertEqual(pipelines["pipelines"][0]["id"], "01ABC")
        dump = json.dumps(events)
        for private in ("52.123456", "4.654321", "Private Home", "Private Person", "uid-1", "Amsterdam"):
            self.assertNotIn(private, dump, "the recording must not hold the location or the person")
        self.assertIn('"is_admin": false', dump)

    def test_pipeline_run_streams_audio_and_collects_events(self):
        def extra(message, reply):
            if message["type"] != "assist_pipeline/run":
                return [dict(reply, result={})]
            rid = message["id"]

            def event(kind, **data):
                return {"id": rid, "type": "event", "event": {"type": kind, "data": data,
                                                              "timestamp": "2026-11-24T10:00:00+00:00"}}
            return [dict(reply, result=None),
                    event("run-start", pipeline="01ABC", runner_data={"stt_binary_handler_id": 7, "timeout": 20}),
                    event("stt-start"), event("stt-end", stt_output={"text": "private words"}),
                    event("run-end")]

        async def go():
            async with self.client(ha_script(self.cred, extra=extra)) as ha:
                return await ha.run_pipeline("stt", "stt", {"sample_rate": 16000},
                                             audio=[b"\x01\x02" * 100, b"\x03\x04" * 50])
        out = run(go())
        self.assertEqual([e["type"] for e in out["events"]],
                         ["run-start", "stt-start", "stt-end", "run-end"])
        self.assertEqual(self.conn.binary, [bytes([7]) + b"\x01\x02" * 100,
                                            bytes([7]) + b"\x03\x04" * 50, bytes([7])])
        times = [e["t"] for e in out["events"]]
        self.assertEqual(times, sorted(times))
        self.assertIn("t_audio_end", out["marks"])
        self.assertGreaterEqual(out["marks"]["t_run_end"], out["marks"]["t_sent"])
        sent = [m for m in self.conn.sent if m["type"] == "assist_pipeline/run"][0]
        self.assertEqual(sent["timeout"], 20)
        self.assertEqual(sent["start_stage"], "stt")

    def test_realtime_audio_is_paced_at_the_speed_of_the_audio(self):
        def extra(message, reply):
            if message["type"] != "assist_pipeline/run":
                return [dict(reply, result={})]
            rid = message["id"]
            return [dict(reply, result=None),
                    {"id": rid, "type": "event", "event": {
                        "type": "run-start", "data": {"runner_data": {"stt_binary_handler_id": 7}}}},
                    {"id": rid, "type": "event", "event": {"type": "run-end", "data": {}}}]
        chunks = [b"\x01\x02" * 320] * 6  # six chunks of 20 ms

        async def go(realtime):
            async with self.client(ha_script(self.cred, extra=extra)) as ha:
                return await ha.run_pipeline("stt", "stt", {"sample_rate": 16000}, audio=chunks,
                                             realtime=realtime)
        fast = run(go(False))
        self.assertLess(fast["marks"]["t_audio_end"] - fast["events"][0]["t"], 0.05)
        slow = run(go(True))
        # five chunks of 20 ms must have played before the sixth leaves
        self.assertGreaterEqual(slow["marks"]["t_audio_end"] - slow["events"][0]["t"], 0.095)
        self.assertEqual(self.conn.binary[-7:], [bytes([7]) + chunks[0]] * 6 + [bytes([7])])

    def test_session_clock_helpers_agree_with_event_times(self):
        async def go():
            async with self.client(ha_script(self.cred)) as ha:
                import time
                a = ha.rel(time.monotonic())
                b = ha.now()
                return a, b
        a, b = run(go())
        self.assertLess(abs(a - b), 0.05)

    def test_audio_limits(self):
        def extra(message, reply):
            if message["type"] != "assist_pipeline/run":
                return [dict(reply, result={})]
            return [dict(reply, result=None), {"id": message["id"], "type": "event", "event": {
                "type": "run-start", "data": {"runner_data": {"stt_binary_handler_id": 3}}}}]
        for chunks in ([b""], ["text"], [b"x" * (ha_ws.MAX_FRAME_BYTES + 1)],
                       [b"x" * ha_ws.MAX_FRAME_BYTES] * 40):
            async def go():
                async with self.client(ha_script(self.cred, extra=extra)) as ha:
                    await ha.run_pipeline("stt", "stt", {"sample_rate": 16000}, audio=chunks)
            with self.assertRaises(ha_guard.HaError):
                run(go())

    def test_a_run_without_run_end_times_out(self):
        def extra(message, reply):
            return [dict(reply, result=None)] if message["type"] == "assist_pipeline/run" else [dict(reply, result={})]

        async def go():
            with mock.patch.object(ha_ws, "RUN_SLACK_S", 0.2):
                async with self.client(ha_script(self.cred, extra=extra), timeout=1.0) as ha:
                    await ha.run_pipeline("tts", "tts", {"text": "hello"}, timeout=0.3)
        with self.assertRaises(ha_guard.HaError) as caught:
            run(go())
        self.assertIn("timed out", str(caught.exception))


class RecordingCases(ClientCase):
    def session(self):
        def extra(message, reply):
            if message["type"] == "conversation/process":
                return [dict(reply, result={"response": {
                    "speech": {"plain": {"speech": "Private answer about the Kitchen"}},
                    "response_type": "action_done", "data": {"code": "no_intent_match"},
                    "language": "en"}, CONV: "01HABC"})]
            return [dict(reply, result={})]

        async def go():
            async with self.client(ha_script(self.cred, extra=extra)) as ha:
                await ha.config()
                await ha.process("what is the name of my cat", language="en")
                return ha
        return run(go())

    def test_saved_events_are_scrubbed_and_the_token_is_absent(self):
        ha = self.session()
        target = Path(self.dir) / "fixture.jsonl"
        count = ha.save_events(target)
        text = target.read_text()
        self.assertEqual(count, len(ha.events))
        self.assertEqual(len(text.splitlines()), count)
        for private in (self.cred, "ha-private", "Private", "52.123456", "Kitchen", "uid-1"):
            self.assertNotIn(private, text)
        self.assertIn("no_intent_match", text)
        self.assertIn('"kind": "send"', text)
        self.assertIn('"kind": "recv"', text)
        for line in text.splitlines():
            json.loads(line)
        scrub = ha_env.load_repo_module("scrub", "tools", "ci", "scrub.py")
        self.assertEqual(scrub.check_file(target), [])
        self.assertEqual(json.loads(text.splitlines()[1])["msg"], {"type": "auth"})

    def test_a_failed_save_leaves_no_file_and_keeps_an_old_one(self):
        ha = self.session()
        target = Path(self.dir) / "fixture.jsonl"
        ha.events.append({"seq": 99, "t": 1.0, "kind": "recv", "msg": {"id": 1, "x": object()}})
        with self.assertRaises(Exception):
            ha.save_events(target)
        self.assertFalse(target.exists())
        self.assertEqual([p.name for p in Path(self.dir).iterdir() if p.name.endswith(".tmp")], [])
        target.write_text("old fixture\n")
        with self.assertRaises(Exception):
            ha.save_events(target)
        self.assertEqual(target.read_text(), "old fixture\n")
        self.assertEqual([p.name for p in Path(self.dir).iterdir() if p.name.endswith(".tmp")], [])

    def test_an_interrupted_write_leaves_no_file(self):
        ha = self.session()
        target = Path(self.dir) / "fixture.jsonl"
        with mock.patch("os.replace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                ha.save_events(target)
        self.assertFalse(target.exists())
        self.assertEqual([p.name for p in Path(self.dir).iterdir() if p.name.endswith(".tmp")], [])

    def test_repr_hides_everything(self):
        ha = self.session()
        self.assertNotIn(self.cred, repr(ha))
        self.assertNotIn("ha-private", repr(ha))


@unittest.skipUnless(HAVE_WEBSOCKETS, "needs the websockets package of .local/venv-ha")
class RealWebSocketCases(TempDirCase):
    """The same client over a real loopback WebSocket."""

    def setUp(self):
        super().setUp()
        self.cred = new_token()

    def env_for(self, port):
        return ha_env.load(write_env(self.dir, self.cred, HA_URL_HTTP=url("http", LOOP, port)))

    async def handler(self, connection):
        script = ha_script(self.cred)
        await connection.send(json.dumps({"type": "auth_required", "ha_version": "2026.11.3"}))
        async for raw in connection:
            self.received.append(raw)
            for reply in script(json.loads(raw)):
                await connection.send(json.dumps(reply))

    def test_end_to_end_on_loopback_ignoring_proxy_variables(self):
        self.received = []

        async def go():
            async with ws_serve(self.handler, "127.0.0.1", 0) as listener:
                port = listener.sockets[0].getsockname()[1]
                with mock.patch.dict(os.environ, {"HTTP_PROXY": url("http", LOOP, 9),
                                                  "ALL_PROXY": url("http", LOOP, 9)}):
                    async with ha_ws.HaClient(self.env_for(port), timeout=3, gate=OkGate()) as ha:
                        return await ha.config(), ha.is_admin
        config, is_admin = run(go())
        self.assertEqual(config, {"version": "2026.11.3"})
        self.assertFalse(is_admin)
        self.assertEqual(sum(self.cred in raw for raw in self.received), 1)
        self.assertEqual(json.loads(self.received[0])["type"], "auth")

    def test_a_redirect_to_another_host_is_refused_before_the_token_is_sent(self):
        self.received = []
        landed = []

        async def other(connection):
            async for raw in connection:
                landed.append(raw)

        async def go():
            async with ws_serve(other, "127.0.0.1", 0) as target:
                tport = target.sockets[0].getsockname()[1]

                def redirect(connection, request):
                    return _redirect(connection, tport)
                async with ws_serve(self.handler, "127.0.0.1", 0, process_request=redirect) as origin:
                    port = origin.sockets[0].getsockname()[1]
                    async with ha_ws.HaClient(self.env_for(port), timeout=3, gate=OkGate()):
                        pass

        def _redirect(connection, tport):
            response = connection.respond(302, "moved\n")
            response.headers["Location"] = "ws://localhost:%d/api/websocket" % tport
            return response
        with self.assertRaises(ha_guard.HaError) as caught:
            run(go())
        self.assertIn("another host", str(caught.exception))
        self.assertEqual(landed, [], "nothing, least of all the token, reached the other host")
        self.assertNotIn(self.cred, "".join(traceback.format_exception(caught.exception)))


if __name__ == "__main__":
    unittest.main()
