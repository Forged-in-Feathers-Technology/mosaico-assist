#!/usr/bin/env python3
"""Tests for mcp_control (plan 01-26, D-06, D-08, T-01-60, T-01-61).

    python3 -m unittest discover -s spikes/04-mcp/scripts -p 'test_mcp_control.py'

Standard library only; the client-path cases need the `mcp` package of .local/venv-ha and are
skipped without it. Nothing here talks to a Home Assistant: a fake MCP server listens on
127.0.0.1 and counts the requests it receives, so "refused before the network" is measured, not
assumed. Every token is built at run time from random bytes.
"""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "common"))
import ha_env  # noqa: E402
import ha_guard  # noqa: E402
import mcp_control  # noqa: E402

try:
    import httpx2  # noqa: F401
    import mcp  # noqa: F401
    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False

LOOP = "127.0.0.1"
HELPER_ENTITY = "input_boolean." + "mosaico_test_lamp"
HELPER_NAME = "mosaico test lamp"


class FakeServer:
    """A loopback MCP endpoint. `received` lists (method, path, body) of every request."""

    def __init__(self, reply_json=True):
        self.received = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _reply(self, status, body=b"", mime="application/json", extra=()):
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                for key, value in extra:
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.received.append(("GET", self.path, b""))
                self._reply(405, b"", "text/plain", (("Allow", "OPTIONS, POST"),))

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                outer.received.append(("POST", self.path, raw))
                if self.path != "/api/mcp/assist":
                    self._reply(403, b'{"message":"forbidden"}')
                    return
                message = json.loads(raw)
                method = message.get("method")
                if "id" not in message:
                    self._reply(202)
                    return
                if method == "initialize":
                    result = {"protocolVersion": message["params"]["protocolVersion"],
                              "capabilities": {"tools": {}},
                              "serverInfo": {"name": "fake", "version": "0"}}
                elif method == "tools/list":
                    result = {"tools": [{"name": "intent__HassTurnOn", "inputSchema": {"type": "object"}},
                                        {"name": "intent__HassTurnOff", "inputSchema": {"type": "object"}}]}
                else:
                    self._reply(200, json.dumps({"jsonrpc": "2.0", "id": message["id"],
                                                 "error": {"code": -32601, "message": "no"}}).encode())
                    return
                payload = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
                if reply_json:
                    self._reply(200, payload.encode())
                else:
                    self._reply(200, ("event: message\ndata: %s\n\n" % payload).encode(),
                                "text/event-stream")

        self.httpd = ThreadingHTTPServer((LOOP, 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def new_token():
    """A fake token, different on every run, with no credential shape in the source."""
    return "tk" + secrets.token_urlsafe(36)


def make_env(port):
    return ha_env.HaEnv(new_token(), "http://%s:%d" % (LOOP, port), None, None, HELPER_ENTITY,
                        HELPER_NAME, None)


def make_gate(env, directory):
    gate = ha_guard.ExposureGate(path=Path(directory) / "ha_exposure.json")
    gate.write(env, {})
    return gate


class RawPath(unittest.TestCase):
    def test_handshake_statuses_and_json(self):
        with FakeServer() as fake:
            env = make_env(fake.port)
            init = mcp_control.raw_jsonrpc(env, "http", mcp_control.ASSIST_PATH,
                                           mcp_control.initialize_message(1))
            note = mcp_control.raw_jsonrpc(env, "http", mcp_control.ASSIST_PATH,
                                           mcp_control.notification_message("notifications/initialized"))
            listed = mcp_control.raw_jsonrpc(env, "http", mcp_control.ASSIST_PATH,
                                             mcp_control.request_message("tools/list", 2))
        self.assertEqual(init["status"], 200)
        self.assertEqual(mcp_control.result_of(init)["protocolVersion"], mcp_control.PROTOCOL_VERSION)
        self.assertEqual(note["status"], 202)
        self.assertEqual(sorted(mcp_control.tool_names(listed)), ["intent__HassTurnOff", "intent__HassTurnOn"])

    def test_sse_answer_is_parsed(self):
        with FakeServer(reply_json=False) as fake:
            env = make_env(fake.port)
            listed = mcp_control.raw_jsonrpc(env, "http", mcp_control.ASSIST_PATH,
                                             mcp_control.request_message("tools/list", 2))
        self.assertTrue(listed["sse"])
        self.assertEqual(len(mcp_control.tool_names(listed)), 2)

    def test_admin_route_and_get_statuses_are_answers(self):
        with FakeServer() as fake:
            env = make_env(fake.port)
            admin = mcp_control.raw_jsonrpc(env, "http", mcp_control.ADMIN_PATH,
                                            mcp_control.initialize_message(1))
            got = mcp_control.plain_get(env, "http", mcp_control.ASSIST_PATH)
            with self.assertRaises(ha_guard.Refused):
                mcp_control.plain_get(env, "http", "/api/states")
        self.assertEqual(admin["status"], 403)
        self.assertEqual(got["status"], 405)
        self.assertEqual(got["allow"], "OPTIONS, POST")

    def test_bearer_is_sent_and_never_recorded(self):
        with FakeServer() as fake:
            env = make_env(fake.port)
            answer = mcp_control.raw_jsonrpc(env, "http", mcp_control.ASSIST_PATH,
                                             mcp_control.request_message("tools/list", 2))
            record = mcp_control.step_record("raw-http", "tools_list", "http", {}, answer)
        self.assertNotIn(env.bearer(), json.dumps(record))

    def test_helper_call_refused_without_exposure_record_before_network(self):
        with FakeServer() as fake, tempfile.TemporaryDirectory() as tmp:
            env = make_env(fake.port)
            gate = ha_guard.ExposureGate(path=Path(tmp) / "none.json")
            with self.assertRaises(ha_guard.Refused) as ctx:
                mcp_control.raw_jsonrpc(env, "http", mcp_control.ASSIST_PATH,
                                        mcp_control.helper_call_message(env, mcp_control.TOOL_ON, 5), gate=gate)
            self.assertEqual(ctx.exception.code, "no-exposure")
            self.assertEqual(fake.received, [])

    def test_helper_call_allowed_with_exposure_record(self):
        with FakeServer() as fake, tempfile.TemporaryDirectory() as tmp:
            env = make_env(fake.port)
            gate = make_gate(env, tmp)
            answer = mcp_control.raw_jsonrpc(env, "http", mcp_control.ASSIST_PATH,
                                             mcp_control.helper_call_message(env, mcp_control.TOOL_ON, 5),
                                             gate=gate)
            self.assertEqual(answer["status"], 200)
            self.assertEqual(len(fake.received), 1)


class Refusals(unittest.TestCase):
    """The guard refuses every other tool call, on both paths, before any request is sent."""

    def test_forbidden_calls_are_refused_with_codes_and_nothing_is_sent(self):
        with FakeServer() as fake, tempfile.TemporaryDirectory() as tmp:
            env = make_env(fake.port)
            gate = make_gate(env, tmp)  # the record exists: the refusal must be about the call
            got = dict(mcp_control.refusals(env, gate=gate))
            self.assertEqual(fake.received, [])
        for path in ("raw", "client"):
            self.assertEqual(got[path + ":live-context"], "tool-not-allowed")
            self.assertEqual(got[path + ":live-context-listed"], "tool-not-allowed")
            self.assertEqual(got[path + ":bare-name"], "tool-not-allowed")
            self.assertEqual(got[path + ":other-owner"], "tool-not-allowed")
            self.assertEqual(got[path + ":lookalike"], "tool-not-allowed")
            self.assertEqual(got[path + ":other-tool"], "tool-not-allowed")
            self.assertEqual(got[path + ":other-name"], "name-mismatch")
            self.assertEqual(got[path + ":other-domain"], "domain-mismatch")
            self.assertEqual(got[path + ":extra-args"], "extra-args")
            self.assertEqual(got[path + ":other-method"], "method-not-allowed")

    def test_batches_and_notifications_with_ids_are_refused(self):
        with FakeServer() as fake:
            env = make_env(fake.port)
            with self.assertRaises(ha_guard.Refused):
                mcp_control.raw_jsonrpc(env, "http", mcp_control.ASSIST_PATH, [mcp_control.initialize_message(1)])
            bad = mcp_control.notification_message("notifications/initialized")
            bad["id"] = 9
            with self.assertRaises(ha_guard.Refused):
                mcp_control.raw_jsonrpc(env, "http", mcp_control.ASSIST_PATH, bad)
            self.assertEqual(fake.received, [])


class ListedCalls(unittest.TestCase):
    def test_listed_calls_without_exposure_record_refuse_before_any_request(self):
        with FakeServer() as fake, tempfile.TemporaryDirectory() as tmp:
            env = make_env(fake.port)
            gate = ha_guard.ExposureGate(path=Path(tmp) / "none.json")
            with self.assertRaises(ha_guard.Refused) as ctx:
                mcp_control.listed_calls(env, gate=gate, directory=tmp)
            self.assertEqual(ctx.exception.code, "no-exposure")
            self.assertEqual(fake.received, [])


class Names(unittest.TestCase):
    def test_only_known_tool_names_are_printed(self):
        known, others = mcp_control.split_names(
            ["HassTurnOn", "GetLiveContext", "a_script_named_after_a_room", "HassTurnOff",
             "intent__HassTurnOn", "media_player__HassSetVolume", "kitchen_radio__HassSetVolume",
             "intent__a_script_named_after_a_room"])
        self.assertEqual(known, ["GetLiveContext", "HassTurnOff", "HassTurnOn",
                                 "intent__HassTurnOn", "media_player__HassSetVolume"])
        self.assertEqual(others, 3)

    def test_listed_helper_tools_find_plain_and_prefixed_names(self):
        self.assertEqual(mcp_control.listed_helper_tools(
            ["light__HassLightSet", "intent__HassTurnOff", "intent__HassTurnOn"]),
            ("intent__HassTurnOn", "intent__HassTurnOff"))
        self.assertEqual(mcp_control.listed_helper_tools(["HassTurnOn", "HassTurnOff"]),
                         ("HassTurnOn", "HassTurnOff"))
        self.assertEqual(mcp_control.listed_helper_tools(["x__HassTurnOnX"]), (None, None))

    def test_the_guard_allows_exactly_the_listed_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = make_env(1)
            gate = make_gate(env, tmp)
            self.assertEqual(mcp_control.guard_decision(env, mcp_control.TOOL_ON, gate), "allowed")
            self.assertEqual(mcp_control.guard_decision(env, mcp_control.TOOL_OFF, gate), "allowed")
            for tool in (mcp_control.BARE_ON, mcp_control.BARE_OFF, mcp_control.TOOL_ON + " ",
                         mcp_control.TOOL_ON + "X", "homeassistant__HassTurn" + "On",
                         "light__HassTurn" + "Off"):
                self.assertEqual(mcp_control.guard_decision(env, tool, gate),
                                 "refused:tool-not-allowed", tool)


@unittest.skipUnless(HAVE_MCP, "the mcp package is not installed (use .local/venv-ha)")
class ClientPath(unittest.TestCase):
    def test_handshake_goes_through_the_guard_hook(self):
        with FakeServer() as fake:
            env = make_env(fake.port)
            outcome = asyncio.run(mcp_control.handshake(env, "http", timeout=10))
        self.assertEqual(sorted(outcome["tools"]), ["intent__HassTurnOff", "intent__HassTurnOn"])
        self.assertEqual(outcome["protocol_version"], mcp_control.PROTOCOL_VERSION)
        methods = [(m, o) for m, o in outcome["requests"]]
        self.assertTrue(all(o == "sent" for _m, o in methods))
        self.assertIn(("POST", "sent"), methods)
        # nothing but POSTs of allowed messages (and the optional event-stream GET) went out
        for method, path, raw in fake.received:
            self.assertIn(method, ("POST", "GET"))
            if method == "POST":
                ha_guard.check_jsonrpc(raw.decode(), env)

    def test_hook_refuses_a_forbidden_tool_call_and_other_methods(self):
        class Req:
            def __init__(self, method, url, content=b""):
                self.method, self.url, self.content = method, url, content

        with FakeServer() as fake:
            env = make_env(fake.port)
            log = []
            hook = mcp_control.make_guard_hook(env, "http", log=log)
            url = mcp_control.endpoint_url(env, "http")
            forbidden = json.dumps(mcp_control.request_message(
                "tools/call", 1, {"name": "GetLiveContext", "arguments": {}})).encode()
            for request in (Req("POST", url, forbidden), Req("DELETE", url),
                            Req("POST", url.replace("/assist", ""), b"{}")):
                with self.assertRaises(ha_guard.Refused):
                    asyncio.run(hook(request))
            self.assertEqual([o for _m, o in log if o == "sent"], [])
            self.assertEqual(fake.received, [])


class Decorate(unittest.TestCase):
    def test_kind_and_tool_summary(self):
        record = {"kind": "tools_call_HassTurnOn", "response": {"body": {"result": {"tools": [
            {"name": "intent__HassTurnOn"}, {"name": "kitchen_radio__HassSetVolume"},
            {"name": "GetDateTime"}]}}}}
        out = mcp_control.decorate(record)
        self.assertEqual(out["kind"], "tools_call_on")
        self.assertEqual(out["tools_total"], 3)
        self.assertEqual(out["tools_other"], 1)
        self.assertEqual(out["tools"], [{"name": "GetDateTime"},
                                        {"domain": "intent", "name": "HassTurnOn"}])
        self.assertEqual(mcp_control.decorate(out), out)  # idempotent


class Fixtures(unittest.TestCase):
    def test_a_fixture_holds_neither_token_nor_host(self):
        with FakeServer() as fake, tempfile.TemporaryDirectory() as tmp:
            env = make_env(fake.port)
            answer = mcp_control.raw_jsonrpc(env, "http", mcp_control.ASSIST_PATH,
                                             mcp_control.request_message("tools/list", 2))
            record = mcp_control.step_record("raw-http", "tools_list", "http",
                                             mcp_control.request_message("tools/list", 2), answer)
            path = Path(tmp) / "raw-http-tools_list.json"
            mcp_control.write_fixture(path, record, env.helper_entity, mcp_control.deny_values(env))
            text = path.read_text()
        self.assertNotIn(env.bearer(), text)
        self.assertNotIn(LOOP, text)
        self.assertNotIn("fake", text)


if __name__ == "__main__":
    unittest.main()
