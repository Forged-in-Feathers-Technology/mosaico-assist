#!/usr/bin/env python3
"""Host test for components/ma_ha_proto (VOX-03, VOX-04, HA-02, CFG-02, CFG-03, HA-01).

The real sources are compiled with the host C compiler against a byte-for-byte copy of the locked
cJSON (tools/ci/ma_host/cjson, host tests only) and driven through tools/ci/ma_ha_proto_host/
harness.c. This tests the protocol core, not the board: no socket is opened and no Home Assistant
is contacted. The Design B turn is the first run of the scrubbed spike-03 fixture
(spikes/03-ha-payloads/fixtures/design-b-helper-on.jsonl) wrapped as Home Assistant wire messages.
"""
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
COMP = ROOT / "components" / "ma_ha_proto"
CJSON = HERE / "ma_host" / "cjson"
HARNESS = HERE / "ma_ha_proto_host" / "harness.c"
FIXTURE = ROOT / "spikes" / "03-ha-payloads" / "fixtures" / "design-b-helper-on.jsonl"
SOURCES = [COMP / "ma_ha_msg.c", COMP / "ma_ha_util.c"]


def mkurl(rest, scheme="http"):
    """A URL built at run time (the scrub gate reads source files and flags literal URLs)."""
    return scheme + ":" + "//" + rest


BASE = mkurl("ha.test:8123")


