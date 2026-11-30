#!/usr/bin/env python3
"""Host test for components/ma_agent/ma_agent_core.c (RTR-03, RTR-06, D-10, D-14, T-03-19, T-03-20).

The pure voice-channel core is compiled with the host C compiler (strict flags) and driven by
tools/ci/ma_agent_host/harness.c, one command per line, against a scripted fake of the ESP-Claw
side (post, receive, cancel, free). The IDF glue (worker task, claw_agent_mgr calls, authorizer
wrapper, context provider) needs the board and is covered by the pinned build, not here.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
HARNESS = HERE / "ma_agent_host" / "harness.c"
AGENT = ROOT / "components" / "ma_agent"
COMMENT_RE = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)


def code_of(path):
    """The C source with comments removed (string literals kept: none of the checks look inside one)."""
    return COMMENT_RE.sub(" ", path.read_text(encoding="utf-8"))


def body_of(code, name):
    """The brace-matched body of the definition of function `name` in `code`."""
    m = re.search(r"\b" + re.escape(name) + r"\s*\([^;{]*\)\s*\{", code)
    if m is None:
        raise AssertionError("no definition of %s" % name)
    depth, i = 1, m.end()
    while depth:
        depth += {"{": 1, "}": -1}.get(code[i], 0)
        i += 1
    return code[m.end():i - 1]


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

    def test_the_voice_channel_allows_only_the_ha_tools_web_search_and_the_screen(self):
        for group in ("cap_ha_tools", "cap_web_search", "cap_screen"):
            self.assertEqual(self.one("auth voice 1 " + group), ["allow"], group)
        for group in ("cap_agent_mgr", "cap_files", "cap_system", "cap_scheduler", "cap_session_mgr", "cap_lua",
                      "cap_skill", "cap_skill_manage", "cap_mcp_client", "cap_im_ai_create", "cap_http_request",
                      "cap_something_new", "-"):
            self.assertEqual(self.one("auth voice 1 " + group), ["deny"], group)
        self.assertEqual(self.one("auth - 1 cap_files"), ["deny"])         # a voice request id on no channel

    def test_voice_allows_cap_screen(self):
        # D-12 (plan 04-17): the voice channel may draw an agent screen, on the channel or by request id alone
        self.assertEqual(self.one("auth voice 1 cap_screen"), ["allow"])
        self.assertEqual(self.one("auth - 1 cap_screen"), ["allow"])
        self.assertEqual(self.one("auth voice 0 cap_screen"), ["allow"])
        self.assertEqual(self.one("auth web 0 cap_screen"), ["allow"])      # web chat keeps it too
        # the capability is a separate group: a near miss on voice is still denied
        for group in ("cap_screens", "cap_screen_x", "screen_show", "cap_display", "cap_lua_display"):
            self.assertEqual(self.one("auth voice 1 " + group), ["deny"], group)

    def test_the_voice_allow_list_has_exactly_three_entries_and_cap_screen_comes_from_the_define(self):
        code = code_of(AGENT / "ma_agent_core.c")
        m = re.search(r"k_voice_groups\[\]\s*=\s*\{([^}]*)\}", code)
        self.assertIsNotNone(m)
        entries = [e.strip() for e in m.group(1).split(",") if e.strip()]
        self.assertEqual(entries, ["HA_TOOLS_GROUP", '"cap_web_search"', "MA_SCREEN_GROUP_ID"])
        header = code_of(AGENT / "include" / "ma_agent_core.h")
        self.assertEqual(len(re.findall(r'#define\s+MA_SCREEN_GROUP_ID\s+"cap_screen"', header)), 1)
        self.assertEqual(code.count('"cap_screen"'), 0)                     # one literal, in the header only

    def test_the_hub_fills_the_screen_slot_only_for_a_shown_or_held_request_and_drops_a_late_one(self):
        # plan 04-17: the turn-owned timing itself (held until the answer plays, box at playback end, press
        # dismisses) is the arbiter's, host tested in test_ma_screen_host; this pins how the hub feeds it.
        code = code_of(ROOT / "components" / "ma_voice" / "ma_voice_sat.c")
        body = body_of(code, "ma_voice_sat_screen_request")
        self.assertIn("ma_arb_screen_request(&s_arb, s_rq_owner, s_rq_spec.seconds", body)
        fill = body.index("s_screen_spec = s_rq_spec")
        self.assertLess(body.index("!= MA_ARB_SCREEN_BUSY"), fill)          # a BUSY verdict never fills the slot
        self.assertLess(body.index("RQ_ABANDONED"), body.index("ma_arb_screen_request"))   # a late one returns first
        self.assertIn("ma_voice_sat_turn_playback", code_of(ROOT / "components" / "ma_voice" / "ma_voice_service.c"))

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


class CancelBackstopAndDrain(HostCase):
    def cycle(self, n, turn0=1):
        """n submit-then-cancel pairs: every request id ends up abandoned."""
        lines = []
        for i in range(n):
            lines += ["submit %d %d q" % (turn0 + i, 100 * i), "cancel %d" % (turn0 + i)]
        return lines

    def test_cancel_in_flight_cancels_once_emits_no_reply_and_keeps_the_id_for_draining(self):
        rows = self.script(["init 200", "submit 4 1000 q", "cancel 4", "step 1100", "stats", "inflight"])
        self.assertEqual(rows[2], ["cancel:7A000001", "ok"])
        self.assertEqual(rows[3], ["rx:7A000001:w0:none", "none"])         # polled with a zero wait, no event
        st = self.stats(rows[4])
        self.assertEqual((st["cancelled"], st["abandoned"], st["replied"], st["errors"]), ("1", "1", "0", "0"))
        self.assertEqual(rows[5], ["0"])

    def test_a_response_for_an_abandoned_id_is_freed_even_30_seconds_later_and_emits_nothing(self):
        rows = self.script(["init 200", "submit 4 1000 q", "cancel 4", "step 1100", "resp 7A000001 ok too late",
                            "step 31100", "step 31300", "stats"])
        self.assertEqual(rows[5], ["rx:7A000001:w0:got", "free:7A000001", "none"])
        self.assertEqual(rows[6], ["none"])                                # drained: nothing is polled any more
        st = self.stats(rows[7])
        self.assertEqual((st["drained"], st["abandoned"], st["replied"]), ("1", "0", "0"))

    def test_four_abandoned_ids_are_all_drained_over_later_steps(self):
        rows = self.script(["init 200"] + self.cycle(4) + ["stats", "resp 7A000002 err gone", "step 500",
                                                           "resp 7A000001 ok a", "resp 7A000004 ok b", "step 600",
                                                           "step 700", "resp 7A000003 okempty", "step 800", "stats"])
        self.assertEqual(self.stats(rows[9])["abandoned"], "4")
        self.assertIn("free:7A000002", rows[11])
        self.assertEqual([c for c in rows[14] if c.startswith("free:")], ["free:7A000001", "free:7A000004"])
        self.assertIn("free:7A000003", rows[17])
        last = self.stats(rows[18])
        self.assertEqual((last["drained"], last["abandoned"], last["drain_lost"], last["replied"]),
                         ("4", "0", "0", "0"))

    def test_a_ninth_abandoned_id_is_counted_as_drain_lost_and_not_tracked(self):
        rows = self.script(["init 200"] + self.cycle(9) + ["stats"])
        st = self.stats(rows[-1])
        self.assertEqual((st["cancelled"], st["abandoned"], st["drain_lost"]), ("9", "8", "1"))
        # the lost id (the ninth request) is never polled: its late response stays where it is
        more = self.script(["init 200"] + self.cycle(9) + ["resp 7A000009 ok x", "step 5000", "stats"])
        self.assertNotIn("free:7A000009", more[-2])
        self.assertEqual(self.stats(more[-1])["drained"], "0")

    def test_the_backstop_cancels_at_16_seconds_and_emits_one_timeout_error(self):
        rows = self.script(["init 200", "submit 6 1000 q", "step 16999", "step 17000", "step 17200", "stats",
                            "resp 7A000001 ok late", "step 40000", "inflight"])
        self.assertEqual(rows[2], ["rx:7A000001:w200:none", "none"])
        self.assertEqual(rows[3], ["rx:7A000001:w200:none", "cancel:7A000001", "event:turn=6:error:TIMEOUT"])
        self.assertEqual(rows[4], ["rx:7A000001:w0:none", "none"])         # no second timeout
        st = self.stats(rows[5])
        self.assertEqual((st["cancelled"], st["errors"], st["abandoned"]), ("1", "1", "1"))
        self.assertEqual(rows[7], ["rx:7A000001:w0:got", "free:7A000001", "none"])   # the late reply is drained

    def test_an_answer_that_lands_at_the_backstop_is_a_reply_not_a_timeout(self):
        rows = self.script(["init 200", "submit 6 1000 q", "resp 7A000001 ok just in time", "step 17000"])
        self.assertEqual(rows[3][-1], "event:turn=6:reply:just in time")

    def test_a_cancel_for_a_turn_that_is_not_in_flight_does_nothing(self):
        rows = self.script(["init 200", "cancel 4", "submit 5 0 q", "cancel 4", "inflight", "stats"])
        self.assertEqual(rows[1], ["ok"])
        self.assertEqual(rows[3], ["ok"])                                  # no cancel call for another turn
        self.assertEqual(rows[4], ["7A000001"])
        self.assertEqual(self.stats(rows[5])["cancelled"], "0")

    def test_a_worker_restart_cancels_the_request_in_flight_and_drains_it_without_an_event(self):
        rows = self.script(["init 200", "submit 4 0 q", "restart", "inflight", "resp 7A000001 ok x", "step 100"])
        self.assertEqual(rows[2], ["cancel:7A000001", "ok"])
        self.assertEqual(rows[3], ["0"])
        self.assertEqual(rows[5], ["rx:7A000001:w0:got", "free:7A000001", "none"])

    def test_a_request_the_glue_posted_under_its_own_id_is_followed_and_drained_by_that_id(self):
        rows = self.script(["init 200", "submit 4 0 q", "adopt 5", "resp 5 ok adopted", "step 10", "submit 5 20 q",
                            "adopt 6", "cancel 5", "resp 6 ok x", "step 30"])
        self.assertEqual(rows[4][-1], "event:turn=4:reply:adopted")
        self.assertEqual(rows[7], ["cancel:6", "ok"])
        self.assertEqual(rows[9], ["rx:6:w0:got", "free:6", "none"])


class PolicyInstalledBeforeAnyRequest(unittest.TestCase):
    """Review WR-02: the per-channel authorizer must not depend on ma_voice_service_start succeeding.

    It is installed from the .reg of cap_ha_tools, which app_capabilities_init runs inside
    app_claw_start after claw_cap_init and before the root core, the event router, the scheduler and
    the CLI start. The IDF calls cannot run on the host, so the order is checked in the source."""

    @classmethod
    def setUpClass(cls):
        cls.main = code_of(ROOT / "main" / "main.c")
        cls.agent = code_of(AGENT / "ma_agent.c")
        cls.claw = code_of(ROOT / "components" / "app_claw" / "app_claw.c")
        cls.caps = code_of(ROOT / "components" / "app_claw" / "app_capabilities.c")

    def test_main_registers_the_ha_tools_group_through_the_policy_installer(self):
        blocks = [b for b in re.finditer(r"app_capabilities_register_external_group\(.*?\}\)\)", self.main, re.S)
                  if "MA_HA_TOOLS_GROUP_ID" in b.group(0)]
        self.assertEqual(len(blocks), 1)
        block = blocks[0]
        self.assertIn(".reg = ma_agent_register_ha_tools,", block.group(0))
        self.assertNotIn("ma_ha_tools_app_register", self.main)   # no path registers the group bare
        self.assertLess(block.start(), self.main.index("app_claw_start(s_claw_config"))
        self.assertLess(self.main.index("app_claw_start(s_claw_config"), self.main.index("ma_voice_service_start("))
        self.assertRegex(self.main, r"ESP_ERROR_CHECK\(app_claw_start\(")   # a policy failure is fatal

    def test_the_installer_puts_the_authorizer_in_before_the_group_exists(self):
        reg = body_of(self.agent, "ma_agent_register_ha_tools")
        self.assertLess(reg.index("ma_agent_install_policy()"), reg.index("ma_ha_tools_app_register("))
        self.assertRegex(reg, r"if \(err != ESP_OK\) \{\s*return err;")   # no group without the policy
        pol = body_of(self.agent, "ma_agent_install_policy")
        for hook in ("claw_cap_set_llm_authorizer(llm_authorizer", "app_claw_set_voice_context_hook(",
                     "ma_ha_tools_set_observer(tool_line"):
            self.assertIn(hook, pol)
        self.assertEqual(self.agent.count("claw_cap_set_llm_authorizer("), 1)   # installed in one place only

    def test_the_worker_start_does_not_own_the_policy_but_still_ensures_it(self):
        start = body_of(self.agent, "ma_agent_start")
        self.assertNotIn("claw_cap_set_llm_authorizer", start)
        self.assertLess(start.index("ma_agent_install_policy()"), start.index("xTaskCreate"))

    def test_no_other_component_installs_or_clears_an_authorizer(self):
        for path in list((ROOT / "components").rglob("*.c")) + list((ROOT / "main").rglob("*.c")):
            if path == AGENT / "ma_agent.c":
                continue
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertNotIn("claw_cap_set_llm_authorizer(", code_of(path))

    def test_the_group_registration_runs_before_any_request_source_starts(self):
        init = body_of(self.caps, "app_capabilities_init")
        self.assertLess(init.index("claw_cap_init()"), init.index("app_cap_register_entry("))
        self.assertLess(init.index("app_cap_register_entry("), init.index("claw_cap_start_all()"))
        start = body_of(self.claw, "app_claw_start")
        caps_at = start.index("app_capabilities_init(")
        for later in ("claw_agent_mgr_init(", "claw_event_router_start()", "cap_scheduler_start()",
                      "app_claw_cli_start("):
            self.assertLess(caps_at, start.index(later), later)


if __name__ == "__main__":
    unittest.main()
