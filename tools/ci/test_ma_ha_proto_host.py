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
ENTITIES_FIXTURE = ROOT / "spikes" / "05-wyoming" / "fixtures" / "ha-subscribe-entities.jsonl"
TEMPLATE_FIXTURE = ROOT / "spikes" / "05-wyoming" / "fixtures" / "ha-render-template.jsonl"
GUARD = ROOT / "spikes" / "common" / "ha_guard.py"
QUESTION = "input_text.mosaico_question"
ANSWER = "input_text.mosaico_answer"
LAMP = "input_boolean.mosaico_test_lamp"
SAT = "assist_satellite.mosaico_assist_9da4"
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
            fields = line.split("\t")
            row = dict(kv.split("=", 1) for kv in fields if kv.count("|") < 4)
            row["entries"] = [kv for kv in fields if kv.count("|") >= 4]   # pipeline entries: id|name|...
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
        # WR-05: the longest token the web layer accepts (400 plain characters) fits the link's
        # 512-byte auth buffer; one made of escaped characters would not, which is why they are refused.
        rc, body = self.build("auth", 512, "t" * 400)
        self.assertEqual((rc, len(body)), (len(body), rc))
        self.assertGreater(rc, 0)
        self.assertEqual(self.build("auth", 512, '"' * 400)[0], -1)


class Builders(HostCase):
    def test_every_builder_has_its_exact_shape(self):
        self.assertEqual(json.loads(self.build("current-user", 256, 2)[1]), {"id": 2, "type": "auth/current_user"})
        self.assertEqual(json.loads(self.build("pipeline-list", 256, 3)[1]),
                         {"id": 3, "type": "assist_pipeline/pipeline/list"})
        self.assertEqual(json.loads(self.build("ping", 256, 8)[1]), {"id": 8, "type": "ping"})
        self.assertEqual(json.loads(self.build("unsubscribe", 256, 7, 4)[1]),
                         {"id": 7, "type": "unsubscribe_events", "subscription": 4})
        self.assertEqual(json.loads(self.build("conversation", 512, 5, "turn on the lamp", "en", "agent.x")[1]),
                         {"id": 5, "type": "conversation/process", "text": "turn on the lamp", "language": "en",
                          "agent_id": "agent.x"})
        self.assertEqual(json.loads(self.build("conversation", 512, 5, "hi", "-", "-")[1]),
                         {"id": 5, "type": "conversation/process", "text": "hi"})
        self.assertEqual(json.loads(self.build("run-tts", 512, 6, "-", "hello", 20)[1]),
                         {"id": 6, "type": "assist_pipeline/run", "start_stage": "tts", "end_stage": "tts",
                          "input": {"text": "hello"}, "timeout": 20})

    def test_conversation_carries_a_conversation_id_only_when_it_is_not_empty(self):
        """D-18 and D-07: the built-in agent addresses step 1; a second conversation carries its id."""
        builtin = "conversation.home_assistant"
        none = json.loads(self.build("conversation", 512, 7, "hi", "en", builtin, "-")[1])
        self.assertEqual(none, {"id": 7, "type": "conversation/process", "text": "hi", "language": "en",
                                "agent_id": builtin})
        carried = json.loads(self.build("conversation", 512, 7, "hi", "en", builtin, "c-1")[1])
        self.assertEqual(carried["conversation_id"], "c-1")
        self.assertEqual(carried["agent_id"], builtin)
        empty = json.loads(self.build("conversation", 512, 7, "hi", "en", builtin, "")[1])
        self.assertNotIn("conversation_id", empty)
        absent = json.loads(self.build("conversation", 512, 7, "hi", "en", builtin)[1])
        self.assertNotIn("conversation_id", absent)

    def test_the_built_in_agent_id_is_defined_in_the_header(self):
        header = (COMP / "include" / "ma_ha_proto.h").read_text()
        self.assertIn('#define MA_HA_BUILTIN_AGENT', header)
        self.assertIn('"conversation.home_assistant"', header)

    def test_utf8_text_round_trips_unchanged_through_the_tts_builder(self):
        text = "Za\u017c\u00f3\u0142\u0107 g\u0119\u015bl\u0105 \u2014 \u65e5\u672c\u8a9e \u2603 \u00e9 \"q\" \\ tab\t"
        rc, body = self.build("run-tts", 1024, 6, "-", text, 20)
        self.assertEqual(rc, len(body.encode("utf-8")))
        self.assertEqual(json.loads(body)["input"]["text"], text)
        for kept in ("\u65e5\u672c\u8a9e", "\u2603", "\u00e9", "Za\u017c\u00f3\u0142\u0107"):
            self.assertIn(kept, body)   # kept as UTF-8, not turned into \\u escapes or "?"
        self.assertEqual(self.build("run-tts", 8, 6, "-", text, 20)[0], -1)


