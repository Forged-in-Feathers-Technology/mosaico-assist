#!/usr/bin/env python3
"""Host test for components/ma_ha_link/ma_ha_link_core.c (HA-01, CFG-02, CFG-03, D-15).

The pure persistent-session core is compiled with the host C compiler against the real ma_ha_proto
sources and a byte-for-byte copy of the locked cJSON (host tests only), and driven by
tools/ci/ma_ha_link_core_host/harness.c one input per line on a fake clock. The device glue
(sockets, task, Wi-Fi callback) needs the board and is covered by the pinned build, not here. No
socket is opened and no token exists in this process: the core never sees it.
"""
import json
import re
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
ENT_FIXTURE = ROOT / "spikes" / "05-wyoming" / "fixtures" / "ha-subscribe-entities.jsonl"
# HA's live answer to the satellite template at the 04-16 bench (satellite adopted): [[entity:1]] is the
# found satellite id (36 characters, as SAT_ID). Its event lists no listeners: HA never renders it again.
LIVE_TMPL_FIXTURE = ROOT / "spikes" / "05-wyoming" / "fixtures" / "ha-render-template-live.jsonl"
GUARD = ROOT / "spikes" / "common" / "ha_guard.py"
QUESTION = "input_text.mosaico_question"
ANSWER = "input_text.mosaico_answer"
LAMP = "input_boolean.mosaico_test_lamp"
OCC = "input_boolean.mosaico_occupied"
CAMERA = "switch.camera"
SAT_NAME = "Mosaico Assist 9DA4"
SAT_ID = "assist_satellite.mosaico_assist_9da4"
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


def agents_result(ident, agents):
    return json.dumps({"id": ident, "type": "result", "success": True, "result": {"agents": agents}})


def agent(ident, name=None):
    return {"id": ident, "name": name or ident, "supported_languages": ["en"]}


