#!/usr/bin/env python3
"""Host test for components/ma_ha_link/ma_ha_link_core.c (HA-01, CFG-02, CFG-03, D-15).

The pure persistent-session core is compiled with the host C compiler against the real ma_ha_proto
sources and a byte-for-byte copy of the locked cJSON (host tests only), and driven by
tools/ci/ma_ha_link_core_host/harness.c one input per line on a fake clock. The device glue
(sockets, task, Wi-Fi callback) needs the board and is covered by the pinned build, not here. No
socket is opened and no token exists in this process: the core never sees it.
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
HARNESS = HERE / "ma_ha_link_core_host" / "harness.c"
PROTO = ROOT / "components" / "ma_ha_proto"
LINK = ROOT / "components" / "ma_ha_link"
SOURCES = [LINK / "ma_ha_link_core.c", PROTO / "ma_ha_msg.c", PROTO / "ma_ha_util.c"]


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


def entry(ident, engine, lang):
    return {"id": ident, "name": ident, "language": "en", "conversation_engine": engine,
            "conversation_language": lang, "stt_engine": "stt.x", "tts_engine": "tts.x"}


PIPELINES = [entry("p1", "conversation.home_assistant", "en"), entry("p2", "conversation.llm", "de")]
AUTH_REQUIRED = json.dumps({"type": "auth_required", "ha_version": "2026.11.3"})
AUTH_OK = json.dumps({"type": "auth_ok", "ha_version": "2026.11.3"})
AUTH_INVALID = json.dumps({"type": "auth_invalid", "message": "Invalid access token or password"})


def list_result(ident, entries=None, preferred="p1"):
    return json.dumps({"id": ident, "type": "result", "success": True,
                       "result": {"pipelines": entries if entries is not None else PIPELINES,
                                  "preferred_pipeline": preferred}})


def ok_result(ident):
    return json.dumps({"id": ident, "type": "result", "success": True, "result": None})


def event(ident, kind, data=None):
    return json.dumps({"id": ident, "type": "event", "event": {"type": kind, "data": data or {}}})


def run_start(ident, handler=7):
    return event(ident, "run-start", {"pipeline": "p1", "language": "en",
                                      "runner_data": {"stt_binary_handler_id": handler, "timeout": 20}})


def script_up(stored="p2", wifi_at=0):
    """Lines that bring the link UP: settings, Wi-Fi, transport, auth, pipeline list (id 1)."""
    return ["init 7 0", "cfg 0 1 %s" % stored, "wifi %d 1" % wifi_at, "open 10",
            "text 20 " + AUTH_REQUIRED, "text 30 " + AUTH_OK, "text 40 " + list_result(1)]


def fields(line):
    return line.split("\t")


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_ha_link_core_host"
        compile_harness(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def script(self, lines):
        done = subprocess.run([str(self.binary)], input=("\n".join(lines) + "\n").encode("utf-8"),
                              capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        rows = done.stdout.decode("utf-8").splitlines()
        self.assertEqual(len(rows), len(lines), "\n".join(rows))
        return rows

    @staticmethod
    def info(row):
        return dict(kv.split("=", 1) for kv in row.split("\t"))


class SessionTracer(HostCase):
    def test_wifi_up_and_configured_opens_one_session_and_reaches_up(self):
        rows = self.script(script_up())
        self.assertEqual(fields(rows[1]), ["status:WIFI_DOWN"])
        self.assertEqual(fields(rows[2]), ["open", "status:CONNECTING"])
        self.assertEqual(rows[3], "none")                      # transport open: wait for auth_required
        self.assertEqual(rows[4], "send:auth")
        self.assertEqual(rows[5], "send:list:1")               # after auth_ok, a fresh id
        self.assertEqual(rows[6], "status:UP")                 # only after the pipeline resolved

    def test_the_stored_pipeline_selects_that_pipeline_and_its_engine_and_language(self):
        rows = self.script(script_up("p2") + ["info", "cmd stt", "cmd conv hello"])
        info = self.info(rows[7])
        self.assertEqual((info["pipeline"], info["engine"], info["language"]),
                         ("p2", "conversation.llm", "de"))
        stt = json.loads(fields(rows[8])[1].split("=", 1)[1])
        self.assertEqual(stt["pipeline"], "p2")
        conv = json.loads(fields(rows[9])[1].split("=", 1)[1])
        self.assertEqual((conv["text"], conv["language"], conv["agent_id"]),
                         ("hello", "de", "conversation.llm"))

    def test_an_empty_or_unknown_stored_pipeline_uses_the_preferred_and_run_commands_omit_the_field(self):
        for stored in ("", "gone"):
            with self.subTest(stored=stored):
                rows = self.script(script_up(stored) + ["info", "cmd stt", "cmd tts say it"])
                self.assertEqual(rows[6], "status:UP")
                info = self.info(rows[7])
                self.assertEqual((info["pipeline"], info["engine"], info["language"]),
                                 ("", "conversation.home_assistant", "en"))
                for row in rows[8:10]:
                    self.assertNotIn("pipeline", json.loads(fields(row)[1].split("=", 1)[1]))

    def test_a_run_event_is_routed_by_the_id_of_the_command_that_subscribed(self):
        rows = self.script(script_up() + ["cmd stt", "text 60 " + ok_result(2),
                                          "text 61 " + run_start(2, 9),
                                          "text 62 " + event(2, "stt-end", {"stt_output": {"text": "hi"}}),
                                          "text 63 " + event(2, "run-end")])
        self.assertEqual(fields(rows[7])[0], "id=2")
        self.assertEqual(rows[8], "deliver:result:2")
        self.assertEqual(rows[9], "deliver:event:2:run-start:handler=9")
        self.assertEqual(rows[10], "deliver:event:2")
        self.assertEqual(rows[11], "deliver:event:2")

    def test_a_message_with_an_unknown_id_is_dropped_and_counted(self):
        rows = self.script(script_up() + ["cmd stt", "text 60 " + ok_result(99),
                                          "text 61 " + event(98, "stt-start"), "info"])
        self.assertEqual((rows[8], rows[9]), ("none", "none"))
        self.assertEqual(self.info(rows[10])["dropped"], "2")

    def test_events_stop_after_run_end(self):
        rows = self.script(script_up() + ["cmd stt", "text 60 " + event(2, "run-end"),
                                          "text 61 " + event(2, "stt-start"), "info"])
        self.assertEqual(rows[8], "deliver:event:2")
        self.assertEqual(rows[9], "none")
        self.assertEqual(self.info(rows[10])["dropped"], "1")

    def test_commands_before_up_are_refused_and_send_nothing(self):
        rows = self.script(["init 7 0", "cfg 0 1", "wifi 0 1", "cmd stt", "open 10", "cmd stt",
                            "text 20 " + AUTH_REQUIRED, "text 30 " + AUTH_OK, "cmd stt", "info"])
        for i in (3, 5, 8):
            self.assertEqual(fields(rows[i])[0], "id=0", rows[i])
            self.assertEqual(fields(rows[i])[1], "text=")
        self.assertEqual(self.info(rows[9])["pending"], "1")   # only the core's own list request

    def test_every_auth_required_is_answered_with_auth(self):
        rows = self.script(script_up() + ["text 50 " + AUTH_REQUIRED, "text 51 " + AUTH_REQUIRED])
        self.assertEqual((rows[7], rows[8]), ("send:auth", "send:auth"))

    def test_command_ids_are_monotonic_and_a_finished_command_frees_its_slot(self):
        rows = self.script(script_up() + ["cmd conv one", "text 60 " + ok_result(2), "cmd conv two", "info"])
        self.assertEqual(fields(rows[7])[0], "id=2")
        self.assertEqual(rows[8], "deliver:result:2")
        self.assertEqual(fields(rows[9])[0], "id=3")
        self.assertEqual(self.info(rows[10])["pending"], "1")

    def test_a_full_pending_table_refuses_the_next_command(self):
        rows = self.script(script_up() + ["cmd stt"] * 17)
        ids = [fields(r)[0] for r in rows[7:]]
        self.assertEqual(ids[:16], ["id=%d" % i for i in range(2, 18)])
        self.assertEqual(ids[16], "id=0")

    def test_a_failed_pipeline_list_does_not_reach_up(self):
        bad = json.dumps({"id": 1, "type": "result", "success": False,
                          "error": {"code": "unknown_error", "message": "x"}})
        rows = self.script(["init 7 0", "cfg 0 1", "wifi 0 1", "open 10", "text 20 " + AUTH_REQUIRED,
                            "text 30 " + AUTH_OK, "text 40 " + bad, "info"])
        self.assertEqual(fields(rows[6]), ["close", "status:HA_DOWN"])
        self.assertEqual(self.info(rows[7])["phase"], "idle")


if __name__ == "__main__":
    unittest.main()