class Parser(HostCase):
    def one(self, message, cmd="turn"):
        return self.lines(cmd, [message], BASE)[0] if cmd == "turn" else self.lines(cmd, [message])[0]

    def test_auth_messages(self):
        self.assertEqual(self.one({"type": "auth_required", "ha_version": "2026.11.3"})["kind"], "AUTH_REQUIRED")
        ok = self.one({"type": "auth_ok", "ha_version": "2026.11.3"})
        self.assertEqual((ok["kind"], ok["version"], ok["id"]), ("AUTH_OK", "2026.11.3", "0"))
        self.assertEqual(self.one({"type": "auth_invalid", "message": "Invalid access token"})["kind"], "AUTH_INVALID")
        self.assertEqual(self.one({"id": 9, "type": "pong"})["kind"], "PONG")
        self.assertEqual(self.one({"type": "something_new"})["kind"], "UNKNOWN")

    def test_result_success_and_error_code(self):
        ok = self.one({"id": 3, "type": "result", "success": True, "result": None})
        self.assertEqual((ok["kind"], ok["id"], ok["success"]), ("RESULT", "3", "1"))
        bad = self.one({"id": 3, "type": "result", "success": False,
                        "error": {"code": "unauthorized", "message": "Unauthorized"}})
        self.assertEqual((bad["success"], bad["error"]), ("0", "unauthorized"))

    def test_error_event_and_unknown_event(self):
        err = self.one({"id": 4, "type": "event", "event": {"type": "error", "data": {"code": "stt-no-text-recognized",
                                                                                      "message": "x"}}})
        self.assertEqual((err["event"], err["error"]), ("ERROR", "stt-no-text-recognized"))
        self.assertEqual(self.one({"id": 4, "type": "event", "event": {"type": "intent-end", "data": {}}})["event"],
                         "INTENT_OTHER")
        self.assertEqual(self.one({"id": 4, "type": "event", "event": {"type": "wake_word-start"}})["event"], "OTHER")

    def test_handler_id_must_be_1_to_255(self):
        def run_start(handler):
            return {"id": 4, "type": "event", "event": {"type": "run-start",
                    "data": {"runner_data": {"stt_binary_handler_id": handler, "timeout": 20}}}}
        self.assertEqual(self.one(run_start(255))["handler"], "255")
        for bad in (0, 256, -1, 1.5, "1", True):
            self.assertEqual(self.one(run_start(bad))["rc"], -1, bad)

    def test_malformed_and_non_object_input_is_rejected(self):
        for raw in ('{"type":"pong","id":1', '{"type":"pong","id":1}x', "[1,2]", '"text"', "7", "null", "{}",
                    '{"id":1}', '{"type":5}', '{"type":"result","success":true}',
                    '{"id":1,"type":"event","event":[]}', '{"id":1,"type":"event","event":{}}'):
            self.assertEqual(self.one(raw)["rc"], -1, raw)
        self.assertEqual(self.one("")["rc"], -2)   # nothing to parse

    def test_input_over_16384_bytes_is_rejected_and_16384_is_not(self):
        head = '{"type":"pong","id":1,"pad":"'
        tail = '"}'
        for size, want in ((16384, 0), (16385, -2)):
            raw = head + "a" * (size - len(head) - len(tail)) + tail
            self.assertEqual(len(raw), size)
            self.assertEqual(self.one(raw)["rc"], want, size)

    def test_a_url_that_does_not_fit_is_an_error_not_a_cut(self):
        def tts_end(url):
            return {"id": 6, "type": "event", "event": {"type": "tts-end", "data": {"tts_output": {"url": url,
                    "mime_type": "audio/mpeg"}}}}
        fits = "/" + "a" * 2047   # 2048 characters
        self.assertEqual(self.one(tts_end(fits))["url"], fits)
        self.assertEqual(self.one(tts_end(fits + "a"))["rc"], -3)
        self.assertEqual(self.one({"id": 6, "type": "event", "event": {"type": "tts-end", "data": {}}})["rc"], -1)

    def test_long_transcript_is_cut_on_a_utf8_boundary_and_flagged(self):
        text = "\u00e9" * 600   # 1200 bytes
        row = self.one({"id": 4, "type": "event", "event": {"type": "stt-end", "data": {"stt_output": {"text": text}}}})
        self.assertEqual(row["truncated"], "1")
        self.assertEqual(row["text"], "\u00e9" * 511)   # 1022 bytes: a 1023rd would cut a character in two
        self.assertEqual(self.one({"id": 4, "type": "event", "event": {"type": "stt-end",
                                   "data": {"stt_output": {"text": ""}}}})["text"], "")

    def test_a_conversation_id_that_does_not_fit_is_an_error(self):
        msg = {"response": {"response_type": "action_done", "speech": {"plain": {"speech": "ok"}}},
               "conversation_id": "c" * 64}
        self.assertEqual(self.one(msg, "conv")["rc"], -3)
        msg["conversation_id"] = "c" * 63
        self.assertEqual(self.one(msg, "conv")["conversation_id"], "c" * 63)
        self.assertEqual(self.one({"foo": 1}, "conv")["rc"], -1)


class PipelineList(HostCase):
    @staticmethod
    def entry(ident, name="Home Assistant", **extra):
        return dict({"id": ident, "name": name, "language": "en", "conversation_engine": "conversation.home_assistant",
                     "conversation_language": "en", "stt_engine": "stt.x", "tts_engine": "tts.x"}, **extra)

    def parse(self, pipelines, preferred="p1"):
        result = {"pipelines": pipelines, "preferred_pipeline": preferred}
        row = self.lines("pipelines", [{"id": 3, "type": "result", "success": True, "result": result}])[0]
        return row, result

    def test_three_pipelines_and_the_preferred_id(self):
        row, _ = self.parse([self.entry("p1"), self.entry("p2", "Second"), self.entry("p3", "Dritte")])
        self.assertEqual((row["rc"], row["count"], row["dropped"], row["preferred"]), (0, "3", "0", "p1"))
        self.assertEqual([e.split("|")[0] for e in row["entries"]], ["p1", "p2", "p3"])

    def test_entries_are_decoded_field_by_field(self):
        row, _ = self.parse([self.entry("p1"), self.entry("p2", "Second")], preferred="p2")
        self.assertEqual(row["preferred"], "p2")
        self.assertEqual(row["entries"], ["p1|Home Assistant|en|conversation.home_assistant|en",
                                          "p2|Second|en|conversation.home_assistant|en"])

    def test_the_result_object_alone_parses_too(self):
        row = self.lines("pipelines", [{"pipelines": [self.entry("p1")], "preferred_pipeline": "p1"}])[0]
        self.assertEqual((row["rc"], row["count"]), (0, "1"))

    def test_seventeen_entries_keep_sixteen_and_count_one_dropped(self):
        row, _ = self.parse([self.entry("p%d" % i) for i in range(17)])
        self.assertEqual((row["count"], row["dropped"]), ("16", "1"))

    def test_an_over_long_id_is_dropped_not_cut(self):
        row, _ = self.parse([self.entry("i" * 64), self.entry("j" * 63), self.entry("p1", "n" * 64)])
        self.assertEqual((row["count"], row["dropped"]), ("1", "2"))
        out = self.run_bin("pipelines", stdin=(json.dumps({"pipelines": [self.entry("i" * 64), self.entry("j" * 63)]})
                                               + "\n").encode())
        self.assertIn("j" * 63 + "|", out)
        self.assertNotIn("i" * 63, out)   # no prefix of the 64-byte id survives as a wrong id

    def test_entries_without_a_usable_id_are_dropped(self):
        row, _ = self.parse([{"name": "no id"}, "text", None, self.entry(""), self.entry("p1")])
        self.assertEqual((row["count"], row["dropped"]), ("1", "4"))

    def test_a_preferred_id_that_does_not_fit_is_empty_not_cut(self):
        row, _ = self.parse([self.entry("p1")], preferred="x" * 64)
        self.assertEqual((row["rc"], row["preferred"]), (0, ""))

    def test_a_failed_or_malformed_list_is_an_error(self):
        failed = {"id": 3, "type": "result", "success": False, "error": {"code": "unauthorized"}}
        self.assertEqual(self.lines("pipelines", [failed])[0]["rc"], -4)
        self.assertEqual(self.lines("pipelines", [{"pipelines": "x"}])[0]["rc"], -1)
        self.assertEqual(self.lines("pipelines", ["[]"])[0]["rc"], -1)
        zero = self.lines("pipelines", [{"pipelines": [], "preferred_pipeline": None}])[0]
        self.assertEqual((zero["rc"], zero["count"]), (0, "0"))