UP_ROW = "status:UP\tsend:agents:2"   # UP is reported, then the core asks for the agents (id 2)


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

    def live(self):
        """The harness driven line by line, for a script that depends on an earlier answer."""
        proc = subprocess.Popen([str(self.binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True, bufsize=1)

        def send(line):
            proc.stdin.write(line + "\n")
            proc.stdin.flush()
            return proc.stdout.readline().rstrip("\n")

        def close():
            proc.stdin.close()
            proc.wait(timeout=10)
            proc.stdout.close()

        self.addCleanup(close)
        return send

    def bring_up(self, send, t0=0, stored="p2"):
        """Drive a live harness to UP; returns the time UP was reached."""
        send("init 7 %d" % t0)
        send("cfg %d 1 %s" % (t0, stored))
        send("wifi %d 1" % t0)
        return self.handshake(send, t0 + 10)

    def handshake(self, send, t):
        """Transport open at t, then auth and the pipeline list: UP at t + 30."""
        send("open %d" % t)
        self.assertEqual(send("text %d %s" % (t + 10, AUTH_REQUIRED)), "send:auth")
        listed = re.fullmatch(r"send:list:(\d+)", send("text %d %s" % (t + 20, AUTH_OK)))
        self.assertIsNotNone(listed)
        up = send("text %d %s" % (t + 30, list_result(int(listed.group(1)))))
        self.assertRegex(up, r"status:UP\tsend:agents:\d+")
        return t + 30

    def delay_to_open(self, send, t, base):
        """Tick from t until the next open; returns the time it came, within base +/- 20%."""
        out = send("until %d %d 10" % (t, t + 2 * base))
        found = re.fullmatch(r"open\tat=(\d+)", out)
        self.assertIsNotNone(found, out)
        at = int(found.group(1))
        self.assertGreaterEqual(at - t, int(base * 0.8) - 10, out)
        self.assertLessEqual(at - t, int(base * 1.2) + 10, out)
        return at


class SessionTracer(HostCase):
    def test_wifi_up_and_configured_opens_one_session_and_reaches_up(self):
        rows = self.script(script_up())
        self.assertEqual(fields(rows[1]), ["status:WIFI_DOWN"])
        self.assertEqual(fields(rows[2]), ["open", "status:CONNECTING"])
        self.assertEqual(rows[3], "none")                      # transport open: wait for auth_required
        self.assertEqual(rows[4], "send:auth")
        self.assertEqual(rows[5], "send:list:1")               # after auth_ok, a fresh id
        self.assertEqual(rows[6], UP_ROW)                      # only after the pipeline resolved

    def test_the_stored_pipeline_selects_that_pipeline_and_its_engine_and_language(self):
        rows = self.script(script_up("p2") + ["info", "cmd stt", "cmd conv hello"])
        info = self.info(rows[7])
        self.assertEqual((info["pipeline"], info["engine"], info["language"]),
                         ("p2", "conversation.llm", "de"))
        stt = json.loads(fields(rows[8])[1].split("=", 1)[1])
        self.assertEqual(stt["pipeline"], "p2")
        conv = json.loads(fields(rows[9])[1].split("=", 1)[1])
        # D-18: step 1 is the built-in intent engine, never the pipeline's engine (conversation.llm).
        self.assertEqual((conv["text"], conv["language"], conv["agent_id"]),
                         ("hello", "de", "conversation.home_assistant"))

    def test_an_empty_or_unknown_stored_pipeline_uses_the_preferred_and_run_commands_omit_the_field(self):
        for stored in ("", "gone"):
            with self.subTest(stored=stored):
                rows = self.script(script_up(stored) + ["info", "cmd stt", "cmd tts say it"])
                self.assertEqual(rows[6], UP_ROW)
                info = self.info(rows[7])
                self.assertEqual((info["pipeline"], info["engine"], info["language"]),
                                 ("", "conversation.home_assistant", "en"))
                for row in rows[8:10]:
                    self.assertNotIn("pipeline", json.loads(fields(row)[1].split("=", 1)[1]))

    def test_a_run_event_is_routed_by_the_id_of_the_command_that_subscribed(self):
        rows = self.script(script_up() + ["cmd stt", "text 60 " + ok_result(3),
                                          "text 61 " + run_start(3, 9),
                                          "text 62 " + event(3, "stt-end", {"stt_output": {"text": "hi"}}),
                                          "text 63 " + event(3, "run-end")])
        self.assertEqual(fields(rows[7])[0], "id=3")
        self.assertEqual(rows[8], "deliver:result:3")
        self.assertEqual(rows[9], "deliver:event:3:run-start:handler=9")
        self.assertEqual(rows[10], "deliver:event:3")
        self.assertEqual(rows[11], "deliver:event:3")

    def test_a_message_with_an_unknown_id_is_dropped_and_counted(self):
        rows = self.script(script_up() + ["cmd stt", "text 60 " + ok_result(99),
                                          "text 61 " + event(98, "stt-start"), "info"])
        self.assertEqual((rows[8], rows[9]), ("none", "none"))
        self.assertEqual(self.info(rows[10])["dropped"], "2")

    def test_events_stop_after_run_end(self):
        rows = self.script(script_up() + ["cmd stt", "text 60 " + event(3, "run-end"),
                                          "text 61 " + event(3, "stt-start"), "info"])
        self.assertEqual(rows[8], "deliver:event:3")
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
        rows = self.script(script_up() + ["cmd conv one", "text 60 " + ok_result(3), "cmd conv two", "info"])
        self.assertEqual(fields(rows[7])[0], "id=3")
        self.assertEqual(rows[8], "deliver:result:3")
        self.assertEqual(fields(rows[9])[0], "id=4")
        self.assertEqual(self.info(rows[10])["pending"], "2")   # the second command and the agent list

    def test_a_full_pending_table_refuses_the_next_command(self):
        rows = self.script(script_up() + ["cmd stt"] * 17)
        ids = [fields(r)[0] for r in rows[7:]]
        # The pipeline list is answered; the agent list (id 2) still holds one of the 16 slots.
        self.assertEqual(ids[:15], ["id=%d" % i for i in range(3, 18)])
        self.assertEqual(ids[15:], ["id=0", "id=0"])

    def test_a_failed_pipeline_list_does_not_reach_up(self):
        bad = json.dumps({"id": 1, "type": "result", "success": False,
                          "error": {"code": "unknown_error", "message": "x"}})
        rows = self.script(["init 7 0", "cfg 0 1", "wifi 0 1", "open 10", "text 20 " + AUTH_REQUIRED,
                            "text 30 " + AUTH_OK, "text 40 " + bad, "info"])
        self.assertEqual(fields(rows[6]), ["close", "status:HA_DOWN"])
        self.assertEqual(self.info(rows[7])["phase"], "idle")


def sent_json(row):
    """The JSON a `cmd` row printed (second tab field, after text=)."""
    return json.loads(fields(row)[1].split("=", 1)[1])


class AgentRouting(HostCase):
    """D-18, D-02, D-07, RTR-04: step 1 is always the built-in engine; a second conversation reaches a
    chosen agent and carries the conversation id."""

    def up_with_llm_engine(self):
        entries = [entry("p9", "conversation.openai", "en")]
        return ["init 7 0", "cfg 0 1 p9", "wifi 0 1", "open 10", "text 20 " + AUTH_REQUIRED,
                "text 30 " + AUTH_OK, "text 40 " + list_result(1, entries, preferred="p9")]

    def test_step_1_addresses_the_built_in_agent_even_when_the_pipeline_engine_is_an_llm(self):
        rows = self.script(self.up_with_llm_engine() + ["info", "cmd conv turn on the lamp"])
        self.assertEqual(self.info(rows[7])["engine"], "conversation.openai")
        conv = sent_json(rows[8])
        self.assertEqual(conv["agent_id"], "conversation.home_assistant")
        self.assertEqual((conv["language"], conv["text"]), ("en", "turn on the lamp"))
        self.assertNotIn("conversation_id", conv)

    def test_a_conversation_to_a_chosen_agent_carries_agent_language_and_conversation_id(self):
        rows = self.script(self.up_with_llm_engine() + ["cmd convto conversation.openai c-1 what is a cat"])
        sent = sent_json(rows[7])
        self.assertEqual(sent["type"], "conversation/process")
        self.assertEqual((sent["agent_id"], sent["language"], sent["conversation_id"], sent["text"]),
                         ("conversation.openai", "en", "c-1", "what is a cat"))

    def test_a_conversation_to_an_agent_without_a_conversation_id_omits_the_key(self):
        rows = self.script(self.up_with_llm_engine() + ["cmd convto conversation.openai - hello"])
        sent = sent_json(rows[7])
        self.assertEqual(sent["agent_id"], "conversation.openai")
        self.assertNotIn("conversation_id", sent)

    def test_the_result_of_a_conversation_to_an_agent_reaches_the_consumer_by_command_id(self):
        rows = self.script(self.up_with_llm_engine() + ["cmd convto conversation.openai c-1 hi",
                                                        "text 60 " + ok_result(3), "info"])
        self.assertTrue(fields(rows[7])[0].startswith("id=3"))
        self.assertEqual(rows[8], "deliver:result:3")
        self.assertEqual(self.info(rows[9])["pending"], "1")    # a one-shot command frees its slot; the agent list waits

    def test_a_conversation_to_an_agent_is_refused_before_up(self):
        rows = self.script(["init 7 0", "cfg 0 1", "wifi 0 1", "cmd convto conversation.openai - hi"])
        self.assertEqual(fields(rows[3])[0], "id=0")


ENTRY_LLM = entry("pl", "conversation.openai", "en")
ENTRY_BUILTIN = entry("pb", "conversation.home_assistant", "en")
ENTRY_NONE = entry("pn", "", "en")
BUILTIN = "conversation.home_assistant"


def up_in(pipeline_entry):
    """Lines that bring the link UP on one pipeline; the agent list request is id 2."""
    return ["init 7 0", "cfg 0 1 %s" % pipeline_entry["id"], "wifi 0 1", "open 10", "text 20 " + AUTH_REQUIRED,
            "text 30 " + AUTH_OK, "text 40 " + list_result(1, [pipeline_entry], preferred=pipeline_entry["id"])]


class AgentCache(HostCase):
    """D-09 and RESEARCH Pattern 7: the agents are fetched once per link-up and cached; the Automatic
    rule never yields the built-in agent."""

    def test_up_is_reported_first_then_the_agent_list_is_requested_in_the_pipeline_language(self):
        rows = self.script(script_up("p1") + ["bld agents 2", "info"])
        self.assertEqual(rows[6], UP_ROW)
        self.assertEqual(json.loads(rows[7].split("=", 1)[1]),
                         {"id": 2, "type": "conversation/agent/list", "language": "en"})
        info = self.info(rows[8])
        self.assertEqual((info["status"], info["agents_ok"], info["pending"]), ("UP", "0", "1"))
        german = self.script(script_up("p2") + ["bld agents 2"])
        self.assertEqual(json.loads(german[7].split("=", 1)[1])["language"], "de")

    def test_the_answer_fills_the_cache_in_home_assistants_order_without_the_built_in_agent(self):
        answer = agents_result(2, [agent(BUILTIN), agent("conversation.ollama"), agent("conversation.openai")])
        rows = self.script(script_up("p1") + ["text 50 " + answer, "info"])
        self.assertEqual(rows[7], "none")                        # consumed by the core, not delivered
        info = self.info(rows[8])
        self.assertEqual((info["agents_ok"], info["agents"], info["pending"], info["status"]),
                         ("1", "conversation.ollama,conversation.openai", "0", "UP"))

    def test_nine_agents_keep_eight_and_set_truncated(self):
        answer = agents_result(2, [agent("conversation.a%d" % i) for i in range(9)])
        info = self.info(self.script(script_up("p1") + ["text 50 " + answer, "info"])[8])
        self.assertEqual((info["agents_ok"], info["truncated"]), ("1", "1"))
        self.assertEqual(info["agents"].split(","), ["conversation.a%d" % i for i in range(8)])

    def test_automatic_prefers_the_pipeline_engine_when_it_is_not_the_built_in_one(self):
        answer = agents_result(2, [agent("conversation.ollama"), agent("conversation.openai")])
        rows = self.script(up_in(ENTRY_LLM) + ["info", "text 50 " + answer, "info"])
        self.assertEqual(self.info(rows[7])["auto"], "conversation.openai")   # even before the list arrives
        self.assertEqual(self.info(rows[9])["auto"], "conversation.openai")

    def test_automatic_falls_back_to_the_first_listed_agent_when_the_engine_is_built_in_or_empty(self):
        answer = agents_result(2, [agent(BUILTIN), agent("conversation.ollama"), agent("conversation.openai")])
        for pipeline in (ENTRY_BUILTIN, ENTRY_NONE):
            with self.subTest(engine=pipeline["conversation_engine"]):
                rows = self.script(up_in(pipeline) + ["info", "text 50 " + answer, "info"])
                self.assertEqual(self.info(rows[7])["auto"], "-")             # nothing cached yet
                self.assertEqual(self.info(rows[9])["auto"], "conversation.ollama")

    def test_automatic_has_no_fallback_when_the_engine_is_built_in_and_the_cache_is_empty(self):
        rows = self.script(up_in(ENTRY_BUILTIN) + ["text 50 " + agents_result(2, [agent(BUILTIN)]), "info"])
        info = self.info(rows[8])
        self.assertEqual((info["agents_ok"], info["agents"], info["auto"]), ("1", "", "-"))

    def test_first_agent_is_the_first_listed_one_and_ignores_the_pipeline_engine(self):
        # WR-03: brain "ha" with no agent chosen uses the first agent HA lists, not the Automatic pick
        answer = agents_result(2, [agent(BUILTIN), agent("conversation.ollama"), agent("conversation.openai")])
        for pipeline in (ENTRY_LLM, ENTRY_BUILTIN, ENTRY_NONE):
            with self.subTest(engine=pipeline["conversation_engine"]):
                rows = self.script(up_in(pipeline) + ["info", "text 50 " + answer, "info"])
                self.assertEqual(self.info(rows[7])["first"], "-")             # nothing cached yet
                self.assertEqual(self.info(rows[9])["first"], "conversation.ollama")
        rows = self.script(up_in(ENTRY_LLM) + ["text 50 " + answer, "info"])
        self.assertEqual(self.info(rows[8])["auto"], "conversation.openai")   # Automatic still prefers the engine

    def test_first_agent_is_none_when_ha_lists_only_the_built_in_one_or_nothing(self):
        for listed in ([], [agent(BUILTIN)]):
            rows = self.script(up_in(ENTRY_LLM) + ["text 50 " + agents_result(2, listed), "info"])
            self.assertEqual(self.info(rows[8])["first"], "-", listed)

    def test_automatic_never_returns_the_built_in_agent(self):
        for pipeline in (ENTRY_BUILTIN, ENTRY_NONE, ENTRY_LLM):
            for listed in ([], [agent(BUILTIN)], [agent(BUILTIN), agent("conversation.x")]):
                rows = self.script(up_in(pipeline) + ["text 50 " + agents_result(2, listed), "info"])
                self.assertNotEqual(self.info(rows[8])["auto"], BUILTIN, (pipeline["id"], listed))

    def test_an_error_answer_leaves_the_cache_empty_and_the_link_up(self):
        error = json.dumps({"id": 2, "type": "result", "success": False,
                            "error": {"code": "unauthorized", "message": "x"}})
        rows = self.script(script_up("p1") + ["text 50 " + error, "info"])
        self.assertEqual(rows[7], "none")                        # no close, no HA_DOWN
        info = self.info(rows[8])
        self.assertEqual((info["status"], info["phase"], info["agents_ok"], info["agents"], info["pending"]),
                         ("UP", "up", "0", "", "0"))

    def test_a_malformed_answer_leaves_the_cache_empty_and_the_link_up(self):
        for body in ({"id": 2, "type": "result", "success": True, "result": {"agents": "x"}},
                     {"id": 2, "type": "result", "success": True, "result": None}):
            with self.subTest(body=body):
                rows = self.script(script_up("p1") + ["text 50 " + json.dumps(body), "info"])
                self.assertEqual(rows[7], "none")
                info = self.info(rows[8])
                self.assertEqual((info["status"], info["phase"], info["agents_ok"], info["agents"]),
                                 ("UP", "up", "0", ""))

    def test_20_s_of_silence_clears_the_cache_without_a_drop_and_a_late_answer_is_dropped(self):
        late = agents_result(2, [agent("conversation.openai")])
        rows = self.script(script_up("p1") + ["tick 20039", "info", "tick 20040", "info", "text 20050 " + late,
                                              "info"])
        self.assertEqual((rows[7], rows[9]), ("none", "none"))   # no close, no status change
        self.assertEqual(self.info(rows[8])["pending"], "1")     # 20039 ms after the request: still waiting
        after = self.info(rows[10])
        self.assertEqual((after["status"], after["phase"], after["pending"], after["agents_ok"]),
                         ("UP", "up", "0", "0"))
        self.assertEqual(rows[11], "none")                        # the late answer is not used
        end = self.info(rows[12])
        self.assertEqual((end["agents_ok"], end["agents"], end["dropped"]), ("0", "", "1"))

    def test_the_agent_list_is_refetched_at_every_link_up_and_cleared_by_a_drop(self):
        send = self.live()
        t = self.bring_up(send, stored="p1")
        send("text %d %s" % (t + 10, agents_result(2, [agent("conversation.openai")])))
        self.assertEqual(self.info(send("info"))["agents"], "conversation.openai")
        send("closed %d" % (t + 20))
        gone = self.info(send("info"))
        self.assertEqual((gone["agents_ok"], gone["agents"]), ("0", ""))
        t = self.delay_to_open(send, t + 20, 1000)
        up = self.handshake(send, t)
        self.assertEqual(self.info(send("info"))["agents_ok"], "0")      # asked again, not yet answered
        self.assertEqual(self.info(send("info"))["pending"], "1")
        self.assertEqual(up, t + 30)

    def test_a_consumer_cannot_begin_the_cores_own_agent_list_request(self):
        rows = self.script(script_up("p1") + ["cmd agents", "info"])
        self.assertEqual(fields(rows[7])[0], "id=0")
        self.assertEqual(self.info(rows[8])["pending"], "1")     # only the core's own request


class Reconnect(HostCase):
    def test_a_drop_reports_ha_down_once_clears_pending_and_reconnects_after_the_first_delay(self):
        rows = self.script(script_up() + ["cmd stt", "closed 100", "closed 101", "info"])
        self.assertEqual(rows[8], "close\tstatus:HA_DOWN")
        self.assertEqual(rows[9], "none")                     # a second close in the same down period
        info = self.info(rows[10])
        self.assertEqual((info["phase"], info["pending"], info["status"]), ("idle", "0", "HA_DOWN"))

    def test_reconnect_delays_are_1_2_4_8_16_then_30_seconds_with_jitter(self):
        send = self.live()
        t = self.bring_up(send)
        self.assertEqual(send("closed %d" % t), "close\tstatus:HA_DOWN")
        for base in (1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000):
            t = self.delay_to_open(send, t, base)
            self.assertEqual(send("open %d" % t), "none")
            self.assertEqual(send("closed %d" % t), "close")   # a failed attempt: still HA_DOWN, no repeat

    def test_the_attempt_counter_resets_after_60_s_connected(self):
        for stable, base in ((60000, 1000), (59000, 4000)):
            with self.subTest(connected_ms=stable):
                send = self.live()
                t = self.bring_up(send)
                send("closed %d" % t)
                t = self.delay_to_open(send, t, 1000)
                send("open %d" % t)
                send("closed %d" % t)
                t = self.delay_to_open(send, t, 2000)
                up = self.handshake(send, t)
                self.assertEqual(send("closed %d" % (up + stable)), "close\tstatus:HA_DOWN")
                self.delay_to_open(send, up + stable, base)

    def test_wifi_down_closes_reports_wifi_down_and_makes_no_attempt_until_it_is_back(self):
        rows = self.script(script_up() + ["wifi 100 0", "until 100 100000 1000", "wifi 100000 1", "info"])
        self.assertEqual(rows[7], "close\tstatus:WIFI_DOWN")
        self.assertEqual(rows[8], "none")
        self.assertEqual(rows[9], "open\tstatus:CONNECTING")   # at once, no backoff
        self.assertEqual(self.info(rows[10])["attempt"], "0")

    def test_wifi_coming_back_during_a_backoff_connects_at_once_with_attempt_0(self):
        rows = self.script(script_up() + ["closed 100", "wifi 200 0", "wifi 300 1", "info", "wifi 301 1"])
        self.assertEqual((rows[8], rows[9]), ("status:WIFI_DOWN", "open\tstatus:CONNECTING"))
        self.assertEqual(self.info(rows[10])["attempt"], "0")
        self.assertEqual(rows[11], "none")                     # the same Wi-Fi state again changes nothing

    def test_no_url_or_token_reports_unconfigured_and_makes_no_attempt(self):
        rows = self.script(["init 7 0", "cfg 0 0", "wifi 0 1", "until 0 100000 1000", "cfg 100000 1"])
        self.assertEqual(rows[1], "status:UNCONFIGURED")
        self.assertEqual((rows[2], rows[3]), ("none", "none"))
        self.assertEqual(rows[4], "open\tstatus:CONNECTING")

    def test_auth_invalid_holds_with_no_retry_until_the_settings_change(self):
        rows = self.script(["init 7 0", "cfg 0 1", "wifi 0 1", "open 10", "text 20 " + AUTH_REQUIRED,
                            "text 30 " + AUTH_INVALID, "closed 31", "until 100 700000 1000",
                            "wifi 700001 0", "wifi 700002 1", "until 700003 1400000 1000", "info",
                            "cfg 1400001 1 p1"])
        self.assertEqual(rows[5], "close\tstatus:AUTH_FAILED")
        self.assertEqual((rows[6], rows[7]), ("none", "none"))     # 10 minutes of ticks: nothing
        self.assertEqual(rows[8], "status:WIFI_DOWN")
        self.assertEqual(rows[9], "status:AUTH_FAILED")             # Wi-Fi back: still held
        self.assertEqual(rows[10], "none")
        self.assertEqual(self.info(rows[11])["status"], "AUTH_FAILED")
        self.assertEqual(rows[12], "open\tstatus:CONNECTING")      # a settings change retries at once

    def test_a_settings_change_closes_the_session_and_reconnects_at_attempt_0(self):
        rows = self.script(script_up() + ["closed 100", "cfg 200 1 p1", "info"])
        self.assertEqual(rows[8], "open")                       # during a backoff: at once, still HA_DOWN
        self.assertEqual(self.info(rows[9])["attempt"], "0")
        rows = self.script(script_up() + ["cfg 100 1 p1", "info"])
        self.assertEqual(rows[7], "status:HA_DOWN\tclose\topen")
        self.assertEqual((self.info(rows[8])["phase"], self.info(rows[8])["attempt"]), ("connecting", "0"))

    def test_pause_closes_the_session_blocks_every_attempt_and_resume_reconnects_at_attempt_0(self):
        rows = self.script(script_up() + ["pause 100", "until 100 200000 1000", "resume 200000", "info"])
        self.assertEqual(rows[7], "close\tstatus:HA_DOWN")
        self.assertEqual(rows[8], "none")
        self.assertEqual(rows[9], "open")
        self.assertEqual(self.info(rows[10])["attempt"], "0")
        rows = self.script(script_up() + ["closed 100", "pause 150", "until 150 100000 500", "resume 100000"])
        self.assertEqual((rows[8], rows[9], rows[10]), ("none", "none", "open"))

    def test_a_result_for_an_id_of_the_old_session_is_dropped_after_a_reconnect(self):
        send = self.live()
        t = self.bring_up(send)
        self.assertTrue(send("cmd stt").startswith("id=3"))
        send("closed %d" % t)
        t = self.delay_to_open(send, t, 1000)
        self.handshake(send, t)
        self.assertEqual(send("text %d %s" % (t + 100, ok_result(3))), "none")
        self.assertEqual(send("text %d %s" % (t + 101, event(3, "stt-start"))), "none")
        self.assertEqual(self.info(send("info"))["dropped"], "2")

    def test_no_second_open_while_a_connect_is_in_progress_and_a_stuck_connect_ends_as_a_drop(self):
        rows = self.script(["init 7 0", "cfg 0 1", "wifi 0 1", "until 1 19000 500", "wifi 19001 1",
                            "tick 20000", "info", "until 20001 40000 100"])
        self.assertEqual(rows[2], "open\tstatus:CONNECTING")
        self.assertEqual((rows[3], rows[4]), ("none", "none"))
        self.assertEqual(rows[5], "close\tstatus:HA_DOWN")      # nothing finished within 20 s
        self.assertEqual(self.info(rows[6])["phase"], "idle")
        self.assertTrue(rows[7].startswith("open\tat="), rows[7])


def entity_event(sub, **changes):
    """A subscribe_entities change event in the live shape: {entity: {"+": {"s": state}}}."""
    return json.dumps({"id": sub, "type": "event", "event": {"c": {k.replace("__", "."): {"+": {"s": v, "c": "x"}}
                                                                      for k, v in changes.items()}}})


def snapshot_event(sub, states):
    return json.dumps({"id": sub, "type": "event", "event": {"a": {k: {"a": {}, "c": "x", "lc": 0, "s": v}
                                                                      for k, v in states.items()}}})


def template_event(sub, result):
    return json.dumps({"id": sub, "type": "event", "event": {"result": result, "listeners": {"all": False}}})


def live_template_replies(sub, result):
    """HA's two live answers to the satellite template (result, then the event), compact as HA writes
    them, with the id of this subscription and `result` in place of the found satellite."""
    out = []
    for line in LIVE_TMPL_FIXTURE.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        if rec["kind"] != "recv":
            continue
        msg = rec["msg"]
        msg["id"] = sub
        out.append(json.dumps(msg, separators=(",", ":")).replace("[[entity:1]]", result))
    return out


def header_ms(name):
    """A millisecond constant of ma_ha_link_core.h, so the test follows the header."""
    text = (LINK / "include" / "ma_ha_link_core.h").read_text(encoding="utf-8")
    found = re.search(r"#define %s\s+(\d+)u?" % name, text)
    if found is None:
        raise AssertionError("%s not in ma_ha_link_core.h" % name)
    return int(found.group(1))


def error_result(ident):
    return json.dumps({"id": ident, "type": "result", "success": False,
                       "error": {"code": "template_error", "message": "x"}})


def guard_template(name):
    import importlib.util
    import sys
    sys.path.insert(0, str(GUARD.parent))
    try:
        spec = importlib.util.spec_from_file_location("ha_guard_for_link_test", GUARD)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(GUARD.parent))
    return module.satellite_template(name)


def sends(row, kind):
    """The JSON of every `SEND <kind> <json>` token of a row."""
    return [json.loads(t.split(" ", 2)[2]) for t in fields(row) if t.startswith("SEND %s " % kind)]


class EntityCase(HostCase):
    """A live harness brought UP with the entity features set before the connect."""

    def up(self, setup=(), t0=0):
        send = self.live()
        send("init 7 %d" % t0)
        send("cfg %d 1 p1" % t0)
        for line in setup:
            send(line)
        send("wifi %d 1" % t0)
        row = self.connect(send, t0 + 10)
        return send, row

    def connect(self, send, t):
        """Open, auth and the pipeline list: returns the UP row (UP at t + 30)."""
        send("open %d" % t)
        send("text %d %s" % (t + 10, AUTH_REQUIRED))
        listed = re.fullmatch(r"send:list:(\d+)", send("text %d %s" % (t + 20, AUTH_OK)))
        self.assertIsNotNone(listed)
        self.t_up = t + 30
        return send("text %d %s" % (t + 30, list_result(int(listed.group(1)))))

    def reconnect(self, send, t, base=1000):
        send("closed %d" % t)
        at = self.delay_to_open(send, t, base)
        return self.connect(send, at)


class QuestionBridge(EntityCase):
    def test_after_up_the_link_subscribes_to_the_question_helper_only(self):
        send, row = self.up(["entities 1 - -"])
        self.assertEqual(fields(row)[:2], ["status:UP", "send:agents:2"])
        self.assertEqual(sends(row, "SUBSCRIBE_ENTITIES"),
                         [{"id": 3, "type": "subscribe_entities", "entity_ids": [QUESTION]}])
        self.assertEqual(len(fields(row)), 3)   # no template, no occupancy

    def test_without_set_entities_nothing_extra_is_sent(self):
        send, row = self.up()
        self.assertEqual(row, UP_ROW)

    def test_the_snapshot_never_asks_a_question_and_a_change_asks_exactly_once(self):
        send, _ = self.up(["entities 1 - -"])
        self.assertEqual(send("text 60 " + ok_result(3)), "none")
        self.assertEqual(send("text 61 " + snapshot_event(3, {QUESTION: "left over from before"})), "none")
        self.assertEqual(send("text 62 " + entity_event(3, **{"input_text__mosaico_question": "Porch light on?"})),
                         "OUT ENTITY question Porch light on?")
        self.assertEqual(send("text 63 " + entity_event(3, **{"input_text__mosaico_question": "Porch light on?"})),
                         "none")
        self.assertEqual(send("text 64 " + entity_event(3, **{"input_text__mosaico_question": ""})), "none")
        self.assertEqual(send("text 65 " + entity_event(3, **{"input_text__mosaico_question": "Porch light on?"})),
                         "OUT ENTITY question Porch light on?")   # cleared, so the same text is new again
        self.assertEqual(self.info(send("info"))["questions"], "2")

    def test_the_live_fixture_flow_drives_the_core(self):
        send, _ = self.up(["entities 1 - -"])
        rows = []
        for line in ENT_FIXTURE.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if rec["kind"] != "recv":
                continue
            text = json.dumps(rec["msg"]).replace("[[entity:1]]", QUESTION).replace("[[entity:2]]", ANSWER)
            msg = json.loads(text)
            msg["id"] = 3
            rows.append(send("text %d %s" % (60 + len(rows), json.dumps(msg))))
        # result, snapshot, lamp on, lamp off (no control set: nothing), question text, cleared
        self.assertEqual(rows, ["none", "none", "none", "none", "OUT ENTITY question [[redacted:10]]", "none"])

    def test_unknown_and_unavailable_are_not_questions(self):
        send, _ = self.up(["entities 1 - -"])
        send("text 60 " + snapshot_event(3, {QUESTION: "unknown"}))
        for state in ("unavailable", "unknown", ""):
            self.assertEqual(send("text 61 " + entity_event(3, **{"input_text__mosaico_question": state})), "none")

    def test_a_reconnect_resubscribes_and_its_snapshot_asks_nothing(self):
        send, _ = self.up(["entities 1 - -"])
        send("text 60 " + entity_event(3, **{"input_text__mosaico_question": "first"}))
        row = self.reconnect(send, 100)
        sub = sends(row, "SUBSCRIBE_ENTITIES")[0]
        self.assertGreater(sub["id"], 3)
        self.assertEqual(send("text 5000 " + snapshot_event(sub["id"], {QUESTION: "first"})), "none")
        self.assertEqual(send("text 5001 " + entity_event(sub["id"], **{"input_text__mosaico_question": "second"})),
                         "OUT ENTITY question second")

    def test_an_answer_writes_the_answer_helper(self):
        send, _ = self.up(["entities 1 - -"])
        row = send("answer 70 yes")
        self.assertEqual(row, 'SEND ANSWER {"id":4,"type":"call_service","domain":"input_text",'
                              '"service":"set_value","target":{"entity_id":"%s"},"service_data":{"value":"yes"}}'
                         % ANSWER)
        self.assertEqual(send("text 71 " + ok_result(4)), "none")   # consumed, never delivered
        empty = send("answer 72 ")
        self.assertEqual(json.loads(empty.split(" ", 2)[2])["service_data"], {"value": ""})

    def test_a_long_answer_is_cut_before_the_character_that_crosses_byte_255(self):
        send, _ = self.up(["entities 1 - -"])
        text = "a" * 254 + "é" + "b" * 44
        value = json.loads(send("answer 70 " + text).split(" ", 2)[2])["service_data"]["value"]
        self.assertEqual(value, "a" * 254)

    def test_an_answer_with_the_link_down_sends_nothing(self):
        send = self.live()
        send("init 7 0")
        self.assertEqual(send("answer 5 yes"), "none")

    def test_a_failed_answer_is_counted_and_not_delivered(self):
        send, _ = self.up(["entities 1 - -"])
        send("answer 70 yes")
        self.assertEqual(send("text 71 " + error_result(4)), "none")
        self.assertEqual(self.info(send("info"))["helper_errors"], "1")


class SatelliteDiscovery(EntityCase):
    def test_the_template_is_sent_after_up_with_the_device_name(self):
        send, row = self.up(["satellite 1 %s -" % SAT_NAME])
        sent = sends(row, "RENDER_TEMPLATE")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["template"], guard_template(SAT_NAME))
        self.assertEqual(fields(row)[:2], ["status:UP", "send:agents:2"])

    def test_a_name_outside_the_rule_sends_no_template(self):
        send, row = self.up(["satellite 1 bad;name -"])
        self.assertEqual(row, UP_ROW)

    def test_a_found_id_is_reported_and_both_conversation_kinds_carry_it(self):
        send, row = self.up(["satellite 1 %s -" % SAT_NAME])
        sub = sends(row, "RENDER_TEMPLATE")[0]["id"]
        self.assertEqual(send("text 60 " + ok_result(sub)), "none")
        self.assertEqual(send("text 61 " + template_event(sub, SAT_ID)), "OUT SATELLITE " + SAT_ID)
        conv = sent_json(send("cmd conv hello"))
        self.assertEqual(conv["satellite_id"], SAT_ID)
        to = sent_json(send("cmd convto agent.x - hello"))
        self.assertEqual(to["satellite_id"], SAT_ID)
        self.assertEqual(self.info(send("info"))["sat"], SAT_ID)

    def test_nothing_found_keeps_the_manual_id_or_none(self):
        for manual, expect in (("-", "-"), ("assist_satellite.kitchen", "assist_satellite.kitchen")):
            for result in ("", "%s,assist_satellite.other" % SAT_ID, "light.x", "assist_satellite.", " "):
                with self.subTest(manual=manual, result=result):
                    send, row = self.up(["satellite 1 %s %s" % (SAT_NAME, manual)])
                    sub = sends(row, "RENDER_TEMPLATE")[0]["id"]
                    self.assertEqual(send("text 61 " + template_event(sub, result)), "OUT SATELLITE -")
                    self.assertEqual(self.info(send("info"))["sat"], expect)

    def test_the_manual_id_is_used_when_there_is_no_discovery(self):
        send, row = self.up(["satellite 1 - assist_satellite.kitchen"])
        self.assertEqual(row, UP_ROW)
        self.assertEqual(sent_json(send("cmd conv hello"))["satellite_id"], "assist_satellite.kitchen")
        self.assertEqual(sent_json(send("cmd convto agent.x - hello"))["satellite_id"], "assist_satellite.kitchen")

    def test_a_manual_id_that_is_not_a_satellite_is_ignored_and_no_id_omits_the_key(self):
        send, row = self.up(["satellite 1 - light.kitchen"])
        self.assertNotIn("satellite_id", sent_json(send("cmd conv hello")))

    def test_a_later_event_updates_the_id_without_a_reconnect(self):
        send, row = self.up(["satellite 1 %s -" % SAT_NAME])
        sub = sends(row, "RENDER_TEMPLATE")[0]["id"]
        send("text 60 " + template_event(sub, ""))
        self.assertNotIn("satellite_id", sent_json(send("cmd conv hello")))
        self.assertEqual(send("text 61 " + template_event(sub, SAT_ID)), "OUT SATELLITE " + SAT_ID)
        self.assertEqual(sent_json(send("cmd conv hello"))["satellite_id"], SAT_ID)
        self.assertEqual(self.info(send("info"))["phase"], "up")

    def test_a_template_error_is_counted_and_the_manual_id_stays(self):
        send, row = self.up(["satellite 1 %s assist_satellite.kitchen" % SAT_NAME])
        sub = sends(row, "RENDER_TEMPLATE")[0]["id"]
        send("text 60 " + error_result(sub))
        info = self.info(send("info"))
        self.assertEqual((info["template_errors"], info["sat"]), ("1", "assist_satellite.kitchen"))
        send2, row2 = self.up(["satellite 1 %s assist_satellite.kitchen" % SAT_NAME])
        sub2 = sends(row2, "RENDER_TEMPLATE")[0]["id"]
        send2("text 60 " + json.dumps({"id": sub2, "type": "event", "event": {"error": "boom", "level": "ERROR"}}))
        self.assertEqual(self.info(send2("info"))["template_errors"], "1")

    def test_a_render_that_found_nothing_or_never_came_is_asked_again_after_the_retry_time(self):
        retry = header_ms("MA_LINK_SAT_RETRY_MS")
        for case in ("empty", "lost"):
            with self.subTest(case=case):
                send, row = self.up(["satellite 1 %s -" % SAT_NAME])
                sub = sends(row, "RENDER_TEMPLATE")[0]["id"]
                result, empty = live_template_replies(sub, "")
                self.assertEqual(send("text 60 " + result), "none")
                if case == "empty":   # rendered before the satellite existed in HA
                    self.assertEqual(send("text 61 " + empty), "OUT SATELLITE -")
                # case "lost": the event never reached the core (dropped on the way)
                self.assertEqual(send("tick %d" % (self.t_up + retry - 1)), "none")
                row = send("tick %d" % (self.t_up + retry))
                self.assertEqual(sends(row, "UNSUBSCRIBE_ENTITIES")[0]["subscription"], sub)
                again = sends(row, "RENDER_TEMPLATE")
                self.assertEqual(len(again), 1)
                self.assertEqual(again[0]["template"], guard_template(SAT_NAME))
                result2, found = live_template_replies(again[0]["id"], SAT_ID)
                t = self.t_up + retry + 10
                self.assertEqual(send("text %d %s" % (t, result2)), "none")
                self.assertEqual(send("text %d %s" % (t + 1, found)), "OUT SATELLITE " + SAT_ID)
                self.assertEqual(self.info(send("info"))["sat"], SAT_ID)

    def test_a_found_satellite_is_not_asked_again(self):
        retry = header_ms("MA_LINK_SAT_RETRY_MS")
        send, row = self.up(["satellite 1 %s -" % SAT_NAME])
        sub = sends(row, "RENDER_TEMPLATE")[0]["id"]
        result, found = live_template_replies(sub, SAT_ID)
        self.assertEqual(send("text 60 " + result), "none")
        self.assertEqual(send("text 61 " + found), "OUT SATELLITE " + SAT_ID)
        for t in (retry, 2 * retry, 10 * retry):
            self.assertEqual(send("tick %d" % (self.t_up + t)), "none")