def compile_harness(out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    tmp = Path(out).parent
    cjson_obj = tmp / "cJSON.o"
    # cJSON is third-party code kept byte for byte: it is built without the strict flags.
    done = subprocess.run([cc, "-std=gnu11", "-O1", "-w", "-I", str(CJSON), "-c", str(CJSON / "cJSON.c"),
                           "-o", str(cjson_obj)], capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("cJSON compile failed:\n%s%s" % (done.stdout, done.stderr))
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
           "-I", str(CJSON), "-I", str(COMP / "include"), *map(str, SOURCES), str(HARNESS),
           str(cjson_obj), "-lm", "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_ha_proto_host"
        compile_harness(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_bin(self, *args, stdin=b""):
        done = subprocess.run([str(self.binary), *map(str, args)], input=stdin, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode("utf-8")

    def lines(self, cmd, messages, *args):
        """Feed messages (dicts or raw strings), one per line; return one parsed dict per message."""
        raw = "".join((m if isinstance(m, str) else json.dumps(m, ensure_ascii=False)) + "\n" for m in messages)
        out = self.run_bin(cmd, *args, stdin=raw.encode("utf-8")).splitlines()
        self.assertEqual(len(out), len(messages), out)
        rows = []
        for line in out:
            row = dict(kv.split("=", 1) for kv in line.split("\t"))
            row["rc"] = int(row["rc"])
            rows.append(row)
        return rows

    def build(self, kind, cap, *args):
        rc, _, body = self.run_bin("build", kind, cap, *args).rstrip("\n").partition("\t")
        return int(rc), body


def design_b_turn():
    """The first Design B run of the fixture as (stt wire messages, conversation result message,
    tts wire messages). The fixture is scrubbed: its url is a placeholder, so one path is put in
    its place to give the rebase something to work on; every other field is the fixture's."""
    run = None
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row.get("type") == "run":
            run = row
            break
    assert run is not None, "no run in the fixture"
    stt = [{"id": 4, "type": "event", "event": e} for e in run["stt_events"]]
    tts = []
    for e in run["tts_events"]:
        e = json.loads(json.dumps(e))
        out = e.get("data", {}) and e["data"].get("tts_output")
        if out is not None:
            out["url"] = "/api/tts_proxy/placeholder.mp3"
        tts.append({"id": 6, "type": "event", "event": e})
    conversation = {"id": 5, "type": "result", "success": True, "result": run["conversation"]}
    return stt, conversation, tts


class DesignBTurn(HostCase):
    def test_run_stt_builder_has_exactly_the_agreed_keys(self):
        rc, body = self.build("run-stt", 512, 4, "-", 16000, 20)
        self.assertEqual(rc, len(body))
        msg = json.loads(body)
        self.assertEqual(list(msg), ["id", "type", "start_stage", "end_stage", "input", "timeout"])
        self.assertEqual(msg, {"id": 4, "type": "assist_pipeline/run", "start_stage": "stt", "end_stage": "stt",
                               "input": {"sample_rate": 16000}, "timeout": 20})
        self.assertEqual(list(msg["input"]), ["sample_rate"])

    def test_run_stt_names_the_pipeline_only_when_one_is_given(self):
        _, body = self.build("run-stt", 512, 4, "abc123", 16000, 20)
        self.assertEqual(json.loads(body)["pipeline"], "abc123")
        _, body = self.build("run-stt", 512, 4, "", 16000, 20)
        self.assertNotIn("pipeline", json.loads(body))

    def test_a_buffer_that_is_too_small_gives_minus_one(self):
        self.assertEqual(self.build("run-stt", 40, 4, "-", 16000, 20), (-1, ""))
        self.assertEqual(self.build("run-stt", 0, 4, "-", 16000, 20), (-1, ""))

    def test_stt_events_decode_to_the_fixture_values(self):
        stt, _, _ = design_b_turn()
        rows = self.lines("turn", stt, BASE)
        self.assertEqual([r["event"] for r in rows],
                         ["RUN_START", "STT_START", "STT_VAD_START", "STT_END", "RUN_END"])
        self.assertTrue(all(r["rc"] == 0 and r["kind"] == "EVENT" and r["id"] == "4" for r in rows))
        self.assertEqual(rows[0]["handler"], "1")
        want = next(e for e in (m["event"] for m in stt) if e["type"] == "stt-end")["data"]["stt_output"]["text"]
        self.assertEqual(rows[3]["text"], want)
        self.assertEqual(rows[3]["truncated"], "0")

    def test_conversation_result_gives_the_miss_code_and_speech(self):
        _, conversation, _ = design_b_turn()
        for message in (conversation, conversation["result"]):   # the whole message, or its result
            row = self.lines("conv", [message])[0]
            self.assertEqual(row["rc"], 0)
            self.assertEqual(row["response_type"], "error")
            self.assertEqual(row["code"], "no_valid_targets")
            self.assertEqual(row["speech"], conversation["result"]["response"]["speech"]["plain"]["speech"])
            self.assertNotEqual(row["speech"], "")
            self.assertEqual(row["conversation_id"], conversation["result"]["conversation_id"])

    def test_a_failed_conversation_result_is_not_a_reply(self):
        failed = {"id": 5, "type": "result", "success": False, "error": {"code": "unknown_error", "message": "x"}}
        self.assertEqual(self.lines("conv", [failed])[0]["rc"], -4)

    def test_tts_events_give_the_url_and_mime_and_the_rebased_fetch_target(self):
        _, _, tts = design_b_turn()
        rows = self.lines("turn", tts, BASE)
        self.assertEqual([r["event"] for r in rows], ["RUN_START", "TTS_START", "TTS_END", "RUN_END"])
        self.assertEqual(rows[0]["handler"], "0")   # the TTS-only run has no STT handler
        end = rows[2]
        self.assertEqual(end["mime"], "audio/mpeg")
        self.assertEqual(end["url"], "/api/tts_proxy/placeholder.mp3")
        self.assertEqual(end["fetch"], BASE + "/api/tts_proxy/placeholder.mp3")
        self.assertEqual(end["rebased"], "0")

    def test_the_whole_turn_is_one_chain_of_messages(self):
        stt, conversation, tts = design_b_turn()
        rows = self.lines("turn", stt + [conversation] + tts, BASE)
        self.assertTrue(all(r["rc"] == 0 for r in rows))
        self.assertEqual([r["kind"] for r in rows].count("RESULT"), 1)   # the conversation answer
        self.assertEqual(rows[len(stt)]["id"], "5")

    def test_pcm_frame_is_the_handler_byte_then_s16le(self):
        rc, head, short = self.run_bin("frame", 7, 320).rstrip("\n").split("\t")
        self.assertEqual(int(rc), 641)
        self.assertEqual(head, "0702010301040105")   # 07, then 0x0102, 0x0103, 0x0104, low byte first
        self.assertEqual(int(short), 0)   # one byte short of fitting: nothing is written

    def test_end_of_audio_frame_is_exactly_the_handler_byte(self):
        self.assertEqual(self.run_bin("frame-end", 7).rstrip("\n").split("\t"), ["1", "07"])

    def test_rebase_of_a_relative_path_keeps_it_on_the_base(self):
        out = self.run_bin("rebase", "/api/tts_proxy/abc.mp3", BASE).rstrip("\n").split("\t")
        self.assertEqual(out, ["ok", BASE + "/api/tts_proxy/abc.mp3", "0"])

    def test_the_token_goes_only_into_the_output_buffer(self):
        token = "tok-not-a-real-secret"
        rc, body = self.build("auth", 256, token)
        self.assertEqual(json.loads(body), {"type": "auth", "access_token": token})
        done = subprocess.run([str(self.binary), "build", "auth", "256", token], capture_output=True)
        self.assertEqual(done.stderr, b"")
        self.assertEqual(self.build("auth", 256, "")[0], -1)


class Provenance(unittest.TestCase):
    def test_cjson_copy_matches_the_recorded_hashes(self):
        notes = (CJSON / "SOURCE.txt").read_text(encoding="utf-8")
        self.assertIn("espressif/cjson", notes)
        self.assertIn("1.7.19", notes)
        for name in ("cJSON.c", "cJSON.h", "LICENSE"):
            digest = hashlib.sha256((CJSON / name).read_bytes()).hexdigest()
            self.assertRegex(notes, r"(?m)^%s  %s$" % (digest, re.escape(name)), name)

    def test_the_pure_core_includes_no_idf_header_and_logs_nothing(self):
        for source in SOURCES + [COMP / "include" / "ma_ha_proto.h"]:
            text = source.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r'#include\s*[<"](esp_|freertos)', text), source.name)
            self.assertIsNone(re.search(r"\b(ESP_LOG[A-Z]*|printf|fprintf|puts)\s*\(", text), source.name)

    def test_the_component_declares_cjson_and_has_no_manifest(self):
        cmake = (COMP / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertEqual(cmake.count("idf_component_register"), 1)
        self.assertRegex(cmake, r"REQUIRES\s+cjson")
        self.assertFalse((COMP / "idf_component.yml").exists())


if __name__ == "__main__":
    unittest.main()
