#!/usr/bin/env python3
"""Host test for components/ma_ha_link/ma_ha_test_core.c (CFG-02, CFG-03, D-13, D-17).

The pure Test-connection step machine is compiled with the host C compiler against a byte-for-byte
copy of the locked cJSON (tools/ci/ma_host/cjson, host tests only) and the real ma_ha_proto
sources, and driven by tools/ci/ma_ha_link_host/harness.c one input per line. The device glue
(sockets, task, TLS) needs the board and is covered by the pinned build, not here. No socket is
opened.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
CJSON = HERE / "ma_host" / "cjson"
HARNESS = HERE / "ma_ha_link_host" / "harness.c"
PROTO = ROOT / "components" / "ma_ha_proto"
LINK = ROOT / "components" / "ma_ha_link"
SOURCES = [LINK / "ma_ha_test_core.c", PROTO / "ma_ha_msg.c", PROTO / "ma_ha_util.c"]

# A token-shaped marker built at run time: the secret gate reads source files.
MARKER = "eyJ" + "PLANTED" + "x" * 20


def compile_harness(out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    tmp = Path(out).parent
    cjson_obj = tmp / "cJSON.o"
    done = subprocess.run([cc, "-std=gnu11", "-O1", "-w", "-I", str(CJSON), "-c", str(CJSON / "cJSON.c"),
                           "-o", str(cjson_obj)], capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("cJSON compile failed:\n%s%s" % (done.stdout, done.stderr))
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
           "-I", str(CJSON), "-I", str(LINK / "include"), "-I", str(PROTO / "include"),
           *map(str, SOURCES), str(HARNESS), str(cjson_obj), "-lm", "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_ha_link_host"
        compile_harness(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_bin(self, *args, stdin=b""):
        done = subprocess.run([str(self.binary), *map(str, args)], input=stdin, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode("utf-8")

    def script(self, lines, token=MARKER):
        """Run one machine script; returns (rows, raw stdout). Each row is a dict of its fields."""
        raw = self.run_bin("run", token, stdin=("\n".join(lines) + "\n").encode("utf-8"))
        rows = []
        for line in raw.splitlines():
            row = {}
            for kv in line.split("\t"):
                k, _, v = kv.partition("=")
                row[k] = v
            rows.append(row)
        self.assertEqual(len(rows), len(lines), raw)
        return rows, raw


def ws(obj, now=100):
    return "ws %d %s" % (now, obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False))


def entry(ident, name):
    return {"id": ident, "name": name, "language": "en", "conversation_engine": "conversation.home_assistant",
            "conversation_language": "en", "stt_engine": "stt.x", "tts_engine": "tts.x"}


def list_result(entries, preferred="p1", ident=2):
    return {"id": ident, "type": "result", "success": True,
            "result": {"pipelines": entries, "preferred_pipeline": preferred}}


def user_result(admin, ident=1):
    return {"id": ident, "type": "result", "success": True,
            "result": {"id": "u1", "name": "Voice", "is_owner": False, "is_admin": admin}}


def agents_result(agents, ident=3):
    return {"id": ident, "type": "result", "success": True,
            "result": {"agents": [{"id": a, "name": n, "supported_languages": "*"} for a, n in agents]}}


AGENTS = agents_result([("conversation.home_assistant", "Home Assistant"), ("conversation.claude", "Claude"),
                        ("conversation.openai", "ChatGPT")])
AUTH_REQUIRED = {"type": "auth_required", "ha_version": "2026.11.3"}
AUTH_OK = {"type": "auth_ok", "ha_version": "2026.11.3"}
GOOD_LIST = list_result([entry("p1", "Home Assistant"), entry("p2", "Second"), entry("p3", "Dritte")])


class SuccessfulRun(HostCase):
    def happy(self, admin=False, entries=None, agents=AGENTS):
        entries = entries if entries is not None else GOOD_LIST
        return self.script(["init 0", "pre 10 200 1", ws(AUTH_REQUIRED), ws(AUTH_OK), ws(user_result(admin)),
                            ws(entries), ws(agents)])

    def test_a_good_run_ends_ok_with_three_pipelines_and_the_preferred_id(self):
        rows, _ = self.happy()
        done = rows[-1]
        self.assertEqual((done["act"], done["cause"], done["ok"], done["admin"], done["http"]),
                         ("done", "ok", "1", "0", "200"))
        self.assertEqual((done["ver"], done["n"], done["preferred"]), ("2026.11.3", "3", "p1"))
        self.assertEqual([done["p0"], done["p1"], done["p2"]],
                         ["p1|Home Assistant", "p2|Second", "p3|Dritte"])

    def test_a_good_run_returns_the_agents_in_home_assistants_order_without_the_built_in_one(self):
        done = self.happy()[0][-1]
        self.assertEqual((done["cause"], done["ok"], done["agents_ok"], done["an"], done["trunc"]),
                         ("ok", "1", "1", "2", "0"))
        self.assertEqual([done["a0"], done["a1"]], ["conversation.claude|Claude", "conversation.openai|ChatGPT"])

    def test_at_most_eight_agents_are_returned_and_the_ninth_is_flagged(self):
        many = agents_result([("conversation.a%d" % i, "A%d" % i) for i in range(10)])
        done = self.happy(agents=many)[0][-1]
        self.assertEqual((done["agents_ok"], done["an"], done["trunc"], done["a0"], done["a7"]),
                         ("1", "8", "1", "conversation.a0|A0", "conversation.a7|A7"))

    def test_the_agent_list_is_asked_in_the_language_of_the_preferred_pipeline(self):
        second = dict(entry("p2", "Second"), language="de")
        rows, _ = self.happy(entries=list_result([entry("p1", "Home Assistant"), second], preferred="p2"))
        self.assertEqual(json.loads(rows[5]["text"])["language"], "de")

    def test_with_no_pipeline_the_agent_list_is_asked_without_a_language(self):
        rows, _ = self.happy(entries=list_result([], ""))
        self.assertEqual(json.loads(rows[5]["text"]), {"id": 3, "type": "conversation/agent/list"})
        self.assertEqual((rows[-1]["cause"], rows[-1]["ok"], rows[-1]["agents_ok"]), ("no_pipeline", "1", "1"))

    def test_the_machine_asks_for_auth_then_current_user_then_the_list_in_order(self):
        rows, _ = self.happy()
        self.assertEqual([r["act"] for r in rows],
                         ["init", "open_ws", "send", "send", "send", "send", "done"])
        self.assertEqual(rows[2]["kind"], "auth")
        self.assertEqual((rows[3]["kind"], rows[3]["id"]), ("current_user", "1"))
        self.assertEqual(json.loads(rows[3]["text"]), {"id": 1, "type": "auth/current_user"})
        self.assertEqual((rows[4]["kind"], rows[4]["id"]), ("pipeline_list", "2"))
        self.assertEqual(json.loads(rows[4]["text"]), {"id": 2, "type": "assist_pipeline/pipeline/list"})
        self.assertEqual((rows[5]["kind"], rows[5]["id"]), ("agent_list", "3"))
        self.assertEqual(json.loads(rows[5]["text"]),
                         {"id": 3, "type": "conversation/agent/list", "language": "en"})

    def test_the_token_is_in_no_output_line(self):
        _, raw = self.happy()
        self.assertNotIn(MARKER, raw)
        self.assertNotIn("PLANTED", raw)

    def test_the_websocket_opens_only_after_the_preflight_passes(self):
        rows, _ = self.script(["init 0", "pre 10 200 1"])
        self.assertEqual(rows[1]["act"], "open_ws")


class PreflightFailures(HostCase):
    def finish(self, *lines):
        rows, _ = self.script(["init 0", *lines])
        return rows[1:]

    def test_401_is_auth_invalid_and_no_websocket_opens(self):
        row, = self.finish("pre 10 401 0")
        self.assertEqual((row["act"], row["cause"], row["ok"], row["http"]), ("done", "auth_invalid", "0", "401"))

    def test_302_is_redirect_and_no_websocket_opens(self):
        for status in (301, 302, 307, 308):
            row, = self.finish("pre 10 %d 0" % status)
            self.assertEqual((row["act"], row["cause"], row["http"]), ("done", "redirect", str(status)), status)

    def test_404_is_not_ha_with_the_status(self):
        row, = self.finish("pre 10 404 0")
        self.assertEqual((row["act"], row["cause"], row["http"]), ("done", "not_ha", "404"))

    def test_a_200_that_is_not_the_api_root_is_not_ha(self):
        row, = self.finish("pre 10 200 0")
        self.assertEqual((row["act"], row["cause"], row["http"]), ("done", "not_ha", "200"))

    def test_nothing_happens_after_the_run_is_done(self):
        rows = self.finish("pre 10 401 0", "pre 11 200 1", ws(AUTH_REQUIRED), "tick 99999")
        self.assertEqual([r["act"] for r in rows], ["done", "none", "none", "none"])


class WebSocketFailures(HostCase):
    def run_to(self, *tail):
        return self.script(["init 0", "pre 10 200 1", *tail])[0][2:]

    def test_auth_invalid_over_the_websocket(self):
        rows = self.run_to(ws(AUTH_REQUIRED), ws({"type": "auth_invalid", "message": "Invalid access token"}))
        self.assertEqual((rows[0]["act"], rows[1]["act"], rows[1]["cause"], rows[1]["ok"]),
                         ("send", "done", "auth_invalid", "0"))

    def test_an_admin_token_is_ok_with_the_warning_and_still_lists_the_pipelines(self):
        rows = self.run_to(ws(AUTH_REQUIRED), ws(AUTH_OK), ws(user_result(True)), ws(GOOD_LIST), ws(AGENTS))
        self.assertEqual([r["act"] for r in rows], ["send", "send", "send", "send", "done"])
        done = rows[-1]
        self.assertEqual((done["cause"], done["ok"], done["admin"], done["n"], done["preferred"]),
                         ("ok", "1", "1", "3", "p1"))

    def test_zero_pipelines_is_ok_true_with_cause_no_pipeline(self):
        done = self.run_to(ws(AUTH_REQUIRED), ws(AUTH_OK), ws(user_result(False)), ws(list_result([], "")),
                           ws(AGENTS))[-1]
        self.assertEqual((done["act"], done["cause"], done["ok"], done["n"]), ("done", "no_pipeline", "1", "0"))

    def test_a_failed_current_user_reads_as_non_admin_and_the_run_goes_on(self):
        bad = {"id": 1, "type": "result", "success": False, "error": {"code": "unknown_error", "message": "x"}}
        rows = self.run_to(ws(AUTH_REQUIRED), ws(AUTH_OK), ws(bad), ws(GOOD_LIST), ws(AGENTS))
        self.assertEqual((rows[-1]["cause"], rows[-1]["admin"]), ("ok", "0"))

    def test_an_unrelated_message_while_waiting_is_ignored(self):
        event = {"id": 9, "type": "event", "event": {"type": "other"}}
        rows = self.run_to(ws(AUTH_REQUIRED), ws(AUTH_OK), ws(event), ws(user_result(False)))
        self.assertEqual([r["act"] for r in rows], ["send", "send", "none", "send"])

    def test_a_server_that_does_not_speak_the_protocol_is_not_ha(self):
        for text in ("<html>hello</html>", "[1]", json.dumps({"type": "auth_ok", "ha_version": "1"})):
            row = self.run_to(ws(text, 100))[0]
            self.assertEqual((row["act"], row["cause"]), ("done", "not_ha"), text)

    def test_a_failed_pipeline_list_is_not_ha(self):
        bad = {"id": 2, "type": "result", "success": False, "error": {"code": "unauthorized", "message": "x"}}
        rows = self.run_to(ws(AUTH_REQUIRED), ws(AUTH_OK), ws(user_result(False)), ws(bad))
        self.assertEqual((rows[-1]["act"], rows[-1]["cause"], rows[-1]["ok"]), ("done", "not_ha", "0"))
        self.assertNotIn("agent_list", [r.get("kind") for r in rows])   # never asked after a failed list

    def test_a_test_that_fails_before_the_pipeline_list_never_asks_for_agents(self):
        for tail in ([ws(AUTH_REQUIRED), ws({"type": "auth_invalid", "message": "x"})],
                     [ws(AUTH_REQUIRED), ws(AUTH_OK), "tr 50 0 0 0 0 0"],
                     [ws(AUTH_REQUIRED), ws(AUTH_OK), ws(user_result(False)), "tick 10001"]):
            rows = self.run_to(*tail)
            self.assertNotIn("agent_list", [r.get("kind") for r in rows], tail)
            self.assertEqual(rows[-1]["act"], "done")


class AgentStep(HostCase):
    """The agent list is best effort: it never changes cause or ok of a good test."""
    TO_LIST = ["init 0", "pre 10 200 1", ws(AUTH_REQUIRED), ws(AUTH_OK), ws(user_result(False)), ws(GOOD_LIST)]

    def after(self, *tail):
        rows, _ = self.script([*self.TO_LIST, *tail])
        return rows[len(self.TO_LIST):], rows[len(self.TO_LIST) - 1]

    def assert_good_without_agents(self, row):
        self.assertEqual((row["act"], row["cause"], row["ok"], row["http"], row["n"], row["preferred"]),
                         ("done", "ok", "1", "200", "3", "p1"))
        self.assertEqual((row["agents_ok"], row["an"]), ("0", "0"))
        self.assertNotIn("a0", row)

    def test_the_list_answer_alone_does_not_finish_the_test(self):
        _, sent = self.after()
        self.assertEqual((sent["act"], sent["kind"], sent["id"]), ("send", "agent_list", "3"))

    def test_an_error_answer_keeps_cause_and_ok_and_leaves_agents_empty(self):
        bad = {"id": 3, "type": "result", "success": False, "error": {"code": "unauthorized", "message": "x"}}
        rows, _ = self.after(ws(bad))
        self.assert_good_without_agents(rows[0])

    def test_a_malformed_answer_keeps_cause_and_ok(self):
        rows, _ = self.after(ws({"id": 3, "type": "result", "success": True, "result": {"agents": "nope"}}))
        self.assert_good_without_agents(rows[0])

    def test_silence_ends_the_step_after_three_seconds_with_the_list_cause(self):
        rows, _ = self.after("tick 3100", "tick 3101")      # the list answered at t=100
        self.assertEqual(rows[0]["act"], "none")
        self.assert_good_without_agents(rows[1])

    def test_the_budget_running_out_in_the_agent_step_is_not_a_timeout(self):
        rows, _ = self.after("tick 10001")
        self.assert_good_without_agents(rows[0])

    def test_the_connection_dropping_in_the_agent_step_keeps_the_good_result(self):
        rows, _ = self.after("tr 5000 0 0 0 0 0")
        self.assert_good_without_agents(rows[0])

    def test_a_late_agent_answer_after_the_step_deadline_is_not_used(self):
        rows, _ = self.after(ws(AGENTS, 3500))
        self.assert_good_without_agents(rows[0])

    def test_another_message_while_waiting_for_agents_is_ignored(self):
        event = {"id": 9, "type": "event", "event": {"type": "other"}}
        rows, _ = self.after(ws(event), ws(user_result(False)), ws(AGENTS))
        self.assertEqual([r["act"] for r in rows], ["none", "none", "done"])
        self.assertEqual((rows[2]["agents_ok"], rows[2]["an"]), ("1", "2"))

    def test_nothing_happens_after_the_agent_step_is_done(self):
        rows, _ = self.after(ws(AGENTS), ws(AGENTS), "tick 99999")
        self.assertEqual([r["act"] for r in rows], ["done", "none", "none"])


class TransportFailures(HostCase):
    DNS = 0x8001
    TCP_FAILED = 0x8004
    UNTRUSTED = (0, -0x2700, 8)
    SSL_ALLOC = -141   # PSA_ERROR_INSUFFICIENT_MEMORY (mbedTLS 4)

    def transport(self, tls_err=0, stack=0, flags=0, http=0, sock=0, warm=()):
        rows, _ = self.script(["init 0", *warm, "tr 50 %d %d %d %d %d" % (tls_err, stack, flags, http, sock)])
        return rows[-1]

    def test_cannot_resolve_is_dns(self):
        self.assertEqual(self.transport(tls_err=self.DNS)["cause"], "dns")

    def test_refused_or_unreachable_is_tcp(self):
        self.assertEqual(self.transport(tls_err=self.TCP_FAILED, sock=111)["cause"], "tcp")
        self.assertEqual(self.transport()["cause"], "tcp")

    def test_a_stack_verify_failure_with_the_not_trusted_flag_is_tls_untrusted(self):
        row = self.transport(stack=-0x2700, flags=8)
        self.assertEqual((row["act"], row["cause"], row["ok"]), ("done", "tls_untrusted", "0"))

    def test_other_handshake_failures_and_allocation_failures_are_told_apart(self):
        self.assertEqual(self.transport(stack=-0x2700, flags=0x01)["cause"], "tls_failed")
        self.assertEqual(self.transport(stack=-0x7780)["cause"], "tls_failed")
        self.assertEqual(self.transport(stack=self.SSL_ALLOC)["cause"], "tls_no_mem")

    def test_a_websocket_handshake_status_is_an_http_answer(self):
        warm = ("pre 10 200 1", ws(AUTH_REQUIRED))
        row = self.transport(http=404, warm=warm)
        self.assertEqual((row["cause"], row["http"]), ("not_ha", "404"))
        row = self.transport(http=302, warm=("pre 10 200 1",))
        self.assertEqual(row["cause"], "redirect")

    def test_the_connection_dropping_mid_run_is_tcp(self):
        row = self.transport(warm=("pre 10 200 1", ws(AUTH_REQUIRED), ws(AUTH_OK)))
        self.assertEqual((row["act"], row["cause"]), ("done", "tcp"))


class Budget(HostCase):
    def test_the_budget_is_ten_seconds_inclusive(self):
        rows, _ = self.script(["init 1000", "tick 11000", "tick 11001"])
        self.assertEqual([r["act"] for r in rows[1:]], ["none", "done"])
        self.assertEqual(rows[2]["cause"], "timeout")
        self.assertEqual(rows[2]["ok"], "0")

    def test_a_silent_server_after_auth_times_out(self):
        rows, _ = self.script(["init 0", "pre 10 200 1", ws(AUTH_REQUIRED), "tick 5000", "tick 10001"])
        self.assertEqual((rows[-2]["act"], rows[-1]["act"], rows[-1]["cause"]), ("none", "done", "timeout"))

    def test_a_late_answer_is_a_timeout_too(self):
        rows, _ = self.script(["init 0", "pre 10 200 1", ws(AUTH_REQUIRED, 10500)])
        self.assertEqual((rows[-1]["act"], rows[-1]["cause"]), ("done", "timeout"))

    def test_the_budget_survives_a_wrapped_clock(self):
        rows, _ = self.script(["init 4294960000", "tick 4294965000", "tick 5000"])
        self.assertEqual([r["act"] for r in rows[1:]], ["none", "done"])


class Prechecks(HostCase):
    def test_causes_before_anything_is_opened(self):
        ok = "http" + ":" + "//ha.test:8123"
        cases = [(ok, 1, 0, "ok"), (ok, 0, 1, "ok"), (ok, 0, 0, "no_token"), ("-", 1, 1, "url_invalid"),
                 ("ftp" + ":" + "//x", 1, 1, "url_invalid"), ("http" + ":" + "//u:p@ha.test", 1, 1, "url_invalid"),
                 (ok + "/path", 1, 1, "url_invalid")]
        for url, given, stored, want in cases:
            self.assertEqual(self.run_bin("precheck", url, given, stored).strip(), want, (url, given, stored))

    def test_the_stored_token_counts_only_for_a_saved_origin(self):
        # CR-01 follow-up (c): a stored token, two saved addresses; the test URL decides.
        local, cloud = "http" + ":" + "//ha.test:8123", "https" + ":" + "//cloud.test"
        third = "https" + ":" + "//other.test"

        def pre(url, given):
            return self.run_bin("precheck-slots", url, given, local, cloud).strip()

        self.assertEqual(pre(third, 0), "no_token")             # third origin, no token: refused
        self.assertEqual(pre(third + "/", 0), "no_token")
        self.assertEqual(pre(local, 0), "ok")
        self.assertEqual(pre(cloud + "/", 0), "ok")
        self.assertEqual(pre(third, 1), "ok")                   # a pasted token is always allowed
        self.assertEqual(self.run_bin("precheck-slots", third, 0, "-", "-").strip(), "no_token")

    def test_an_invalid_url_wins_over_a_missing_token(self):
        self.assertEqual(self.run_bin("precheck", "nope", 0, 0).strip(), "url_invalid")


class PreflightHelpers(HostCase):
    def test_the_preflight_url_is_the_api_root_of_the_base(self):
        base = "http" + ":" + "//ha.test"
        self.assertEqual(self.run_bin("apiurl", base + ":8123").strip(), base + ":8123/api/")
        self.assertEqual(self.run_bin("apiurl", base + "/").strip(), base + "/api/")
        self.assertEqual(self.run_bin("apiurl", "https" + ":" + "//ha.example").strip(),
                         "https" + ":" + "//ha.example/api/")

    def test_only_the_api_running_answer_is_the_api_root(self):
        self.assertEqual(self.run_bin("apiroot", '{"message":"API running."}').strip(), "1")
        for body in ('{"message":"nope"}', "<html>", "[]", ""):
            self.assertEqual(self.run_bin("apiroot", body).strip(), "0", body)


if __name__ == "__main__":
    unittest.main()