class OccupancyAndControl(EntityCase):
    def test_occupancy_changes_send_while_up_and_a_repeat_sends_nothing(self):
        send, _ = self.up(["entities 1 - %s" % OCC])
        row = send("occupancy 70 1")
        self.assertEqual(sends(row, "OCCUPANCY"),
                         [{"id": 4, "type": "call_service", "domain": "input_boolean", "service": "turn_on",
                           "target": {"entity_id": OCC}}])
        self.assertEqual(send("occupancy 71 1"), "none")
        self.assertEqual(sends(send("occupancy 72 0"), "OCCUPANCY")[0]["service"], "turn_off")

    def test_only_the_latest_state_set_while_down_is_sent_once_on_the_next_up(self):
        send = self.live()
        send("init 7 0")
        send("cfg 0 1 p1")
        send("entities 1 - %s" % OCC)
        for t, v in ((2, 1), (3, 0), (4, 1)):
            self.assertNotIn("SEND", send("occupancy %d %d" % (t, v)))
        send("wifi 5 1")
        row = self.connect(send, 15)
        sent = sends(row, "OCCUPANCY")
        self.assertEqual([m["service"] for m in sent], ["turn_on"])

    def test_every_reconnect_resends_the_current_state_once(self):
        send, row = self.up(["entities 1 - %s" % OCC, "occupancy 2 1"])
        self.assertEqual([m["service"] for m in sends(row, "OCCUPANCY")], ["turn_on"])
        row2 = self.reconnect(send, 100)
        self.assertEqual([m["service"] for m in sends(row2, "OCCUPANCY")], ["turn_on"])
        send("occupancy 9000 0")
        row3 = self.reconnect(send, 9100, base=2000)   # the second quick drop backs off 2 s
        self.assertEqual([m["service"] for m in sends(row3, "OCCUPANCY")], ["turn_off"])

    def test_with_no_occupancy_entity_nothing_is_sent(self):
        send, row = self.up(["entities 1 - -", "occupancy 2 1"])
        self.assertEqual(len(fields(row)), 3)
        self.assertEqual(send("occupancy 70 0"), "none")

    def test_an_occupancy_error_is_counted_and_the_entity_id_is_not_printed(self):
        send, _ = self.up(["entities 1 - %s" % OCC])
        send("occupancy 70 1")
        row = send("text 71 " + error_result(4))
        info = send("info")
        self.assertEqual(row, "none")
        self.assertEqual(self.info(info)["helper_errors"], "1")
        self.assertNotIn(OCC, row + info)

    def test_the_camera_switch_state_comes_from_the_snapshot_and_every_change(self):
        send, row = self.up(["entities 1 %s -" % CAMERA])
        self.assertEqual(sends(row, "SUBSCRIBE_ENTITIES")[0]["entity_ids"], [QUESTION, CAMERA])
        self.assertEqual(send("text 60 " + snapshot_event(3, {QUESTION: "unknown", CAMERA: "off"})),
                         "OUT ENTITY control off")
        self.assertEqual(send("text 61 " + entity_event(3, switch__camera="on")), "OUT ENTITY control on")
        self.assertEqual(send("text 62 " + entity_event(3, switch__camera="unavailable")),
                         "OUT ENTITY control unavailable")

    def test_changing_the_entities_resubscribes_without_a_reconnect(self):
        send, _ = self.up(["entities 1 - -"])
        row = send("entities 70 %s -" % CAMERA)
        parts = fields(row)
        self.assertEqual(len(parts), 2, row)
        self.assertEqual(sends(row, "UNSUBSCRIBE_ENTITIES"),
                         [{"id": 4, "type": "unsubscribe_events", "subscription": 3}])
        self.assertEqual(sends(row, "SUBSCRIBE_ENTITIES"),
                         [{"id": 5, "type": "subscribe_entities", "entity_ids": [QUESTION, CAMERA]}])
        self.assertTrue(parts[0].startswith("SEND UNSUBSCRIBE_ENTITIES"))
        self.assertNotIn("close", row)
        self.assertEqual(self.info(send("info"))["phase"], "up")
        send("text 71 " + ok_result(4))   # the unsubscribe answer is consumed
        self.assertEqual(send("text 72 " + snapshot_event(5, {CAMERA: "on"})), "OUT ENTITY control on")
        self.assertEqual(send("text 73 " + entity_event(3, switch__camera="off")), "none")   # the old one is gone
        self.assertEqual(self.info(send("info"))["dropped"], "1")

    def test_setting_the_same_entities_again_changes_nothing(self):
        send, _ = self.up(["entities 1 %s %s" % (CAMERA, OCC)])
        self.assertEqual(send("entities 70 %s %s" % (CAMERA, OCC)), "none")


if __name__ == "__main__":
    unittest.main()
