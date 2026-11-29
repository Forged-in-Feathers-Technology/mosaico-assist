#!/usr/bin/env python3
"""Host test for components/ma_agent/ma_agent_core.c (RTR-03, RTR-06, D-10, D-14, T-03-19, T-03-20).

The pure voice-channel core is compiled with the host C compiler (strict flags) and driven by
tools/ci/ma_agent_host/harness.c, one command per line, against a scripted fake of the ESP-Claw
side (post, receive, cancel, free). The IDF glue (worker task, claw_agent_mgr calls, authorizer
wrapper, context provider) needs the board and is covered by the pinned build, not here.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
HARNESS = HERE / "ma_agent_host" / "harness.c"
AGENT = ROOT / "components" / "ma_agent"


def compile_harness(out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
           "-I", str(AGENT / "include"), str(AGENT / "ma_agent_core.c"), str(HARNESS), "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_agent_host"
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
        return [r.split("\t") for r in rows]

    def one(self, line):
        return self.script([line])[0]

    def stats(self, row):
        return dict(kv.split("=", 1) for kv in row[-1].split(" "))


class VoiceRequestTracer(HostCase):
    def test_a_voice_request_is_posted_once_and_its_reply_comes_back_for_the_right_turn(self):
        rows = self.script(["init 200", "submit 4 1000 what is a good name for a cat",
                            "step 1100", "step 1300", "resp 7A000001 ok Try Miso.", "step 1500", "step 1700",
                            "stats"])
        self.assertEqual(rows[1], ["post:7A000001", "submit:OK"])
        self.assertEqual(rows[2], ["rx:7A000001:w200:none", "none"])       # not answered yet: no event
        self.assertEqual(rows[3], ["rx:7A000001:w200:none", "none"])
        # the response is freed exactly once, and the event names turn 4 with the reply text
        self.assertEqual(rows[5], ["rx:7A000001:w200:got", "free:7A000001", "event:turn=4:reply:Try Miso."])
        self.assertEqual(rows[6], ["none"])                                # idle again: nothing is polled
        st = self.stats(rows[7])
        self.assertEqual((st["posted"], st["replied"], st["errors"], st["drain_lost"]), ("1", "1", "0", "0"))

    def test_request_ids_count_up_from_the_high_range_and_skip_zero_on_wrap(self):
        rows = self.script(["init 200", "submit 1 0 a", "resp 7A000001 ok x", "step 10",
                            "submit 2 20 b", "inflight", "resp 7A000002 ok y", "step 30",
                            "setnext FFFFFFFF", "submit 3 40 c", "resp FFFFFFFF ok z", "step 50",
                            "submit 4 60 d", "inflight",
                            "resp 7A000001 ok again", "step 70", "setnext 0", "submit 5 80 e", "inflight"])
        self.assertEqual(rows[4], ["post:7A000002", "submit:OK"])
        self.assertEqual(rows[5], ["7A000002"])
        self.assertEqual(rows[9], ["post:FFFFFFFF", "submit:OK"])
        self.assertEqual(rows[12], ["post:7A000001", "submit:OK"])         # the wrap went to the base, not 0
        self.assertEqual(rows[13], ["7A000001"])
        self.assertEqual(rows[17][0], "post:7A000001")                     # an id of 0 is never handed out
        self.assertEqual(rows[18], ["7A000001"])

    def test_an_error_text_is_mapped_to_key_rejected_or_unreachable(self):
        cases = [("HTTP 401 Unauthorized", "KEY_REJECTED"), ("LLM verification failed: HTTP 403", "KEY_REJECTED"),
                 ("HTTP 403 Forbidden", "KEY_REJECTED"), ("HTTP 500", "UNREACHABLE"), ("timeout", "UNREACHABLE"),
                 ("-", "UNREACHABLE")]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(self.one("map " + text), [want])
        self.assertEqual(self.one("map "), ["UNREACHABLE"])                # empty string

    def test_a_failed_reply_is_an_error_event_and_an_empty_ok_reply_is_unreachable(self):
        rows = self.script(["init 200", "submit 7 0 q", "resp 7A000001 err HTTP 401 Unauthorized", "step 5",
                            "submit 8 10 q", "resp 7A000002 okempty", "step 15",
                            "submit 9 20 q", "resp 7A000003 errempty", "step 25"])
        self.assertEqual(rows[3][-1], "event:turn=7:error:KEY_REJECTED")
        self.assertEqual(rows[3][-2], "free:7A000001")
        self.assertEqual(rows[6][-1], "event:turn=8:error:UNREACHABLE")
        self.assertEqual(rows[9][-1], "event:turn=9:error:UNREACHABLE")

    def test_a_busy_core_or_a_failed_post_rejects_the_new_turn_as_unreachable(self):
        rows = self.script(["init 200", "submit 1 0 first", "submit 2 5 second", "postfail 1", "step 10",
                            "inflight", "resp 7A000001 ok done", "step 20", "postfail 1", "submit 3 30 third",
                            "inflight"])
        self.assertEqual(rows[2], ["submit:UNREACHABLE"])                 # busy: nothing was posted
        self.assertEqual(rows[5], ["7A000001"])                            # the first request stays in flight
        self.assertEqual(rows[9][-1], "submit:UNREACHABLE")
        self.assertEqual(rows[10], ["0"])

    def test_readiness_needs_a_key_unless_the_endpoint_is_a_custom_compatible_one(self):
        cases = [("sk-x openai", "ready"), ("- openai", "no_key"), ("sk-x trial", "no_key"), ("- trial", "no_key"),
                 ("- openai_compatible", "ready"), ("- anthropic_compatible", "ready"), ("sk-x anthropic", "ready")]
        for args, want in cases:
            with self.subTest(args=args):
                self.assertEqual(self.one("ready " + args), [want])

    def test_the_voice_channel_allows_only_the_ha_tools_and_web_search(self):
        for group in ("cap_ha_tools", "cap_web_search"):
            self.assertEqual(self.one("auth voice 1 " + group), ["allow"], group)
        for group in ("cap_agent_mgr", "cap_files", "cap_system", "cap_scheduler", "cap_session_mgr", "cap_lua",
                      "cap_skill", "cap_skill_manage", "cap_mcp_client", "cap_im_ai_create", "cap_http_request",
                      "cap_something_new", "-"):
            self.assertEqual(self.one("auth voice 1 " + group), ["deny"], group)
        self.assertEqual(self.one("auth - 1 cap_files"), ["deny"])         # a voice request id on no channel

    def test_off_the_voice_channel_everything_but_the_ha_tools_keeps_its_upstream_behaviour(self):
        self.assertEqual(self.one("auth web 0 cap_ha_tools"), ["deny"])
        self.assertEqual(self.one("auth - 0 cap_ha_tools"), ["deny"])
        for chan in ("web", "-", "cli"):
            for group in ("cap_files", "cap_lua", "cap_skill", "cap_skill_manage", "cap_agent_mgr"):
                self.assertEqual(self.one("auth %s 0 %s" % (chan, group)), ["allow"], (chan, group))
        # D-14 clarification: Lua and skills stay usable on web chat and the CLI; a voice request id
        # on any channel (cap_lua, cap_skill) is still voice.
        self.assertEqual(self.one("auth - 1 cap_lua"), ["deny"])
        self.assertEqual(self.one("auth web 1 cap_skill"), ["deny"])
        self.assertEqual(self.one("auth voice 0 cap_lua"), ["deny"])       # the channel alone is enough

    def test_the_voice_prompt_asks_for_short_plain_speech_and_forbids_delegation(self):
        row = self.one("prompt")[0]
        info = dict(kv.split("=", 1) for kv in row.split(" "))
        self.assertEqual({k: v for k, v in info.items() if k != "len"},
                         {"one_to_three": "1", "plain_text": "1", "no_markdown": "1", "never_delegate": "1",
                          "ha_call_tool": "1"})
        self.assertLessEqual(int(info["len"]), 1024)


if __name__ == "__main__":
    unittest.main()
