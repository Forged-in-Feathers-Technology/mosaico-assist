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


if __name__ == "__main__":
    unittest.main()
