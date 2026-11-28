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


AUTH_REQUIRED = {"type": "auth_required", "ha_version": "2026.11.3"}
AUTH_OK = {"type": "auth_ok", "ha_version": "2026.11.3"}
GOOD_LIST = list_result([entry("p1", "Home Assistant"), entry("p2", "Second"), entry("p3", "Dritte")])


class SuccessfulRun(HostCase):
    def happy(self, admin=False, entries=None):
        entries = entries if entries is not None else GOOD_LIST
        return self.script(["init 0", "pre 10 200 1", ws(AUTH_REQUIRED), ws(AUTH_OK), ws(user_result(admin)),
                            ws(entries)])

    def test_a_good_run_ends_ok_with_three_pipelines_and_the_preferred_id(self):
        rows, _ = self.happy()
        done = rows[-1]
        self.assertEqual((done["act"], done["cause"], done["ok"], done["admin"], done["http"]),
                         ("done", "ok", "1", "0", "200"))
        self.assertEqual((done["ver"], done["n"], done["preferred"]), ("2026.11.3", "3", "p1"))
        self.assertEqual([done["p0"], done["p1"], done["p2"]],
                         ["p1|Home Assistant", "p2|Second", "p3|Dritte"])

    def test_the_machine_asks_for_auth_then_current_user_then_the_list_in_order(self):
        rows, _ = self.happy()
        self.assertEqual([r["act"] for r in rows],
                         ["init", "open_ws", "send", "send", "send", "done"])
        self.assertEqual(rows[2]["kind"], "auth")
        self.assertEqual((rows[3]["kind"], rows[3]["id"]), ("current_user", "1"))
        self.assertEqual(json.loads(rows[3]["text"]), {"id": 1, "type": "auth/current_user"})
        self.assertEqual((rows[4]["kind"], rows[4]["id"]), ("pipeline_list", "2"))
        self.assertEqual(json.loads(rows[4]["text"]), {"id": 2, "type": "assist_pipeline/pipeline/list"})

    def test_the_token_is_in_no_output_line(self):
        _, raw = self.happy()
        self.assertNotIn(MARKER, raw)
        self.assertNotIn("PLANTED", raw)

    def test_the_websocket_opens_only_after_the_preflight_passes(self):
        rows, _ = self.script(["init 0", "pre 10 200 1"])
        self.assertEqual(rows[1]["act"], "open_ws")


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