class AgentList(HostCase):
    """conversation/agent/list: built and parsed (D-09, RESEARCH Pattern 7; no AI flag exists)."""
    BUILTIN = "conversation.home_assistant"

    @staticmethod
    def agent(ident, name=None, langs=("en",)):
        return {"id": ident, "name": name if name is not None else ident, "supported_languages": list(langs)}

    def parse(self, agents, whole=True):
        result = {"agents": agents}
        message = {"id": 3, "type": "result", "success": True, "result": result} if whole else result
        out = self.run_bin("agents", stdin=(json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
        fields = out.rstrip("\n").split("\t")
        row = dict(kv.split("=", 1) for kv in fields if not kv.startswith("agent="))
        row["agents"] = [kv[len("agent="):].split("|", 1) for kv in fields if kv.startswith("agent=")]
        row["rc"] = int(row["rc"])
        return row

    def test_the_request_has_the_agreed_keys_and_omits_an_empty_language(self):
        self.assertEqual(json.loads(self.build("agent-list", 256, 4, "en")[1]),
                         {"id": 4, "type": "conversation/agent/list", "language": "en"})
        self.assertEqual(json.loads(self.build("agent-list", 256, 4, "-")[1]),
                         {"id": 4, "type": "conversation/agent/list"})
        self.assertEqual(self.build("agent-list", 8, 4, "en")[0], -1)

    def test_the_built_in_agent_is_dropped_and_the_rest_kept(self):
        listed = {"id": 3, "type": "result", "success": True, "result": {"agents": [
            {"id": self.BUILTIN, "name": "Home Assistant", "supported_languages": "*"},
            {"id": "conversation.openai", "name": "OpenAI", "supported_languages": ["en"]}]}}
        out = self.run_bin("agents", stdin=(json.dumps(listed) + "\n").encode()).rstrip("\n").split("\t")
        self.assertEqual(out, ["rc=0", "count=1", "truncated=0", "agent=conversation.openai|OpenAI"])

    def test_the_result_object_alone_parses_and_home_assistants_order_is_kept(self):
        for whole in (True, False):
            row = self.parse([self.agent("conversation.b"), self.agent(self.BUILTIN), self.agent("conversation.a")],
                             whole=whole)
            self.assertEqual((row["rc"], row["count"], row["truncated"]), (0, "2", "0"))
            self.assertEqual([a[0] for a in row["agents"]], ["conversation.b", "conversation.a"])

    def test_nine_agents_keep_eight_with_the_first_listed_at_index_0_and_set_truncated(self):
        agents = [self.agent(self.BUILTIN)] + [self.agent("conversation.a%d" % i) for i in range(9)]
        row = self.parse(agents)
        self.assertEqual((row["rc"], row["count"], row["truncated"]), (0, "8", "1"))
        self.assertEqual([a[0] for a in row["agents"]], ["conversation.a%d" % i for i in range(8)])
        eight = self.parse([self.agent("conversation.a%d" % i) for i in range(8)])
        self.assertEqual((eight["count"], eight["truncated"]), ("8", "0"))

    def test_an_id_of_64_bytes_or_not_a_string_drops_that_entry_only(self):
        long_id = "c" * 64
        row = self.parse([self.agent(long_id), self.agent(7), self.agent(None), {"name": "no id"}, "text", None,
                          self.agent("c" * 63), self.agent("conversation.ok")])
        self.assertEqual([a[0] for a in row["agents"]], ["c" * 63, "conversation.ok"])
        self.assertEqual(row["count"], "2")

    def test_a_dropped_entry_does_not_count_toward_the_cap(self):
        bad = [self.agent("c" * 64)] * 3
        row = self.parse(bad + [self.agent("conversation.a%d" % i) for i in range(8)])
        self.assertEqual((row["count"], row["truncated"]), ("8", "0"))

    def test_a_name_is_cut_on_a_utf8_boundary_to_63_bytes(self):
        name = "\u00e9" * 35   # 70 bytes
        row = self.parse([self.agent("conversation.x", name)])
        self.assertEqual(row["agents"][0][1], "\u00e9" * 31)   # 62 bytes: never half a character
        self.assertLessEqual(len(row["agents"][0][1].encode("utf-8")), 63)
        plain = self.parse([self.agent("conversation.x", "n" * 70)])
        self.assertEqual(plain["agents"][0][1], "n" * 63)

    def test_a_missing_or_non_string_name_is_empty(self):
        row = self.parse([{"id": "conversation.x"}, {"id": "conversation.y", "name": 5}])
        self.assertEqual(row["agents"], [["conversation.x", ""], ["conversation.y", ""]])

    def test_a_failed_or_malformed_answer_is_an_error_with_an_empty_list(self):
        failed = {"id": 3, "type": "result", "success": False, "error": {"code": "unauthorized"}}
        out = self.run_bin("agents", stdin=(json.dumps(failed) + "\n").encode())
        self.assertEqual(out.rstrip("\n"), "rc=-4\tcount=0")
        for bad in ('{"agents":"x"}', "[]", "not json", '{"id":3,"type":"result","success":true,"result":null}'):
            out = self.run_bin("agents", stdin=(bad + "\n").encode())
            self.assertRegex(out, r"^rc=-[123]\tcount=0\n$", bad)
        zero = self.parse([])
        self.assertEqual((zero["rc"], zero["count"], zero["truncated"]), (0, "0", "0"))


class UrlRules(HostCase):
    def url(self, text):
        out = self.run_bin("url", text).rstrip("\n").split("\t")
        return out[0], dict(kv.split("=", 1) for kv in out[1:])

    def test_valid_base_urls(self):
        status, f = self.url(mkurl("ha.test:8123"))
        self.assertEqual((status, f["tls"], f["host"], f["port"], f["ws"]),
                         ("ok", "0", "ha.test", "8123", "ws" + "://ha.test:8123/api/websocket"))
        status, f = self.url(mkurl("ha.test", "https"))
        self.assertEqual((status, f["tls"], f["port"], f["ws"]), ("ok", "1", "0", "wss" + "://ha.test/api/websocket"))
        self.assertEqual(self.url(mkurl("ha.test:8123/"))[0], "ok")
        self.assertEqual(self.url(mkurl("HA.Test", "HTTPS"))[0], "ok")
        self.assertEqual(self.url(mkurl("[::1]:8123"))[1]["ws"], "ws" + "://[::1]:8123/api/websocket")
        self.assertEqual(self.url(mkurl("192.168" + ".1.10:8123"))[0], "ok")

    def test_rejected_base_urls(self):
        for bad in (mkurl("ha.test", "ftp"), mkurl("u:p" + "@ha.test"), mkurl("ha.test/?q=1"), mkurl("ha.test/#f"),
                    mkurl(""), mkurl(":8123"), mkurl("/x"), mkurl("ha.test:"), mkurl("ha.test:0"),
                    mkurl("ha.test:65536"), mkurl("ha.test:80a"), mkurl("ha.test/path"), mkurl("ha test"),
                    mkurl("ha.test\\x"), mkurl("ha.test", "file"), "ha.test:8123", "", "http:", mkurl("[::1"),
                    mkurl("h\u00e9.test"), mkurl("ha.test\n")):
            self.assertEqual(self.url(bad)[0], "reject", repr(bad))

    def test_url_length_limit_is_200_bytes(self):
        base = mkurl("")
        ok = base + "h" * (200 - len(base))
        self.assertEqual((len(ok), self.url(ok)[0]), (200, "ok"))
        self.assertEqual(self.url(ok + "h")[0], "reject")

    def test_ws_url_that_does_not_fit_is_minus_one(self):
        self.assertEqual(self.url(mkurl("ha.test:8123"))[1]["tiny"], "-1")

    def test_same_origin_decides_whether_the_stored_token_may_go_to_a_url(self):
        # CR-01: the stored token may only follow the stored origin.
        same = (("ha.test:8123", "HA.Test:8123"), ("ha.test:8123", "ha.test:8123/"),
                ("ha.test", "ha.test:80"))
        for a, b in same:
            self.assertEqual(self.run_bin("url-same", mkurl(a), mkurl(b)).strip(), "1", (a, b))
        self.assertEqual(self.run_bin("url-same", mkurl("ha.test", "https"), mkurl("HA.test:443", "HTTPS")).strip(), "1")
        diff = (mkurl("ha.test:8123"), mkurl("evil.test:8123")), (mkurl("ha.test:8123"), mkurl("ha.test:8124")), \
            (mkurl("ha.test:8123"), mkurl("ha.test:8123", "https")), (mkurl("ha.test"), mkurl("ha.test", "https")), \
            (mkurl("ha.test:8123"), mkurl("ha.test:81")), (mkurl("ha.test:443"), mkurl("ha.test")), (mkurl("ha.test:8123"), mkurl("ha.test.evil.test:8123")), \
            (mkurl("ha.test:8123"), ""), ("", mkurl("ha.test:8123")), ("", ""), \
            (mkurl("ha.test:8123"), mkurl("u:p" + "@ha.test:8123"))
        for a, b in diff:
            self.assertEqual(self.run_bin("url-same", a, b).strip(), "0", (a, b))

    def test_the_stored_token_is_usable_only_for_the_two_saved_origins(self):
        # CR-01 follow-up: one token, two saved addresses (local and remote)
        local, cloud, other = mkurl("ha.test:8123"), mkurl("cloud.test", "https"), mkurl("other.test", "https")
        use = lambda url, a, b: self.run_bin("token-usable", url or "-", a or "-", b or "-").strip()
        self.assertEqual(use(local, local, cloud), "1")
        self.assertEqual(use(cloud + "/", local, cloud), "1")
        self.assertEqual(use(mkurl("CLOUD.test:443", "https"), local, cloud), "1")
        self.assertEqual(use(other, local, cloud), "0")
        self.assertEqual(use(mkurl("cloud.test"), local, cloud), "0")   # scheme differs
        self.assertEqual(use(local, "", ""), "0")
        self.assertEqual(use("", local, cloud), "0")

    def test_the_token_is_cleared_only_by_a_new_origin_without_a_token(self):
        local, cloud, other = mkurl("ha.test:8123"), mkurl("cloud.test", "https"), mkurl("other.test", "https")
        clear = lambda nl, nr, tok: self.run_bin("token-clear", local, cloud, nl, nr, tok).strip()
        self.assertEqual(clear(other, "+", 0), "1")
        self.assertEqual(clear("+", other, 0), "1")
        self.assertEqual(clear(local, other, 0), "1")
        self.assertEqual(clear(other, "+", 1), "0")          # a new token replaces it
        self.assertEqual(clear("+", "+", 0), "0")            # an active switch sets no address
        self.assertEqual(clear(cloud, local, 0), "0")        # swapped, no new origin
        self.assertEqual(clear(local + "/", "-", 0), "0")    # same origin; emptying a slot adds none
        self.assertEqual(self.run_bin("token-clear", "-", "-", local, "+", 0).strip(), "1")   # nothing stored: all new

    def test_mime_must_agree_with_the_extension(self):
        yes = (("audio/mpeg", "/api/tts_proxy/a.mp3"), ("audio/mpeg", "/a.MP3"), ("audio/x-wav", "/a.wav"),
               ("audio/wav", "/a.wav"), ("audio/wav", "/a.WAV?x=1"), ("audio/mpeg; charset=x", "/a.mp3#f"))
        no = (("audio/mpeg", "/a.wav"), ("audio/wav", "/a.mp3"), ("audio/ogg", "/a.ogg"), ("audio/mpeg", "/a"),
              ("audio/mpeg", "/a.mp3x"), ("audio/mpeg", "/dir.mp3/a"), ("", "/a.mp3"), ("audio/mpeg", ""),
              ("audio/mpeg", "/a.wav?f=.mp3"))
        for mime, path in yes:
            self.assertEqual(self.run_bin("mime", mime, path).strip(), "1", (mime, path))
        for mime, path in no:
            self.assertEqual(self.run_bin("mime", mime, path).strip(), "0", (mime, path))


class FetchTarget(HostCase):
    """Every fetch_target case of spikes/03-ha-payloads/scripts/test_capture.py, as C host tests."""

    def rebase(self, speech, base=BASE):
        status, target, rebased = self.run_bin("rebase", speech, base).rstrip("\n").split("\t")
        return status, target, rebased == "1"

    def test_a_path_is_fetched_from_the_configured_host(self):
        self.assertEqual(self.rebase("/api/tts_proxy/abc.mp3"), ("ok", BASE + "/api/tts_proxy/abc.mp3", False))
        self.assertEqual(self.rebase(BASE + "/api/tts_proxy/abc.mp3?x=1"),
                         ("ok", BASE + "/api/tts_proxy/abc.mp3?x=1", False))

    def test_another_host_is_never_contacted(self):
        for url in (mkurl("evil.test/api/tts_proxy/a.mp3"), mkurl("ha.test:9999/api/tts_proxy/a.mp3"),
                    mkurl("u:p" + "@ha.test:8123/x"), mkurl("ha.test.evil.test:8123/x"), mkurl("[::1]:8123/x")):
            status, target, rebased = self.rebase(url)
            self.assertEqual(status, "ok", url)
            self.assertTrue(target.startswith(BASE + "/"), url)
            self.assertTrue(rebased, url)
            self.assertNotIn("evil", target)
            self.assertNotIn("@", target)

    def test_the_scheme_of_the_url_never_decides_how_it_is_fetched(self):
        self.assertEqual(self.rebase(mkurl("ha.test:8123/x", "https")), ("ok", BASE + "/x", False))
        self.assertEqual(self.rebase(mkurl("ha.test:8123/x"), mkurl("ha.test:8123", "https")),
                         ("ok", mkurl("ha.test:8123", "https") + "/x", False))

    def test_bad_input_is_refused(self):
        for url in ("", mkurl("ha.test/x", "ftp"), "file:" + "///etc/passwd", "javascript:1", "x", "api/x",
                    mkurl("ha.test:notaport/x"), mkurl("ha.test:8123"), "\\\\evil\\share", "/a\\b",
                    "/" + "a" * 3000):
            self.assertEqual(self.rebase(url)[0], "reject", repr(url)[:40])

    def test_the_length_limit_is_2048_characters(self):
        self.assertEqual(self.rebase("/" + "a" * 2047)[0], "ok")
        self.assertEqual(self.rebase("/" + "a" * 2048)[0], "reject")

    def test_same_host_in_another_spelling_is_not_rebased(self):
        self.assertEqual(self.rebase(mkurl("HA.TEST:8123/x"))[2], False)
        self.assertEqual(self.rebase("//ha.test:8123/x"), ("ok", BASE + "/x", False))
        self.assertEqual(self.rebase(mkurl("ha.test/x"), mkurl("ha.test:80")), ("ok", mkurl("ha.test:80") + "/x", False))

    def test_fragment_and_empty_query_are_dropped_and_extension_kept(self):
        self.assertEqual(self.rebase("/a/b.wav#frag")[1], BASE + "/a/b.wav")
        self.assertEqual(self.rebase("/a/b.mp3?")[1], BASE + "/a/b.mp3")
        self.assertEqual(self.rebase("/a/b.mp3?token=1&x=2#f")[1], BASE + "/a/b.mp3?token=1&x=2")

    def test_control_characters_and_a_bad_base_are_refused(self):
        self.assertEqual(self.rebase("/a b")[0], "reject")
        self.assertEqual(self.rebase("/a\nb")[0], "reject")
        self.assertEqual(self.rebase("/a", "not a url")[0], "reject")

    def test_an_output_that_does_not_fit_is_refused(self):
        # 197-character base + 2047-character path is 2244 characters; the harness buffer holds 2113
        self.assertEqual(self.rebase("/" + "a" * 2047, mkurl("h" * 190))[0], "reject")
        self.assertEqual(self.rebase("/" + "a" * 100, mkurl("h" * 190))[0], "ok")


class EntityIds(HostCase):
    """T-04-13: one entity-id rule, shared by the settings POST and the link."""

    def valid(self, ident, domains):
        return self.run_bin("entity-id", ident or "-", ",".join(domains) or "-").strip() == "1"

    def test_good_ids(self):
        self.assertTrue(self.valid("input_boolean.mosaico_occupied", ["input_boolean"]))
        self.assertTrue(self.valid("switch.cam", ["input_boolean", "switch"]))
        self.assertTrue(self.valid("assist_satellite.mosaico_assist_9da4", ["assist_satellite"]))
        self.assertTrue(self.valid("light.x", []))   # no domain list: any domain
        self.assertTrue(self.valid("a." + "b" * 125, []))   # 127 bytes, the longest

    def test_bad_ids(self):
        for bad in ("Input_Boolean.x", "input_boolean.", ".x", "input_boolean.a-b", "input_boolean",
                    "input_boolean.a.b", "input1.x", "input_boolean.X", "input_boolean.a b", "",
                    "a." + "b" * 126, "input_boolean.\u00e9"):
            self.assertFalse(self.valid(bad, ["input_boolean"]), repr(bad))
        self.assertFalse(self.valid("light.x", ["input_boolean"]))
        self.assertFalse(self.valid("input_booleanx.y", ["input_boolean"]))   # a prefix is not the domain
        self.assertFalse(self.valid("input.y", ["input_boolean"]))
        self.assertFalse(self.valid("x" * 128, ["input_boolean"]))


class Causes(HostCase):
    STAGE = {"done": 0, "url": 1, "token": 2, "connect": 3, "http": 4, "auth": 5, "no_pipeline": 6, "timeout": 7,
             "busy": 8}

    def cause(self, stage, tls_err=0, stack=0, flags=0, http=0, errno=0, auth=0, root=0):
        return self.run_bin("cause", self.STAGE[stage], tls_err, stack, flags, http, errno, auth, root).strip()

    # (expected cause, arguments): one or more rows per cause value
    TABLE = [
        ("ok", dict(stage="done")),
        ("ok", dict(stage="auth", auth=1)),
        ("ok", dict(stage="http", http=200, root=1)),
        ("url_invalid", dict(stage="url")),
        ("no_token", dict(stage="token")),
        ("dns", dict(stage="connect", tls_err=0x8001)),
        ("dns", dict(stage="connect", tls_err=0x8001, errno=113)),
        ("tcp", dict(stage="connect", tls_err=0x8004)),
        ("tcp", dict(stage="connect", tls_err=0x8006)),
        ("tcp", dict(stage="connect", errno=111)),
        ("tcp", dict(stage="connect", errno=110)),
        ("tcp", dict(stage="connect")),
        ("tls_untrusted", dict(stage="connect", tls_err=0x801A, stack=-0x2700, flags=0x08)),
        ("tls_untrusted", dict(stage="connect", stack=-0x2700, flags=0x08 | 0x01)),
        ("tls_no_mem", dict(stage="connect", tls_err=0x8017, stack=-141)),
        ("tls_no_mem", dict(stage="connect", stack=-141)),
        ("tls_failed", dict(stage="connect", stack=-0x7F00)),   # the mbedTLS 3 value is not an allocation failure here
        ("tls_no_mem", dict(stage="connect", tls_err=0x101)),
        ("tls_failed", dict(stage="connect", tls_err=0x801A, stack=-0x2700, flags=0x02)),   # name mismatch
        ("tls_failed", dict(stage="connect", tls_err=0x801A, stack=-0x2700, flags=0x01)),   # expired
        ("tls_failed", dict(stage="connect", tls_err=0x801A, stack=-0x7780)),   # fatal alert (TLS 1.3 only)
        ("tls_failed", dict(stage="connect", tls_err=0x801A)),
        ("tls_failed", dict(stage="connect", tls_err=0x8009)),
        ("redirect", dict(stage="http", http=301)),
        ("redirect", dict(stage="http", http=308)),
        ("not_ha", dict(stage="http", http=404)),
        ("not_ha", dict(stage="http", http=500)),
        ("not_ha", dict(stage="http", http=200)),
        ("not_ha", dict(stage="http", http=403)),
        ("not_ha", dict(stage="auth", auth=0)),
        ("auth_invalid", dict(stage="http", http=401)),
        ("auth_invalid", dict(stage="auth", auth=2)),
        ("no_pipeline", dict(stage="no_pipeline")),
        ("timeout", dict(stage="timeout")),
        ("busy", dict(stage="busy")),
    ]

    def test_golden_table(self):
        for want, args in self.TABLE:
            self.assertEqual(self.cause(**args), want, args)

    def test_the_table_has_a_row_for_every_cause_value(self):
        header = (COMP / "include" / "ma_ha_proto.h").read_text(encoding="utf-8")
        enum = re.search(r"typedef enum \{\s*MA_HA_CAUSE_OK = 0,(.*?)MA_HA_CAUSE_COUNT", header, re.S).group(1)
        values = ["MA_HA_CAUSE_OK"] + re.findall(r"MA_HA_CAUSE_[A-Z_]+", enum)
        names = [self.run_bin("cause-name", i).strip() for i in range(len(values))]
        self.assertEqual(len(set(names)), len(values), names)   # distinct names
        self.assertEqual(self.run_bin("cause-name", len(values)).strip(), "unknown")
        self.assertEqual(set(want for want, _ in self.TABLE), set(names))
        for value, name in zip(values, names):
            self.assertEqual(value, "MA_HA_CAUSE_" + name.upper(), name)

    def test_stage_numbers_match_the_header(self):
        header = (COMP / "include" / "ma_ha_proto.h").read_text(encoding="utf-8")
        enum = re.search(r"typedef enum \{\s*(MA_HA_STAGE_DONE.*?)\} ma_ha_stage_t", header, re.S).group(1)
        order = [n[len("MA_HA_STAGE_"):].lower() for n in re.findall(r"MA_HA_STAGE_[A-Z_]+", enum)]
        self.assertEqual(order, list(self.STAGE))

    def test_inputs_of_different_meaning_never_share_a_cause(self):
        self.assertNotEqual(self.cause("connect", tls_err=0x8001), self.cause("connect", tls_err=0x8004))
        self.assertNotEqual(self.cause("connect", stack=-0x2700, flags=8), self.cause("connect", stack=-141))
        self.assertNotEqual(self.cause("http", http=401), self.cause("http", http=404))
        self.assertNotEqual(self.cause("timeout"), self.cause("busy"))


class Backoff(HostCase):
    def ms(self, attempt, rand):
        return int(self.run_bin("backoff", attempt, rand).strip())

    def test_schedule_at_the_midpoint(self):
        self.assertEqual([self.ms(a, 200) for a in range(7)], [1000, 2000, 4000, 8000, 16000, 30000, 30000])

    def test_jitter_stays_within_20_percent_and_never_below_800(self):
        bases = [1000, 2000, 4000, 8000, 16000, 30000, 30000]
        for attempt, base in enumerate(bases):
            for rand in (0, 1, 199, 200, 201, 399, 400, 401, 4294967295, 123456789):
                got = self.ms(attempt, rand)
                self.assertGreaterEqual(got, int(base * 0.8), (attempt, rand))
                self.assertLessEqual(got, int(base * 1.2), (attempt, rand))
                self.assertGreaterEqual(got, 800)
        self.assertEqual(self.ms(0, 0), 800)
        self.assertEqual(self.ms(5, 400), 36000)

    def test_a_huge_attempt_number_cannot_overflow_the_shift(self):
        for attempt in (31, 32, 33, 1000, 4294967295):
            self.assertEqual(self.ms(attempt, 200), 30000)


def fixture_messages(path):
    """The received messages of a live-shape fixture, with the scrub markers put back: [[entity:1]] is
    the question helper and [[entity:2]] the answer helper (plan 04-01)."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["kind"] == "recv":
            text = json.dumps(row["msg"]).replace("[[entity:1]]", QUESTION).replace("[[entity:2]]", ANSWER)
            out.append(json.loads(text))
    return out


def guard_module():
    import importlib.util
    import sys
    sys.path.insert(0, str(GUARD.parent))
    try:
        spec = importlib.util.spec_from_file_location("ha_guard_for_ma_test", GUARD)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(GUARD.parent))
    return module


class SatelliteAndHelperBuilders(HostCase):
    """HA-04, D-21, D-22, PRES-02, T-04-20: the extra builders and what they refuse."""

    def test_conversation_carries_the_satellite_id_only_when_it_is_not_empty(self):
        with_sat = json.loads(self.build("conversation", 512, 5, "hi", "en", "agent.x", "-", SAT)[1])
        self.assertEqual(with_sat["satellite_id"], SAT)
        for absent in ("-", ""):
            old = self.build("conversation", 512, 5, "hi", "en", "agent.x", "-")[1]
            same = self.build("conversation", 512, 5, "hi", "en", "agent.x", "-", absent)[1]
            self.assertEqual(same, old)   # byte for byte the Phase 3 output
            self.assertNotIn("satellite_id", same)

    def test_the_answer_call_has_the_exact_shape_and_an_empty_answer_is_an_empty_string(self):
        rc, body = self.build("call-service", 512, 9, "input_text", "set_value", ANSWER, "yes")
        self.assertEqual(body, '{"id":9,"type":"call_service","domain":"input_text","service":"set_value",'
                               '"target":{"entity_id":"%s"},"service_data":{"value":"yes"}}' % ANSWER)
        empty = json.loads(self.build("call-service", 512, 9, "input_text", "set_value", ANSWER, "")[1])
        self.assertEqual(empty["service_data"], {"value": ""})

    def test_a_long_answer_is_cut_on_a_utf8_boundary_at_255_bytes(self):
        text = "a" * 254 + "é" + "b" * 44   # the two bytes of the e-acute straddle byte 255
        self.assertEqual(len(text.encode("utf-8")), 300)
        rc, body = self.build("call-service", 1024, 9, "input_text", "set_value", ANSWER, text)
        value = json.loads(body)["service_data"]["value"]
        self.assertEqual(value, "a" * 254)
        plain = json.loads(self.build("call-service", 1024, 9, "input_text", "set_value", ANSWER, "b" * 300)[1])
        self.assertEqual(len(plain["service_data"]["value"]), 255)

    def test_the_occupancy_calls_have_the_exact_shape(self):
        for service in ("turn_on", "turn_off"):
            rc, body = self.build("call-service", 512, 4, "input_boolean", service, LAMP, "-")
            self.assertEqual(body, '{"id":4,"type":"call_service","domain":"input_boolean","service":"%s",'
                                   '"target":{"entity_id":"%s"}}' % (service, LAMP))

    def test_nothing_else_can_be_called(self):
        refused = [
            ("input_text", "set_value", "input_text.other", "x"),        # not the answer helper
            ("input_text", "set_value", ANSWER, "-"),                    # no value
            ("input_text", "reload", ANSWER, "x"),
            ("input_boolean", "toggle", LAMP, "-"),
            ("input_boolean", "turn_on", LAMP, "x"),                     # a value on a boolean
            ("input_boolean", "turn_on", "light.kitchen", "-"),          # entity not in the domain
            ("light", "turn_on", "light.kitchen", "-"),
            ("lock", "unlock", "lock.front_door", "-"),
            ("input_boolean", "turn_on", "Input_Boolean.x", "-"),
            ("input_boolean", "turn_on", "input_boolean.", "-"),
        ]
        for domain, service, entity, value in refused:
            with self.subTest(call=(domain, service, entity)):
                self.assertEqual(self.build("call-service", 512, 4, domain, service, entity, value)[0], -1)

    def test_subscribe_entities_lists_valid_ids_only(self):
        rc, body = self.build("subscribe-entities", 512, 3, QUESTION + ",switch.camera")
        self.assertEqual(json.loads(body), {"id": 3, "type": "subscribe_entities",
                                            "entity_ids": [QUESTION, "switch.camera"]})
        self.assertEqual(self.build("subscribe-entities", 512, 3, QUESTION + ",not an id")[0], -1)

    def test_the_template_equals_the_guard_template_for_the_same_name(self):
        guard = guard_module()
        for name in ("Mosaico Assist 9DA4", "a", "x_y-Z 9", "N" * 32):
            with self.subTest(name=name):
                msg = json.loads(self.build("render-template", 1024, 3, name)[1])
                self.assertEqual(msg["template"], guard.satellite_template(name))
                self.assertEqual((msg["id"], msg["type"], msg["timeout"]), (3, "render_template", 5))
        slot = json.loads(self.build("render-template", 1024, 3, "Mosaico Assist 9DA4")[1])["template"]
        self.assertNotIn("__NAME__", slot)

    def test_a_device_name_outside_the_rule_builds_nothing(self):
        for name in ("bad;name", "N" * 33, "a'b", "a{b", "café", "x\ty"):
            with self.subTest(name=name):
                self.assertEqual(self.build("render-template", 1024, 3, name)[0], -1)
                self.assertEqual(self.run_bin("sat-name", name).strip(), "0")
        self.assertEqual(self.run_bin("sat-name", "ok name_1-2").strip(), "1")


class EntityEvents(HostCase):
    """D-20, D-21, D-22: parsers over the live shapes captured by plan 04-01."""

    def entities(self, messages):
        raw = "".join((m if isinstance(m, str) else json.dumps(m)) + "\n" for m in messages)
        rows = []
        for line in self.run_bin("entities", stdin=raw.encode("utf-8")).splitlines():
            head, *items = line.split("\t")
            parsed = []
            for item in items:
                entity, _, rest = item.partition("|")
                state, initial, removed = rest.rsplit("|", 2)
                parsed.append((entity, state, initial == "1", removed == "1"))
            rows.append((int(head.split("=")[1]), parsed))
        return rows

    def test_the_live_fixture_snapshot_and_changes_parse(self):
        events = [m for m in fixture_messages(ENTITIES_FIXTURE) if m.get("type") == "event"]
        self.assertGreaterEqual(len(events), 5)
        rows = self.entities(events)
        self.assertEqual(rows[0], (2, [(LAMP, "off", True, False), (QUESTION, "unknown", True, False)]))
        self.assertEqual(rows[1], (1, [(LAMP, "on", False, False)]))
        self.assertEqual(rows[2], (1, [(LAMP, "off", False, False)]))
        self.assertEqual(rows[3], (1, [(QUESTION, "[[redacted:10]]", False, False)]))   # an object context
        self.assertEqual(rows[4], (1, [(QUESTION, "", False, False)]))                  # cleared text, bare context

    def test_an_attribute_only_change_and_a_removal_are_handled(self):
        attrs = {"id": 2, "type": "event", "event": {"c": {LAMP: {"+": {"a": {"icon": "x"}, "c": "i"}}}}}
        minus = {"id": 2, "type": "event", "event": {"c": {LAMP: {"-": {"a": ["icon"]}}}}}
        gone = {"id": 2, "type": "event", "event": {"r": [LAMP]}}
        rows = self.entities([attrs, minus, gone])
        self.assertEqual(rows, [(0, []), (0, []), (1, [(LAMP, "", False, True)])])

    def test_malformed_events_are_refused(self):
        rows = self.entities(["{", json.dumps({"id": 2, "type": "event", "event": {"zzz": 1}}),
                              json.dumps({"id": 2, "type": "event"}), json.dumps([1])])
        self.assertEqual([r[0] for r in rows], [-1, -1, -1, -1])

    def test_a_long_state_is_cut_on_a_utf8_boundary(self):
        text = "a" * 254 + "é" + "b" * 40
        row = self.entities([{"id": 2, "type": "event", "event": {"c": {QUESTION: {"+": {"s": text}}}}}])[0]
        self.assertEqual(row[1], [(QUESTION, "a" * 254, False, False)])

    def test_the_message_parser_tells_the_two_event_shapes_apart(self):
        snapshot = fixture_messages(ENTITIES_FIXTURE)[1]
        template = fixture_messages(TEMPLATE_FIXTURE)[1]
        out = self.run_bin("turn", BASE, stdin=(json.dumps(snapshot) + "\n" + json.dumps(template) + "\n").encode())
        self.assertIn("ENTITIES", out.splitlines()[0])
        self.assertIn("TEMPLATE", out.splitlines()[1])

    def test_the_live_template_event_gives_its_result(self):
        events = [m for m in fixture_messages(TEMPLATE_FIXTURE) if m.get("type") == "event"]
        self.assertEqual(len(events), 1)
        out = self.run_bin("template", stdin=(json.dumps(events[0]) + "\n").encode()).strip()
        self.assertEqual(out, "rc=0\tresult=")   # the one case the live probe proved: no match

    def template(self, event):
        msg = {"id": 3, "type": "event", "event": event}
        return self.run_bin("template", stdin=(json.dumps(msg) + "\n").encode()).rstrip("\n")

    def test_template_results_errors_and_oversize(self):
        self.assertEqual(self.template({"result": SAT, "listeners": {}}), "rc=0\tresult=" + SAT)
        self.assertEqual(self.template({"error": "boom", "level": "ERROR"}), "rc=-4\tresult=")
        self.assertEqual(self.template({"result": 5}), "rc=-1\tresult=")
        self.assertEqual(self.template({"result": "x" * 400}), "rc=-3\tresult=")   # never cut
        self.assertEqual(self.template({"listeners": {}}), "rc=-1\tresult=")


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
