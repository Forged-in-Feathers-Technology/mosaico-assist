#!/usr/bin/env python3
"""Host test for components/ma_voice (the push-to-talk turn core, VOX-01..06, CFG-04, HA-02, UI-02).

The real sources are compiled with the host C compiler and driven through tools/ci/ma_voice_host/
harness.c on a fake clock: no sound, no socket, no Home Assistant, no board. The script format and
the action lines are described at the top of the harness.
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
COMP = ROOT / "components" / "ma_voice"
HARNESS = HERE / "ma_voice_host" / "harness.c"
PROTO = ROOT / "components" / "ma_ha_proto"
CJSON = HERE / "ma_host" / "cjson"
SOURCES = [COMP / "ma_voice_core.c", COMP / "ma_router.c", COMP / "ma_reply.c", PROTO / "ma_ha_msg.c", PROTO / "ma_ha_util.c"]
INCLUDES = [COMP / "include", ROOT / "components" / "ma_tone" / "include", PROTO / "include", CJSON]

ACTION = re.compile(r'^A t=(\d+) turn=(\d+) (\w+)(?: (.*))?$')
VIEW = re.compile(r'state=(?P<state>\w+) muted=(?P<muted>\d) link=(?P<link>\d) err=(?P<err>\w+) blink=(?P<blink>\d) '
                  r'clear=(?P<clear>\d) origin=(?P<origin>\w+) prompt=(?P<prompt>\d) ans=(?P<ans>\w+) '
                  r'handoff=(?P<handoff>\d) tools=(?P<tools>\d+) first=(?P<first>\S+) last=(?P<last>\S+) '
                  r'req="(?P<req>.*?)" resp="(?P<resp>.*)"$')
CONVERSATION = re.compile(r'^"(.*)" agent=(\S*) conv=(\S*)$')


def compile_harness(out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    cjson_obj = Path(out).parent / "cJSON.o"
    # cJSON is third-party code kept byte for byte: it is built without the strict flags.
    done = subprocess.run([cc, "-std=gnu11", "-O1", "-w", "-I", str(CJSON), "-c", str(CJSON / "cJSON.c"),
                           "-o", str(cjson_obj)], capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("cJSON compile failed:\n%s%s" % (done.stdout, done.stderr))
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow"]
    for inc in INCLUDES:
        cmd += ["-I", str(inc)]
    cmd += [*map(str, SOURCES), str(HARNESS), str(cjson_obj), "-lm", "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


class Result:
    def __init__(self, text):
        self.lines = text.splitlines()
        self.acts = []      # (t, turn, kind, rest)
        self.malat = []
        self.cnt = {}
        self.mapriv = None
        self.fwd = []
        self.routes = []    # (route, fail) from every CONV_JSON
        self.inturn = []    # every INTURN line, in order
        self.asks = []      # every ASK line (1 when ma_voice_core_ha_ask took the question)
        for ln in self.lines:
            m = ACTION.match(ln)
            if m:
                self.acts.append((int(m.group(1)), int(m.group(2)), m.group(3), m.group(4) or ""))
            elif ln.startswith("MALAT "):
                self.malat.append(ln)
            elif ln.startswith("CNT "):
                self.cnt = {k: int(v) for k, v in (kv.split("=") for kv in ln.split()[1:])}
            elif ln.startswith("MAPRIV "):
                self.mapriv = ln
            elif ln.startswith("ROUTE "):
                kv = dict(x.split("=") for x in ln.split()[1:])
                self.routes.append((int(kv["route"]), int(kv["fail"])))
            elif ln.startswith("INTURN "):
                self.inturn.append(int(ln.split()[1]))
            elif ln.startswith("ASK "):
                self.asks.append(int(ln.split()[1]))
            elif ln.startswith("F t="):
                self.fwd.append(ln.endswith("fwd=1"))

    @staticmethod
    def compact(act):
        t, turn, kind, rest = act
        if kind == "VIEW":
            v = VIEW.match(rest)
            return "VIEW(%s)" % v.group("state")
        if kind == "SEND_CONVERSATION":
            return "SEND_CONVERSATION(%s)" % CONVERSATION.match(rest).group(1)
        if kind in ("PLAY_TONE", "SEND_RUN_TTS", "HANDOFF_AGENT", "SEND_ANSWER"):
            return "%s(%s)" % (kind, rest.strip('"'))
        if kind == "PLAY_URL":
            return "PLAY_URL"
        return kind

    def view(self, act):
        m = VIEW.match(act[3])
        return {"state": m.group("state"), "muted": m.group("muted") == "1", "link": m.group("link") == "1",
                "err": m.group("err"), "blink": m.group("blink") == "1", "clear": m.group("clear") == "1",
                "origin": m.group("origin"), "prompt": m.group("prompt") == "1", "ans": m.group("ans"),
                "handoff": m.group("handoff") == "1", "tools": int(m.group("tools")), "first": m.group("first"),
                "last": m.group("last"), "req": m.group("req"), "resp": m.group("resp")}

    def conversation(self, act):
        """(text, agent_id, conversation_id) of a SEND_CONVERSATION action."""
        return CONVERSATION.match(act[3]).groups()

    def kinds(self, since=0):
        return [self.compact(a) for a in self.acts if a[0] >= since]

    def where(self, kind):
        return [a for a in self.acts if a[2] == kind]


class VoiceBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_voice_host"
        compile_harness(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_script(self, script):
        path = Path(self.tmp.name) / "script.txt"
        path.write_text(script.strip("\n") + "\n", encoding="utf-8")
        done = subprocess.run([str(self.binary), "run", str(path)], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return Result(done.stdout)


HAPPY = """
link 1 0
press 0
tone_done LISTEN 160
tick 200
event RUN_STARTED 210 4 1
frame 220 1000
frame 240 1000
frame 260 1000
frame 280 1000
frame 300 1000
frame 320 1000
frame 340 1000
frame 360 1000
frame 380 1000
frame 400 1000
event VAD_END 2380
event STT_TEXT 2500 turn on the lamp
event RUN_END 2501
event CONV_RESULT 2680 action_done - Turned on the lamp
event TTS_URL 2890 /api/tts_proxy/x.mp3
event PLAYBACK_STARTED 3260
event PLAYBACK_DONE 4800
"""


class HappyPath(VoiceBase):
    def test_a_whole_turn_runs_in_the_agreed_order(self):
        r = self.run_script(HAPPY)
        first = next(a for a in r.acts if a[2] == "SEND_RUN_STT")
        # everything from the press on (the link-up view before it is not part of the turn)
        kinds = [r.compact(a) for a in r.acts[r.acts.index(first) - 2:]]
        self.assertEqual(kinds, [
            "VIEW(listening)", "PLAY_TONE(LISTEN)", "SEND_RUN_STT", "OPEN_CAPTURE", "CLOSE_CAPTURE",
            "SEND_END_OF_AUDIO", "PLAY_TONE(END)", "VIEW(thinking)", "VIEW(thinking)",
            "SEND_CONVERSATION(turn on the lamp)", "SEND_RUN_TTS(Turned on the lamp)", "VIEW(thinking)",
            "PLAY_URL", "VIEW(speaking)", "VIEW(idle)"])

    def test_the_chime_is_never_streamed_capture_opens_after_tone_plus_guard(self):
        r = self.run_script(HAPPY)
        (t, _, _, _), = r.where("OPEN_CAPTURE")
        self.assertEqual(t, 200)
        # a tick before the guard has run out opens nothing
        r = self.run_script("link 1 0\npress 0\ntone_done LISTEN 160\ntick 199\n")
        self.assertEqual(r.where("OPEN_CAPTURE"), [])
        self.assertEqual(r.cnt["opens"], 0)

    def test_the_malat_line_is_exactly_the_agreed_one(self):
        r = self.run_script(HAPPY)
        self.assertEqual(r.malat, ["MALAT turn=1 outcome=ok press=0 capture_open=200 eos=2380 stt_end=2500 "
                                   "conv_end=2680 tts_url=2890 first_audio=3260 idle=4800 brain=none brain_end=-"])

    def test_the_mapriv_line_and_counters(self):
        r = self.run_script(HAPPY)
        self.assertEqual(r.mapriv, "MAPRIV boot_s=300 presses=1 turns=1 subscriber_opens=1 frames_sent=10")
        self.assertEqual(r.fwd, [True] * 10)

    def test_the_views_carry_the_texts(self):
        r = self.run_script(HAPPY)
        views = [r.view(a) for a in r.where("VIEW")]
        self.assertEqual(views[-1]["req"], "turn on the lamp")
        self.assertEqual(views[-1]["resp"], "Turned on the lamp")
        self.assertFalse(views[-1]["clear"])
        self.assertEqual(views[-1]["state"], "idle")


class Router(VoiceBase):
    def route(self, speech, rtype, code, *brain):
        done = subprocess.run([str(self.binary), "route", speech, rtype, code, *brain], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_only_the_structured_miss_hands_off(self):
        # (speech, type, code, expected route) with brain claw ready
        for speech, rtype, code, want in [
                ("Turned on the lamp", "action_done", "-", "0"),
                ("Sorry, I couldn't understand that", "error", "no_intent_match", "1"),
                ("", "error", "no_valid_targets", "1"), ("x", "error", "failed_to_handle", "0"),
                ("x", "error", "No_Valid_Targets", "0"), ("x", "error", "no_valid_targets ", "0"),
                ("x", "query_answer", "no_valid_targets", "0"),
                ("x", "error", "No_Intent_Match", "0"), ("x", "Error", "no_intent_match", "0"),
                ("x", "action_done", "no_intent_match", "0"), ("x", "error", "no_intent_match ", "0")]:
            self.assertEqual(self.route(speech, rtype, code), want, (speech, rtype, code))

    def test_the_decision_never_reads_the_speech(self):
        for speech in ("", "Sorry, I couldn't understand that", "I did not understand", "no_intent_match"):
            self.assertEqual(self.route(speech, "error", "no_intent_match"), "1", speech)
            self.assertEqual(self.route(speech, "error", "failed_to_handle"), "0", speech)
            self.assertEqual(self.route(speech, "error", "no_valid_targets"), "1", speech)

    def test_the_brain_rules(self):
        miss = ("x", "error", "no_intent_match")
        for brain, want in [(("off", "-", "-", "1"), "3"), (("claw", "-", "-", "0"), "3"), (("claw", "-", "-", "1"), "1"),
                            (("ha", "conv.x", "-", "0"), "2"), (("ha", "-", "-", "0"), "3"),
                            (("ha", "conversation.home_assistant", "-", "0"), "3"),
                            (("auto", "-", "conv.y", "0"), "2"), (("auto", "-", "-", "1"), "3"),
                            (("auto", "-", "conversation.home_assistant", "0"), "3")]:
            self.assertEqual(self.route(*miss, *brain), want, brain)

    def test_brain_ha_with_no_agent_chosen_uses_the_first_agent_ha_lists(self):
        # WR-03: ma_ha_cfg.h and ma_ha_web_json.c document "" as "the first agent HA lists"
        for code, none_left in (("no_intent_match", "3"), ("no_valid_targets", "0")):
            miss = ("x", "error", code)
            for brain, want in [(("ha", "-", "-", "0", "conv.first"), "2"),
                                (("ha", "-", "conv.auto", "0", "conv.first"), "2"),
                                (("ha", "conv.x", "-", "0", "conv.first"), "2"),
                                (("ha", "-", "-", "0", "-"), none_left),
                                (("ha", "conversation.home_assistant", "-", "0", "conv.first"), none_left),
                                (("auto", "-", "-", "0", "conv.first"), none_left),
                                (("off", "-", "-", "0", "conv.first"), none_left)]:
                self.assertEqual(self.route(*miss, *brain), want, (code, brain))

    def test_a_device_miss_goes_to_a_brain_and_is_spoken_by_ha_when_none_can_answer(self):
        # D-01 amended: no_valid_targets takes a brain like a miss; where a miss would FAIL, HA speaks
        miss = ("x", "error", "no_valid_targets")
        for brain, want in [(("off", "-", "-", "1"), "0"), (("claw", "-", "-", "0"), "0"), (("claw", "-", "-", "1"), "1"),
                            (("ha", "conv.x", "-", "0"), "2"), (("ha", "-", "-", "0"), "0"),
                            (("ha", "conversation.home_assistant", "-", "0"), "0"),
                            (("auto", "-", "conv.y", "0"), "2"), (("auto", "-", "-", "1"), "0"),
                            (("auto", "-", "conversation.home_assistant", "0"), "0")]:
            self.assertEqual(self.route(*miss, *brain), want, brain)


# ---- scripts that bring a turn to a given state; each ends with the clock at T ----
LINK = "link 1 0\n"
TONE = "press 0\ntone_done LISTEN 160\ntick 200\nevent RUN_STARTED 210 4 1\n"          # listening, T=210
ENDED = TONE + "event VAD_END 2380\n"                                                   # ending, T=2380
TEXT = ENDED + "event STT_TEXT 2500 hello\n"                                            # thinking, T=2500
CONV = TEXT + "event RUN_END 2501\n"                                                    # conversation sent
TTS = CONV + "event CONV_RESULT 2680 action_done - Okay\n"                              # tts run requested
URL = TTS + "event RUN_STARTED 2700 9 2\nevent TTS_URL 2890 /x.mp3\n"                  # speaking
PLAYING = URL + "event PLAYBACK_STARTED 3260\n"
STATES = [("tone_in", "press 0\n", 50), ("listening", TONE, 300), ("ending", ENDED, 2400), ("thinking", TTS, 2700),
          ("speaking", PLAYING, 3300)]


def kinds_from(r, t):
    return [r.compact(a) for a in r.acts if a[0] >= t]


class Cancel(VoiceBase):
    def check_cancel(self, name, prefix, t, cancel):
        r = self.run_script(LINK + prefix + cancel % t)
        after = kinds_from(r, t)
        self.assertEqual(after.count("SEND_UNSUBSCRIBE"), 1 if name != "ending_after_run" else 0, name)
        self.assertEqual(after.count("CLOSE_CAPTURE"), 1 if name == "listening" else 0, name)
        self.assertEqual(after.count("STOP_PLAYBACK"), 1 if name == "speaking" else 0, name)
        self.assertNotIn("PLAY_TONE(END)", after)
        self.assertNotIn("PLAY_TONE(ERROR)", after)  # a cancel is silent
        self.assertEqual(after[-1], "VIEW(idle)")
        v = r.view([a for a in r.acts if a[2] == "VIEW"][-1])
        self.assertTrue(v["clear"], name)
        self.assertIn("outcome=cancel", r.malat[-1], name)
        self.assertEqual(r.cnt["cancels"], 1)
        self.assertEqual(r.cnt["turns"], 1)  # D-06: the press that cancels never starts a new turn

    def test_press_cancels_in_every_turn_state(self):
        for name, prefix, t in STATES:
            with self.subTest(name):
                self.check_cancel(name, prefix, t, "press %d\n")

    def test_tap_cancels_the_same_way(self):
        for name, prefix, t in STATES:
            with self.subTest(name):
                self.check_cancel(name, prefix, t, "tap %d\n")

    def test_tap_never_starts_a_turn_and_is_silent_when_idle_muted_or_in_error(self):
        for script, quiet_from in ((LINK + "tap 10\n", 10), (LINK + "mute 1 0\ntap 10\n", 10),
                                   (LINK + "press 0\ntick 5000\ntap 5100\n", 5100)):  # the last: error view
            r = self.run_script(script)
            self.assertEqual([a for a in r.acts if a[0] >= quiet_from], [])
            self.assertEqual(r.where("OPEN_CAPTURE"), [])
        r = self.run_script(LINK + "tap 10\ntap 20\n")
        self.assertEqual((r.cnt["turns"], r.cnt["cancels"]), (0, 0))

    def test_two_cancels_in_a_row_send_one_unsubscribe_and_a_cancel_while_idle_is_silent(self):
        r = self.run_script(LINK + TONE + "press 300\ntap 310\ntap 320\n")
        self.assertEqual(len(r.where("SEND_UNSUBSCRIBE")), 1)
        self.assertEqual(r.cnt["turns"], 1)
        r = self.run_script(LINK + TONE + "tap 300\ntap 310\ntap 320\n")
        self.assertEqual(len(r.where("SEND_UNSUBSCRIBE")), 1)
        self.assertEqual([a for a in r.acts if a[0] >= 310], [])

    def test_stale_events_after_a_cancel_are_dropped_and_counted_and_never_converse(self):
        r = self.run_script(LINK + TEXT + "tap 2510\nevent RUN_END 2520\nevent CONV_RESULT 2530 action_done - Okay\n"
                            "event TTS_URL 2540 /x.mp3\n")
        after = kinds_from(r, 2520)
        self.assertEqual(after, [])
        self.assertNotIn("SEND_CONVERSATION", [r.compact(a) for a in r.acts])
        self.assertEqual(r.cnt["stale"], 3)

    def test_events_of_an_older_turn_are_dropped_in_a_newer_turn(self):
        r = self.run_script(LINK + TONE + "tap 300\npress 400\nturn 1\nevent STT_TEXT 410 old\nturn 1\nevent VAD_END 420\n")
        self.assertEqual(r.cnt["stale"], 2)
        self.assertEqual([a for a in r.acts if a[0] >= 410], [])

    def test_stop_playback_precedes_any_play_url_of_a_later_turn(self):
        later = ("tap 3300\npress 3400\ntone_done LISTEN 3560\ntick 3600\nevent RUN_STARTED 3610 5 1\n"
                 "event VAD_END 3700\nevent STT_TEXT 3800 again\nevent RUN_END 3810\n"
                 "event CONV_RESULT 3900 action_done - Okay\nevent TTS_URL 3950 /y.mp3\n")
        r = self.run_script(LINK + PLAYING + later)
        kinds = [a[2] for a in r.acts]
        self.assertLess(kinds.index("STOP_PLAYBACK"), len(kinds) - 1 - kinds[::-1].index("PLAY_URL"))
        self.assertEqual(len(r.where("PLAY_URL")), 2)
        self.assertEqual([a[1] for a in r.where("PLAY_URL")], [1, 2])


class MutePressLink(VoiceBase):
    def test_press_while_muted_only_blinks_the_icon(self):
        r = self.run_script(LINK + "mute 1 0\npress 100\n")
        acts = [a for a in r.acts if a[0] == 100]
        self.assertEqual([a[2] for a in acts], ["VIEW"])
        v = r.view(acts[0])
        self.assertTrue(v["blink"] and v["muted"] and v["state"] == "idle")
        self.assertEqual(r.cnt["turns"], 0)

    def test_press_with_the_link_down_plays_the_error_tone_and_starts_nothing(self):
        r = self.run_script("press 100\n")
        self.assertEqual([r.compact(a) for a in r.acts], ["PLAY_TONE(ERROR)"])
        self.assertEqual(r.cnt["turns"], 0)
        self.assertEqual(r.cnt["presses"], 1)

    def test_mute_while_listening_cancels_first_and_shows_muted(self):
        r = self.run_script(LINK + TONE + "mute 1 300\npress 400\n")
        after = [a for a in r.acts if a[0] == 300]
        self.assertEqual([a[2] for a in after], ["CLOSE_CAPTURE", "SEND_UNSUBSCRIBE", "VIEW"])
        v = r.view(after[-1])
        self.assertTrue(v["muted"] and v["clear"] and v["state"] == "idle")
        self.assertIn("outcome=cancel", r.malat[-1])
        self.assertEqual(r.cnt["turns"], 1)  # the press at 400 only blinked

    def test_mute_while_thinking_or_speaking_waits_for_idle(self):
        for prefix, t in ((TEXT, 2600), (PLAYING, 3300)):
            r = self.run_script(LINK + prefix + "mute 1 %d\nmute 1 %d\n" % (t, t + 5))
            self.assertEqual([a for a in r.acts if a[0] >= t], [], "the turn must go on")
        r = self.run_script(LINK + PLAYING + "mute 1 3300\nevent PLAYBACK_DONE 4800\n")
        v = r.view([a for a in r.acts if a[2] == "VIEW"][-1])
        self.assertTrue(v["muted"] and v["state"] == "idle")
        self.assertIn("outcome=ok", r.malat[-1])

    def test_mute_twice_equals_once_and_unmute_shows_idle(self):
        r = self.run_script(LINK + "mute 1 10\nmute 1 20\nmute 0 30\nmute 0 40\n")
        views = [(a[0], r.view(a)) for a in r.acts if a[0] >= 10 and a[2] == "VIEW"]
        self.assertEqual([(t, v["muted"], v["state"]) for t, v in views], [(10, True, "idle"), (30, False, "idle")])

    def test_unmute_before_the_turn_ends_cancels_the_pending_mute(self):
        r = self.run_script(LINK + PLAYING + "mute 1 3300\nmute 0 3400\nevent PLAYBACK_DONE 4800\n")
        self.assertFalse(r.view([a for a in r.acts if a[2] == "VIEW"][-1])["muted"])

    def test_link_loss_aborts_the_turn_with_the_error_tone_and_no_unsubscribe(self):
        r = self.run_script(LINK + TONE + "link 0 300\n")
        after = [a for a in r.acts if a[0] == 300]
        self.assertEqual([r.compact(a) for a in after], ["CLOSE_CAPTURE", "PLAY_TONE(ERROR)", "VIEW(idle)"])
        self.assertFalse(r.view(after[-1])["link"])
        self.assertEqual(r.where("SEND_UNSUBSCRIBE"), [])


class Timers(VoiceBase):
    def test_listening_is_capped_at_20_s_after_capture_opens(self):
        r = self.run_script(LINK + TONE + "tick 20199\ntick 20200\n")
        self.assertEqual([r.compact(a) for a in r.acts if a[0] == 20199], [])
        self.assertEqual([r.compact(a) for a in r.acts if a[0] == 20200],
                         ["CLOSE_CAPTURE", "SEND_END_OF_AUDIO", "PLAY_TONE(END)", "VIEW(thinking)"])

    def test_no_terminal_event_ends_with_too_long_20_s_after_end_of_audio(self):
        r = self.run_script(LINK + TONE + "tick 20200\ntick 40199\ntick 40200\n")
        self.assertEqual([a for a in r.acts if a[0] == 40199], [])
        after = [a for a in r.acts if a[0] == 40200]
        self.assertEqual([r.compact(a) for a in after], ["SEND_UNSUBSCRIBE", "PLAY_TONE(ERROR)", "VIEW(idle)"])
        self.assertEqual(r.view(after[-1])["err"], "too_long")
        self.assertIn("outcome=error_too_long", r.malat[-1])

    def test_no_run_start_within_5_s_is_ha_unreachable_and_capture_never_opens(self):
        r = self.run_script(LINK + "press 0\ntone_done LISTEN 160\ntick 4999\ntick 5000\n")
        self.assertEqual([a[0] for a in r.where("OPEN_CAPTURE")], [4999])  # the first tick: HA gets no more chance
        late = [a for a in r.acts if a[0] == 5000]
        self.assertEqual([a[2] for a in late], ["CLOSE_CAPTURE", "SEND_UNSUBSCRIBE", "PLAY_TONE", "VIEW"])
        self.assertEqual(r.view(late[-1])["err"], "ha_unreachable")
        r = self.run_script(LINK + "press 0\ntick 5000\n")  # nothing ever opened here
        self.assertEqual(r.where("OPEN_CAPTURE"), [])
        self.assertEqual(r.cnt["opens"], 0)

    def test_a_reply_that_never_starts_playing_fails_after_20_s(self):
        r = self.run_script(LINK + URL + "tick 22889\ntick 22890\n")
        self.assertEqual([a for a in r.acts if a[0] == 22889], [])
        after = [r.compact(a) for a in r.acts if a[0] == 22890]
        self.assertEqual(after, ["STOP_PLAYBACK", "SEND_UNSUBSCRIBE", "PLAY_TONE(ERROR)", "VIEW(idle)"])


class Errors(VoiceBase):
    def check_error(self, script, t, err, outcome, extra=None):
        r = self.run_script(LINK + script)
        after = [a for a in r.acts if a[0] == t]
        kinds = [r.compact(a) for a in after]
        self.assertIn("PLAY_TONE(ERROR)", kinds)
        self.assertNotIn("SEND_RUN_TTS", [a[2] for a in after])  # D-18a: no TTS round trip for an error
        v = r.view([a for a in after if a[2] == "VIEW"][-1])
        self.assertEqual((v["err"], v["state"]), (err, "idle"))
        self.assertIn("outcome=" + outcome, r.malat[-1])
        return r, v

    def test_empty_or_blank_transcript_is_nothing_heard(self):
        for text in ("", "   "):
            self.check_error(ENDED + "event STT_TEXT 2500 %s\n" % text, 2500, "nothing_heard", "error_nothing_heard")

    def test_an_empty_run_end_is_nothing_heard(self):
        self.check_error(ENDED + "event RUN_END 2500\n", 2500, "nothing_heard", "error_nothing_heard")

    def test_blank_speech_skips_tts_and_ends_quietly(self):
        for speech in ("", "  "):
            r = self.run_script(LINK + CONV + "event CONV_RESULT 2680 error failed_to_handle %s\n" % speech)
            self.assertEqual(r.where("SEND_RUN_TTS"), [])
            after = [r.compact(a) for a in r.acts if a[0] == 2680]
            self.assertEqual(after, ["VIEW(idle)"])
            self.assertIn("outcome=ok", r.malat[-1])

    def test_a_tts_run_that_ends_without_a_url_is_a_reply_audio_failure(self):
        r, v = self.check_error(TTS + "event RUN_STARTED 2700 9 2\nevent RUN_END 2800\n", 2800,
                                "reply_audio_failed", "error_reply_audio_failed")
        self.assertEqual(r.where("SEND_UNSUBSCRIBE"), [])  # HA ended the run itself
        self.assertEqual(v["resp"], "Okay")  # the response caption stays

    def test_playback_failure_keeps_the_response_text(self):
        r, v = self.check_error(URL + "event PLAYBACK_FAILED 3000\n", 3000, "reply_audio_failed",
                                "error_reply_audio_failed")
        self.assertEqual((v["resp"], v["clear"]), ("Okay", False))

    def test_run_error_codes(self):
        self.check_error(TONE + "event RUN_ERROR 400 stt-no-text-recognized\n", 400, "nothing_heard",
                         "error_nothing_heard")
        r, _ = self.check_error(TONE + "event RUN_ERROR 400 intent-failed\n", 400, "pipeline_error",
                                "error_pipeline_error")
        self.assertEqual(r.where("SEND_UNSUBSCRIBE"), [])

    def test_busy_reports_busy_without_closing_a_capture_that_never_opened(self):
        r, _ = self.check_error(TONE.split("event RUN_STARTED")[0] + "event BUSY 210\n", 210, "busy", "error_busy")
        self.assertEqual(r.where("CLOSE_CAPTURE"), [])

    def test_an_error_view_does_not_block_the_next_press(self):
        r = self.run_script(LINK + ENDED + "event STT_TEXT 2500\npress 3000\n")
        self.assertEqual(r.cnt["turns"], 2)


class Privacy(VoiceBase):
    def test_vox_05_no_capture_while_speaking(self):
        r = self.run_script(LINK + PLAYING + "tone_done LISTEN 3300\ntick 3400\ntick 9000\nevent VAD_END 9001\n")
        self.assertEqual(len(r.where("OPEN_CAPTURE")), 1)  # the one before PLAY_URL
        self.assertEqual([r.compact(a) for a in r.acts if a[0] >= 3300], [])

    def fuzz(self, seed, presses, count=1500):
        done = subprocess.run([str(self.binary), "fuzz", str(seed), str(count), str(presses)], capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return {k: int(v) for k, v in (kv.split("=") for kv in done.stdout.split()[1:])}

    def test_vox_02_leg_b_no_press_never_opens_the_capture_subscriber(self):
        for seed in range(1, 201):
            k = self.fuzz(seed, 0)
            self.assertEqual((k["subscriber_opens"], k["turns"], k["presses"], k["frames"], k["violations"]),
                             (0, 0, 0, 0, 0), seed)
            self.assertGreater(k["stale"], 0, "the fuzz must have thrown events at the core")

    def test_with_presses_opens_never_exceed_turns_and_nothing_breaks_half_duplex(self):
        played = opened = 0
        for seed in range(1, 51):
            k = self.fuzz(seed, 1)
            self.assertEqual(k["violations"], 0, seed)
            self.assertLessEqual(k["subscriber_opens"], k["turns"], seed)
            played += k["played"]
            opened += k["subscriber_opens"]
        self.assertGreater(opened, 0, "the fuzz never opened a capture: it proves nothing")
        self.assertGreater(played, 0, "the fuzz never reached playback: it proves nothing")

    def test_the_counters_line_matches_the_run(self):
        r = self.run_script(LINK + TONE + "frames 220 3 1000\n")
        self.assertEqual(r.mapriv, "MAPRIV boot_s=300 presses=1 turns=1 subscriber_opens=1 frames_sent=3")


class QuickGate(VoiceBase):
    CFG = "cfg eos_mode quick\ncfg quick_rms 500\n"

    def end_time(self, r):
        ends = r.where("SEND_END_OF_AUDIO")
        return ends[0][0] if ends else None

    def test_three_speech_frames_then_400_ms_of_silence_end_the_audio(self):
        r = self.run_script(self.CFG + LINK + TONE + "frames 220 3 1000\nframes 280 20 0\n")
        self.assertEqual(self.end_time(r), 280 + 19 * 20)  # the 20th silent frame completes 400 ms
        self.assertEqual(len(r.where("CLOSE_CAPTURE")), 1)

    def test_399_ms_of_silence_is_not_enough(self):
        r = self.run_script(self.CFG + LINK + TONE + "frames 220 3 1000\nframes 280 19 0\n")
        self.assertIsNone(self.end_time(r))

    def test_a_frame_whose_rms_equals_the_threshold_is_silence(self):
        r = self.run_script(self.CFG + LINK + TONE + "frames 220 10 500\nframes 420 40 0\n")
        self.assertIsNone(self.end_time(r))  # never armed
        r = self.run_script(self.CFG + LINK + TONE + "frames 220 3 501\nframes 280 20 0\n")
        self.assertIsNotNone(self.end_time(r))

    def test_silence_alone_never_ends_the_turn_before_the_cap(self):
        r = self.run_script(self.CFG + LINK + TONE + "frames 220 200 0\n")
        self.assertIsNone(self.end_time(r))

    def test_speech_frames_must_be_consecutive_to_arm_the_gate(self):
        r = self.run_script(self.CFG + LINK + TONE + "frames 220 2 1000\nframes 260 1 0\nframes 280 2 1000\n"
                            "frames 320 40 0\n")
        self.assertIsNone(self.end_time(r))

    def test_speech_during_the_hangover_restarts_it(self):
        r = self.run_script(self.CFG + LINK + TONE + "frames 220 3 1000\nframes 280 15 0\nframes 580 1 1000\n"
                            "frames 600 19 0\n")
        self.assertIsNone(self.end_time(r))

    def test_default_mode_never_ends_the_audio_itself(self):
        r = self.run_script(LINK + TONE + "frames 220 3 1000\nframes 280 60 0\n")
        self.assertIsNone(self.end_time(r))


class Contracts(VoiceBase):
    def test_every_action_of_a_turn_carries_its_turn_id_and_captions_the_current_one(self):
        r = self.run_script(LINK + TONE + "tap 300\n" + TONE.replace("press 0", "press 1000").replace(
            "160", "1160").replace("tick 200", "tick 1200").replace("210", "1210") + "event VAD_END 3000\n"
            "event STT_TEXT 3100 second\nevent RUN_END 3101\n")
        conv = r.where("SEND_CONVERSATION")
        self.assertEqual([(a[1], r.conversation(a)) for a in conv], [(2, ("second", STEP1, ""))])
        for a in r.acts:
            if a[0] >= 1000:
                self.assertEqual(a[1], 2)

    def test_the_malat_line_marks_stages_never_reached_with_a_dash(self):
        r = self.run_script(LINK + "press 0\ntap 50\n")
        self.assertEqual(r.malat, ["MALAT turn=1 outcome=cancel press=0 capture_open=- eos=- stt_end=- conv_end=- "
                                   "tts_url=- first_audio=- idle=50 brain=none brain_end=-"])


STEP1 = "conversation.home_assistant"
# the brain verb comes first: it applies from the next press
CLAW = "brain claw - - 1\n"


class Handoff(VoiceBase):
    MISS = ("event CONV_RESULT 2680 error no_intent_match Sorry, I couldn't understand that\n")
    REPLY = "event AGENT_REPLY 3000 Try Miso.\n"

    def test_step_1_addresses_the_builtin_agent_with_no_conversation_id(self):
        r = self.run_script(LINK + TEXT + "event RUN_END 2501\n")
        self.assertEqual(r.conversation(r.where("SEND_CONVERSATION")[0]), ("hello", STEP1, ""))

    def test_a_miss_goes_to_the_agent_and_back_to_ha_tts_without_ha_s_apology(self):
        script = (CLAW + LINK + CONV + self.MISS + self.REPLY +
                  "event TTS_URL 3200 /x.mp3\nevent PLAYBACK_STARTED 3300\nevent PLAYBACK_DONE 4800\n")
        r = self.run_script(script)
        kinds = kinds_from(r, 2680)
        self.assertEqual(kinds, ["VIEW(thinking)", "HANDOFF_AGENT(hello)", "SEND_RUN_TTS(Try Miso.)", "VIEW(thinking)",
                                 "PLAY_URL", "VIEW(speaking)", "VIEW(idle)"])
        self.assertEqual(len(r.where("SEND_RUN_TTS")), 1)
        self.assertNotIn("PLAY_TONE", [a[2] for a in r.acts if a[0] >= 2680])
        views = [r.view(a) for a in r.where("VIEW") if a[0] >= 2680]
        self.assertTrue(all(v["ans"] == "agent" and v["handoff"] for v in views))
        self.assertIn("outcome=ok", r.malat[-1])

    def test_the_handoff_turn_is_in_flight_until_the_reply_and_the_view_says_so_first(self):
        r = self.run_script(CLAW + LINK + CONV + self.MISS)
        acts = [a for a in r.acts if a[0] == 2680]
        self.assertEqual([r.compact(a) for a in acts], ["VIEW(thinking)", "HANDOFF_AGENT(hello)"])
        v = r.view(acts[0])
        self.assertEqual((v["ans"], v["handoff"], v["err"]), ("agent", True, "none"))

    def test_ha_s_own_refusals_are_spoken_as_written_with_any_brain(self):
        for brain in ("claw - - 1", "ha conv.x - 0", "auto - conv.y 0", "off - - 0"):
            for code, speech in (("failed_to_handle", "Timers are not supported"),):
                r = self.run_script("brain %s\n" % brain + LINK + CONV +
                                    "event CONV_RESULT 2680 error %s %s\n" % (code, speech))
                self.assertEqual([r.compact(a) for a in r.where("SEND_RUN_TTS")], ["SEND_RUN_TTS(%s)" % speech])
                self.assertEqual(r.where("HANDOFF_AGENT"), [])
                self.assertEqual(len(r.where("SEND_CONVERSATION")), 1)  # only step 1
                self.assertEqual(r.view([a for a in r.acts if a[0] == 2680 and a[2] == "VIEW"][-1])["ans"], "ha")

    def test_a_device_miss_hands_off_with_a_brain_and_is_never_spoken_then(self):
        r = self.run_script(CLAW + LINK + CONV + "event CONV_RESULT 2680 error no_valid_targets No such device\n")
        self.assertEqual([r.compact(a) for a in r.where("HANDOFF_AGENT")], ["HANDOFF_AGENT(hello)"])
        self.assertEqual(r.where("SEND_RUN_TTS"), [])

    def test_a_device_miss_without_a_ready_brain_is_spoken_as_written(self):
        for brain in ("off - - 0", "claw - - 0", "auto - - 0", "ha - - 0"):
            r = self.run_script("brain %s\n" % brain + LINK + CONV + "event CONV_RESULT 2680 error no_valid_targets No such lamp\n")
            self.assertEqual([r.compact(a) for a in r.where("SEND_RUN_TTS")], ["SEND_RUN_TTS(No such lamp)"], brain)
            self.assertEqual(r.where("HANDOFF_AGENT"), [], brain)
            self.assertEqual(r.view([a for a in r.acts if a[0] == 2680 and a[2] == "VIEW"][-1])["ans"], "ha", brain)

    def test_a_brain_that_is_off_or_not_ready_ends_the_miss_without_speech(self):
        for brain, err in (("off - - 0", "no_brain"), ("claw - - 0", "agent_no_key"), ("auto - - 0", "no_brain"),
                           ("ha - - 0", "no_brain"), ("ha conversation.home_assistant - 0", "no_brain")):
            r = self.run_script("brain %s\n" % brain + LINK + CONV + self.MISS)
            self.assertEqual(r.where("SEND_RUN_TTS"), [], brain)
            self.assertEqual(r.where("HANDOFF_AGENT"), [], brain)
            self.assertIn("PLAY_TONE(ERROR)", kinds_from(r, 2680))
            self.assertEqual(r.view([a for a in r.where("VIEW")][-1])["err"], err, brain)
            self.assertIn("outcome=error_" + err, r.malat[-1])

    def test_without_a_brain_call_the_default_is_off_and_never_hangs(self):
        r = self.run_script(LINK + CONV + self.MISS)
        self.assertEqual(r.where("SEND_RUN_TTS"), [])
        self.assertIn("outcome=error_no_brain", r.malat[-1])


class Reply(VoiceBase):
    def trim(self, cap, text, out_size=None):
        argv = [str(self.binary), "trim", str(cap), text] + ([str(out_size)] if out_size else [])
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        n, _, got = done.stdout.rstrip("\n").partition(":")
        self.assertEqual(int(n), len(got.encode("utf-8")))
        return got

    def test_cut_at_the_last_sentence_end_before_the_cap(self):
        self.assertEqual(self.trim(20, "One. Two two two. Three three."), "One. Two two two.")
        self.assertEqual(self.trim(20, "Wow! Are you sure? Yes indeed it is."), "Wow! Are you sure?")

    def test_no_sentence_end_cuts_at_the_last_space(self):
        self.assertEqual(self.trim(12, "alpha beta gamma delta"), "alpha beta")
        self.assertEqual(self.trim(8, "abcdefghijkl"), "abcdefgh")  # no space at all: the cap itself

    def test_a_decimal_point_is_not_a_sentence_end(self):
        self.assertEqual(self.trim(12, "It is 21.5 degrees today"), "It is 21.5")

    def test_never_inside_a_utf8_sequence(self):
        # an emoji (4 bytes) and a CJK character (3 bytes) straddling the cap
        self.assertEqual(self.trim(10, "abcdefgh\U0001F600tail"), "abcdefgh")
        self.assertEqual(self.trim(10, "abcdefgh\u4e2dtail"), "abcdefgh")
        self.assertEqual(self.trim(11, "abcdefgh\u4e2dtail"), "abcdefgh\u4e2d")
        self.assertEqual(self.trim(100, "abc\U0001F600def", 7), "abc")  # the output buffer bound cuts too

    def test_cjk_full_stops_end_a_sentence(self):
        for stop in ("\u3002", "\uff01", "\uff1f"):
            self.assertEqual(self.trim(20, "\u4eca\u65e5" + stop + "\u660e\u65e5\u3082\u3044\u3044\u3067\u3059\u306d"),
                             "\u4eca\u65e5" + stop)

    def test_markers_are_removed_and_short_text_is_unchanged(self):
        self.assertEqual(self.trim(300, "**Hello** `there` ### friend"), "Hello there  friend")
        self.assertEqual(self.trim(300, "Short and sweet."), "Short and sweet.")
        self.assertEqual(self.trim(16, "Short and sweet."), "Short and sweet.")  # exactly at the cap
        self.assertEqual(self.trim(300, "***"), "")

    def test_trailing_spaces_go(self):
        self.assertEqual(self.trim(6, "abc   def ghi"), "abc")


class FollowUp(VoiceBase):
    """D-07: a short RAM-only carry of the last brain turn; nothing in any line or view."""

    @staticmethod
    def turn(t0, brain, answer_line, request="good name for a cat", miss_json=None):
        """A whole turn from the press at t0 to the idle view; the miss arrives at t0 + 2680."""
        t = lambda n: t0 + n
        lines = ["press %d" % t0, "tone_done LISTEN %d" % t(160), "tick %d" % t(200),
                 "event RUN_STARTED %d 4 1" % t(210), "event VAD_END %d" % t(2380),
                 "event STT_TEXT %d %s" % (t(2500), request), "event RUN_END %d" % t(2501),
                 miss_json or "event CONV_RESULT %d error no_intent_match Sorry" % t(2680), answer_line % t(3000),
                 "event TTS_URL %d /x.mp3" % t(3200), "event PLAYBACK_STARTED %d" % t(3300),
                 "event PLAYBACK_DONE %d" % t(4800)]
        return "\n".join(lines) + "\n"

    def two_claw_turns(self, gap):
        first = self.turn(0, "claw", "event AGENT_REPLY %d Try Miso.")
        second = self.turn(gap, "claw", "event AGENT_REPLY %d Sure.", request="and a dog")
        return self.run_script(CLAW + LINK + first + second)

    def test_a_handoff_inside_the_window_carries_the_last_request_and_answer(self):
        r = self.two_claw_turns(60000)
        texts = [a[3].strip('"') for a in r.where("HANDOFF_AGENT")]
        self.assertEqual(texts[0], "good name for a cat")
        self.assertEqual(texts[1], "Earlier the user asked: good name for a cat You answered: Try Miso. "
                                   "Now the user says: and a dog")

    def test_the_window_closes_exactly_180_s_after_the_reply(self):
        # the first reply arrives at 3000 and the second miss at gap + 2680: delay = gap + 2680 - 3000
        for delay, carried in ((60000, True), (179999, True), (180000, False), (181000, False)):
            r = self.two_claw_turns(delay + 320)
            texts = [a[3].strip('"') for a in r.where("HANDOFF_AGENT")]
            self.assertEqual(texts[1].startswith("Earlier"), carried, delay)
            if not carried:
                self.assertEqual(texts[1], "and a dog")

    def test_a_ha_ai_turn_carries_the_returned_conversation_id_and_drops_it_after_the_window(self):
        ai = Path(self.tmp.name) / "ai.json"
        ai.write_text(json.dumps({"response": {"speech": {"plain": {"speech": "Try Miso."}}, "response_type": "action_done",
                                               "data": {}}, "conversation_id": "c-1"}), encoding="utf-8")
        ai_line = "event CONV_JSON %%d %s" % ai
        for gap, want in ((60000, "c-1"), (200000, "")):
            r = self.run_script("brain ha conv.x - 0\n" + LINK + self.turn(0, "ha", ai_line) +
                                self.turn(gap, "ha", ai_line, request="and a dog"))
            convs = [r.conversation(a) for a in r.where("SEND_CONVERSATION")]
            ai_calls = [c for c in convs if c[1] == "conv.x"]
            self.assertEqual([c[2] for c in ai_calls], ["", want], gap)

    def test_a_conversation_id_never_follows_a_change_of_ha_agent(self):
        # WR-04: the carry is keyed on brain kind AND agent id; HA's ids are not scoped to one agent
        ai = Path(self.tmp.name) / "ai.json"
        ai.write_text(json.dumps({"response": {"speech": {"plain": {"speech": "Try Miso."}}, "response_type": "action_done",
                                               "data": {}}, "conversation_id": "c-1"}), encoding="utf-8")
        ai_line = "event CONV_JSON %%d %s" % ai
        for first, second, want in (("ha conv.a - 0", "ha conv.b - 0", ""),          # dropdown switched
                                    ("auto - conv.a 0", "auto - conv.b 0", ""),      # Automatic re-picked
                                    ("ha conv.a - 0", "auto - conv.a 0", "c-1"),     # same agent, other mode
                                    ("ha - - 0 conv.a", "ha conv.a - 0", "c-1"),     # first-listed, then chosen
                                    ("ha conv.a - 0", "ha conv.a - 0", "c-1")):
            r = self.run_script("brain %s\n" % first + LINK + self.turn(0, "ha", ai_line) +
                                "brain %s\n" % second + self.turn(60000, "ha", ai_line, request="and a dog"))
            convs = [r.conversation(a) for a in r.where("SEND_CONVERSATION")]
            ai_calls = [c for c in convs if c[1] != STEP1]
            self.assertEqual(len(ai_calls), 2, (first, second))
            self.assertEqual(ai_calls[1][2], want, (first, second))

    def test_after_an_agent_switch_the_new_agents_id_is_carried_to_it(self):
        ai = Path(self.tmp.name) / "ai.json"
        ai.write_text(json.dumps({"response": {"speech": {"plain": {"speech": "Ok."}}, "response_type": "action_done",
                                               "data": {}}, "conversation_id": "c-b"}), encoding="utf-8")
        ai_line = "event CONV_JSON %%d %s" % ai
        r = self.run_script("brain ha conv.a - 0\n" + LINK + self.turn(0, "ha", ai_line) +
                            "brain ha conv.b - 0\n" + self.turn(60000, "ha", ai_line, request="b one") +
                            self.turn(120000, "ha", ai_line, request="b two"))
        ai_calls = [r.conversation(a) for a in r.where("SEND_CONVERSATION") if r.conversation(a)[1] != STEP1]
        self.assertEqual([(c[1], c[2]) for c in ai_calls], [("conv.a", ""), ("conv.b", ""), ("conv.b", "c-b")])

    def test_a_carry_of_the_other_brain_is_not_used(self):
        r = self.run_script(CLAW + LINK + self.turn(0, "claw", "event AGENT_REPLY %d Try Miso.") +
                            "brain ha conv.x - 0\n" + self.turn(60000, "ha", "event AGENT_REPLY %d x", request="more"))
        ha = [r.conversation(a) for a in r.where("SEND_CONVERSATION") if r.conversation(a)[1] == "conv.x"]
        self.assertEqual([c[2] for c in ha], [""])

    def test_nothing_of_the_carry_reaches_malat_or_the_views_of_another_turn(self):
        r = self.two_claw_turns(60000)
        for line in r.malat:
            self.assertRegex(line, r"^MALAT turn=\d+ outcome=\S+ press=0 (?:[a-z_]+=(?:\d+|-) ){7}brain=(none|ha_ai|agent) "
                                   r"brain_end=(\d+|-)$")
            for secret in ("Miso", "cat", "dog", "Earlier"):
                self.assertNotIn(secret, line)

    def test_a_cancelled_turn_stores_nothing(self):
        r = self.run_script(CLAW + LINK + CONV + "event CONV_RESULT 2680 error no_intent_match x\ntap 2700\n" +
                            self.turn(60000, "claw", "event AGENT_REPLY %d Sure.", request="again"))
        self.assertEqual(r.where("HANDOFF_AGENT")[1][3].strip('"'), "again")

    def test_the_malat_line_names_the_brain_and_when_its_reply_came(self):
        r = self.run_script(CLAW + LINK + self.turn(0, "claw", "event AGENT_REPLY %d Try Miso."))
        self.assertTrue(r.malat[-1].endswith(" brain=agent brain_end=3000"), r.malat[-1])
        r = self.run_script(LINK + HAPPY.replace("link 1 0\n", ""))
        self.assertTrue(r.malat[-1].endswith(" brain=none brain_end=-"), r.malat[-1])

    def test_a_long_brain_reply_is_cut_before_tts_but_ha_speech_never_is(self):
        long_reply = "Sentence number one is here. " * 20
        r = self.run_script(CLAW + LINK + CONV + "event CONV_RESULT 2680 error no_intent_match x\n"
                            "event AGENT_REPLY 3000 %s\n" % long_reply)
        spoken = r.where("SEND_RUN_TTS")[0][3].strip('"')
        self.assertLessEqual(len(spoken.encode()), 300)
        self.assertTrue(spoken.endswith("here."))
        ha_text = "Word " * 100
        r = self.run_script(CLAW + LINK + CONV + "event CONV_RESULT 2680 error failed_to_handle %s\n" % ha_text)
        self.assertEqual(r.where("SEND_RUN_TTS")[0][3].strip('"'), ha_text)

    def test_a_reply_that_trims_to_nothing_is_unreachable(self):
        r = self.run_script(CLAW + LINK + CONV + "event CONV_RESULT 2680 error no_intent_match x\nevent AGENT_REPLY 3000 ***\n")
        self.assertEqual(r.where("SEND_RUN_TTS"), [])
        self.assertIn("outcome=error_agent_unreachable", r.malat[-1])


class BrainStage(VoiceBase):
    MISS = "event CONV_RESULT 2680 error no_intent_match whatever\n"

    def test_the_reply_timer_does_not_cover_the_brain_stage_and_restarts_on_the_reply(self):
        base = "cfg reply_timeout_ms 3000\n" + CLAW + LINK + CONV + self.MISS
        r = self.run_script(base + "tick 6000\ntick 9000\n")  # the 20 s timer (here 3 s) would have fired at 5380
        self.assertEqual([a for a in r.acts if a[0] >= 6000], [])
        r = self.run_script(base + "event AGENT_REPLY 7000 Hi.\ntick 9999\ntick 10000\n")
        self.assertEqual([a for a in r.acts if a[0] == 9999], [])
        self.assertIn("outcome=error_too_long", r.malat[-1])

    def test_the_brain_is_chosen_at_the_press_and_a_running_turn_keeps_its_own(self):
        r = self.run_script(LINK + TONE + "brain claw - - 1\n" + "event VAD_END 2380\nevent STT_TEXT 2500 hi\n"
                            "event RUN_END 2501\n" + self.MISS)
        self.assertEqual(r.where("HANDOFF_AGENT"), [])  # the press saw brain off
        self.assertIn("outcome=error_no_brain", r.malat[-1])

    def test_a_tool_event_without_a_record_and_events_outside_a_handoff_change_nothing(self):
        r = self.run_script(CLAW + LINK + TEXT + "event AGENT_TOOL 2600 read t ok\nevent AGENT_REPLY 2610 hi\n"
                            "event AGENT_ERROR 2620 unreachable\n")
        self.assertEqual([a for a in r.acts if a[0] > 2500], [])
        r = self.run_script(CLAW + LINK + TEXT + "event RUN_END 2501\n" + self.MISS + "tap 2700\nevent AGENT_TOOL 2800 read t ok\n")
        self.assertEqual(r.cnt["stale"], 1)

    def test_ha_ai_second_conversation_carries_no_id_yet_and_names_the_agent(self):
        r = self.run_script("brain ha conv.x - 0\n" + LINK + CONV + self.MISS)
        step2 = r.where("SEND_CONVERSATION")[1]
        self.assertEqual(r.conversation(step2), ("hello", "conv.x", ""))

    def test_brain_ha_with_no_agent_saved_addresses_the_first_listed_agent_and_a_chosen_one_wins(self):
        # WR-03: the empty brain_agent is the first agent HA lists, never the Automatic agent
        for brain, agent in (("ha - conv.auto 0 conv.first", "conv.first"), ("ha conv.x conv.auto 0 conv.first", "conv.x")):
            r = self.run_script("brain %s\n" % brain + LINK + CONV + self.MISS)
            convs = r.where("SEND_CONVERSATION")
            self.assertEqual(len(convs), 2, brain)
            self.assertEqual(r.conversation(convs[1]), ("hello", agent, ""), brain)
            self.assertEqual(r.where("HANDOFF_AGENT"), [], brain)


GOLDEN = HERE / "ma_voice_host" / "golden" / "routing.jsonl"
ROUTE_ANSWERER = {0: "ha", 1: "agent", 2: "ha_ai", 3: "none"}
GOLDEN_NAMES = """open-claw open-auto-ha-ai open-ha-agent open-off open-auto-none open-claw-not-ready open-ha-builtin-agent
unknown-handoff nonexistent-handoff nonexistent-no-brain-spoken general-question-device-miss-handoff timer-failed-to-handle-spoken fuzzy-empty-success-silent action-done-spoken
query-answer-spoken error-unknown-code-spoken error-missing-code-spoken no-intent-empty-speech-handoff
speech-trap-sorry-spoken odd-case-code-spoken odd-case-type-spoken blank-stt whitespace-stt cancel-during-brain
brain-timeout-14999 brain-timeout-15000 late-reply-after-cancel agent-key-rejected agent-unreachable ha-ai-error-result
ha-ai-ws-failure link-down-during-brain tool-lines-frozen""".split()


class GoldenRouting(VoiceBase):
    """RTR-01: raw conversation/process JSON -> ma_ha_parse_conversation -> router -> turn core, on a fake clock."""

    @classmethod
    def cases(cls):
        return [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8").splitlines() if line.strip()]

    def play(self, case):
        d = Path(self.tmp.name)
        main, second = d / "conv_main.json", d / "conv_second.json"
        lines = ["brain " + case["brain"], "link 1 0", "press 0", "tone_done LISTEN 160", "tick 200",
                 "event RUN_STARTED 210 4 1", "event VAD_END 2380", "event STT_TEXT 2500 " + case["stt_text"]]
        if case["conversation_json"] is not None:
            main.write_text(json.dumps(case["conversation_json"]), encoding="utf-8")
            lines += ["event RUN_END 2501", "event CONV_JSON 2680 %s" % main]
        if "second_json" in case:
            second.write_text(json.dumps(case["second_json"]), encoding="utf-8")
        lines += [ln.replace("{json}", str(second)) for ln in case.get("second", [])]
        return self.run_script("\n".join(lines))

    def test_the_corpus_has_the_named_cases(self):
        names = [c["name"] for c in self.cases()]
        self.assertGreaterEqual(len(names), 28)
        self.assertEqual(len(names), len(set(names)))
        for name in GOLDEN_NAMES:
            self.assertIn(name, names)

    def check(self, case):
        e = case["expect"]
        r = self.play(case)
        post = [a for a in r.acts if a[0] >= 2680] if case["conversation_json"] is not None else r.acts
        # the route as the router decided it from the parsed JSON
        if e["route"] is None:
            self.assertEqual(r.routes, [])
        else:
            self.assertEqual(r.routes[0][0], e["route"], "route")
        # who answered: the first view after the result (the idle view when nothing was said)
        views = [r.view(a) for a in post if a[2] == "VIEW"]
        if case["conversation_json"] is not None:
            self.assertEqual(views[0]["ans"], e["answerer"], "answerer")
        # how it ended
        if e.get("outcome") == "running":
            self.assertEqual(r.malat, [])
        else:
            outcome = r.malat[-1].split()[2].split("=")[1]
            want = "error_" + e["error"] if e["error"] != "none" else e.get("outcome", "ok")
            self.assertEqual(outcome, want, "outcome")
        # what was spoken, and by whom
        tts = r.where("SEND_RUN_TTS")
        if e["tts_source"] == "none":
            self.assertEqual(tts, [], "no TTS")
        else:
            self.assertEqual([r.compact(a) for a in tts], ["SEND_RUN_TTS(%s)" % e["tts_text"]], "TTS text")
        counts = {}
        for a in post:
            counts[a[2]] = counts.get(a[2], 0) + 1
        for kind, n in e.get("actions", {}).items():
            self.assertEqual(counts.get(kind, 0), n, kind)
        if "agent" in case:
            conv = [r.conversation(a) for a in post if a[2] == "SEND_CONVERSATION"]
            self.assertEqual([c[1] for c in conv], [case["agent"]])
        if "stale" in e:
            self.assertEqual(r.cnt["stale"], e["stale"], "stale events")
        if "view" in e:
            v = [r.view(a) for a in r.where("VIEW")][-1]
            self.assertEqual((v["tools"], v["first"], v["last"]), (e["view"]["tools"], e["view"]["first"], e["view"]["last"]))
        return r, post

    def test_press_turns_of_the_corpus_are_origin_press_and_never_answer(self):
        for case in self.cases():
            with self.subTest(case["name"]):
                r = self.play(case)
                self.assertEqual(r.where("SEND_ANSWER"), [])
                self.assertTrue(all(r.view(a)["origin"] == "press" and not r.view(a)["prompt"] for a in r.where("VIEW")))

    def test_every_golden_case(self):
        for case in self.cases():
            with self.subTest(case["name"]):
                self.check(case)

    def test_invariant_one_badge_per_route_and_one_brain_tts_or_an_error_without_tts(self):
        seen = set()
        for case in self.cases():
            with self.subTest(case["name"]):
                r, post = self.check(case)
                if not r.routes:
                    continue
                route, _ = r.routes[0]
                seen.add(route)
                views = [r.view(a) for a in post if a[2] == "VIEW"]
                self.assertEqual(views[0]["ans"], ROUTE_ANSWERER[route])
                if route in (1, 2):
                    tts = r.where("SEND_RUN_TTS")
                    ended_ok = r.malat and "outcome=ok" in r.malat[-1]
                    self.assertEqual(len(tts), 1 if ended_ok else 0)
                    for a in tts:  # RTR-02: HA's step-1 speech never reaches TTS on a handoff
                        self.assertNotIn("redacted", a[3])
                        self.assertNotIn("Sorry", a[3])
                    self.assertTrue(r.where("HANDOFF_AGENT") or r.where("SEND_CONVERSATION")[1:])
        self.assertEqual(seen, {0, 1, 2, 3}, "the corpus must exercise every route")


# ---- HA question turns (HA-06, D-03, D-04, D-21) ----

Q_PROMPT = "Do you want the porch light on?"
Q_ASK = "link 1 0\ninturn\nask 0 %s\ninturn\nevent RUN_STARTED 20 3 1\n" % Q_PROMPT
Q_PLAYING = Q_ASK + "event TTS_URL 300 /api/tts_proxy/q.mp3\nevent RUN_END 301\nevent PLAYBACK_STARTED 400\n"
Q_PROMPT_DONE = Q_PLAYING + "event PLAYBACK_DONE 2400\n"
Q_LISTENING = Q_PROMPT_DONE + "tone_done LISTEN 2560\ntick 2600\nevent RUN_STARTED 2610 4 1\nframes 2620 5 1000\n"
Q_ANSWERED = Q_LISTENING + "event VAD_END 3000\nevent STT_TEXT 3100 yes please\nevent RUN_END 3101\ninturn\n"
Q_SILENT = Q_LISTENING + "event VAD_END 3000\nevent STT_TEXT 3100    \ninturn\n"
ROUTING_KINDS = ("SEND_CONVERSATION", "HANDOFF_AGENT", "CANCEL_AGENT")


class QuestionTurn(VoiceBase):
    def test_a_question_is_spoken_listened_to_and_answered_on_the_press_sequence(self):
        r = self.run_script(Q_ANSWERED)
        start = next(i for i, a in enumerate(r.acts) if a[2] == "SEND_RUN_TTS")
        kinds = [r.compact(a) for a in r.acts[start - 1:]]
        self.assertEqual(kinds, [
            "VIEW(thinking)", "SEND_RUN_TTS(%s)" % Q_PROMPT, "PLAY_URL", "VIEW(speaking)",
            # the same listening sequence as a press: view, listen tone, run request, capture
            "VIEW(listening)", "PLAY_TONE(LISTEN)", "SEND_RUN_STT", "OPEN_CAPTURE",
            "CLOSE_CAPTURE", "SEND_END_OF_AUDIO", "PLAY_TONE(END)", "VIEW(thinking)",
            "VIEW(thinking)", "SEND_UNSUBSCRIBE", "SEND_ANSWER(yes please)", "VIEW(idle)"])
        self.assertEqual(r.where("SEND_ANSWER")[0][3], '"yes please"')

    def test_question_views_carry_the_origin_and_the_prompt_until_the_transcript(self):
        r = self.run_script(Q_ANSWERED)
        views = [r.view(a) for a in r.where("VIEW")][1:]  # the first is the link-up view
        self.assertTrue(all(v["origin"] == "question" for v in views))
        self.assertEqual([v["prompt"] for v in views], [True, True, True, True, False, False])
        self.assertEqual(views[-3]["req"], "")      # end of audio: nothing heard yet
        self.assertEqual(views[-2]["req"], "yes please")  # Layout H: the transcript is the request
        self.assertEqual(views[-1]["state"], "idle")

    def test_d03_the_mic_opens_only_after_the_prompt_has_played_and_the_tone_and_guard(self):
        r = self.run_script(Q_ANSWERED)
        opens = r.where("OPEN_CAPTURE")
        self.assertEqual(len(opens), 1)
        self.assertGreaterEqual(opens[0][0], 2560 + 40)  # PLAYBACK_DONE 2400, tone done 2560, guard 40
        kinds = r.kinds()
        self.assertLess(kinds.index("PLAY_URL"), kinds.index("OPEN_CAPTURE"))
        self.assertLess(kinds.index("PLAY_TONE(LISTEN)"), kinds.index("OPEN_CAPTURE"))
        # while the prompt is still playing nothing opens, however long it takes
        r2 = self.run_script(Q_PLAYING + "tone_done LISTEN 900\ntick 1000\ntick 2000\n")
        self.assertEqual(r2.where("OPEN_CAPTURE"), [])
        self.assertEqual(r2.cnt["opens"], 0)

    def test_hs06_the_transcript_is_never_routed(self):
        r = self.run_script(Q_ANSWERED)
        for kind in ROUTING_KINDS:
            self.assertEqual(r.where(kind), [], kind)
        self.assertEqual(len(r.where("SEND_RUN_TTS")), 1)  # the prompt only: no second TTS run
        self.assertEqual(len(r.where("SEND_ANSWER")), 1)

    def test_in_turn_is_true_from_ask_until_idle(self):
        r = self.run_script(Q_ANSWERED)
        self.assertEqual(r.inturn, [0, 1, 0])

    def test_ask_is_refused_without_emitting_anything(self):
        script = "ask 0 hi\nlink 1 0\nask 5 \nask 6    \npress 10\nask 20 hi\ninturn\n"
        r = self.run_script(script)
        self.assertEqual(r.asks, [0, 0, 0, 0])
        self.assertEqual([a[2] for a in r.acts if a[0] in (0, 5, 6, 20)], ["VIEW"])  # only the link-up view at 0
        self.assertEqual(r.where("SEND_RUN_TTS"), [])
        self.assertEqual(r.inturn, [1])  # the press turn runs on, untouched

    def test_the_prompt_is_cut_on_a_utf8_boundary_to_255_bytes(self):
        r = self.run_script("link 1 0\nask 0 " + "\u00e9" * 200)
        text = r.where("SEND_RUN_TTS")[0][3].strip('"')
        self.assertEqual(len(text.encode("utf-8")), 254)
        self.assertEqual(text, "\u00e9" * 127)


class QuestionEnds(VoiceBase):
    def tail(self, r, since):
        return [r.compact(a) for a in r.acts if a[0] >= since]

    def test_question_silent_d04(self):
        r = self.run_script(Q_SILENT)
        after = self.tail(r, 3100)
        self.assertEqual(after, ["SEND_UNSUBSCRIBE", "PLAY_TONE(ERROR)", "SEND_ANSWER()", "VIEW(idle)"])
        self.assertEqual(r.view(r.where("VIEW")[-1])["err"], "nothing_heard")
        self.assertEqual(len(r.where("SEND_RUN_TTS")), 1)  # the prompt is not repeated
        self.assertEqual(r.inturn[-1], 0)

    def test_question_muted(self):
        r = self.run_script("link 1 0\nmute 1 5\n" + Q_PROMPT_DONE.split("\n", 1)[1])
        after = self.tail(r, 2400)
        self.assertEqual(after, ["VIEW(speaking)", "SEND_ANSWER()", "VIEW(idle)"])
        views = [r.view(a) for a in r.acts if a[0] >= 2400 and a[2] == "VIEW"]
        self.assertTrue(views[0]["blink"])
        self.assertFalse(views[1]["blink"])
        self.assertTrue(views[1]["muted"])
        self.assertEqual(r.where("OPEN_CAPTURE"), [])
        self.assertEqual(r.cnt["opens"], 0)
        self.assertNotIn("PLAY_TONE(LISTEN)", r.kinds())  # the prompt itself plays: only the listen tone is absent

    def test_question_pending_mute_during_the_prompt_also_keeps_the_mic_shut(self):
        r = self.run_script(Q_PLAYING + "mute 1 1000\nevent PLAYBACK_DONE 2400\n")
        self.assertEqual(self.tail(r, 2400), ["VIEW(speaking)", "SEND_ANSWER()", "VIEW(idle)"])
        self.assertTrue(r.view(r.where("VIEW")[-1])["muted"])
        self.assertEqual(r.where("OPEN_CAPTURE"), [])

    def test_a_tap_during_the_prompt_stops_it_and_answers_empty(self):
        r = self.run_script(Q_PLAYING + "tap 1000\ntick 1100\n")
        self.assertEqual(self.tail(r, 1000), ["STOP_PLAYBACK", "SEND_ANSWER()", "VIEW(idle)"])
        self.assertEqual(r.where("OPEN_CAPTURE"), [])
        self.assertEqual(r.cnt["cancels"], 1)

    def test_a_press_during_the_prompt_never_starts_a_turn(self):
        r = self.run_script(Q_PLAYING + "press 1000\n")
        self.assertEqual(self.tail(r, 1000), ["STOP_PLAYBACK", "SEND_ANSWER()", "VIEW(idle)"])
        self.assertEqual(r.cnt["turns"], 1)

    def test_a_press_while_listening_cancels_and_answers_empty(self):
        r = self.run_script(Q_LISTENING + "press 2800\n")
        self.assertEqual(self.tail(r, 2800), ["CLOSE_CAPTURE", "SEND_UNSUBSCRIBE", "SEND_ANSWER()", "VIEW(idle)"])
        self.assertEqual(r.malat[-1].split()[2], "outcome=cancel")

    def test_question_failures_use_the_phase_2_error_mapping_and_still_answer_empty(self):
        cases = {
            "tts run error": (Q_ASK + "event RUN_ERROR 100 -\n", "error_pipeline_error"),
            "prompt reply timeout": (Q_ASK + "tick 20000\n", "error_too_long"),
            "prompt playback failed": (Q_PLAYING + "event PLAYBACK_FAILED 500\n", "error_reply_audio_failed"),
            "link lost while listening": (Q_LISTENING + "link 0 3000\n", "error_ha_unreachable"),
            "run start timeout": (Q_PROMPT_DONE + "tone_done LISTEN 2560\ntick 2600\ntick 7500\n", "error_ha_unreachable"),
            "hub busy": (Q_PROMPT_DONE + "event BUSY 2450\n", "error_busy"),
        }
        for name, (script, outcome) in cases.items():
            with self.subTest(name):
                r = self.run_script(script)
                self.assertEqual(r.malat[-1].split()[2], "outcome=" + outcome)
                self.assertEqual([a[3] for a in r.where("SEND_ANSWER")], ['""'])
                self.assertEqual(r.kinds()[-2:], ["SEND_ANSWER()", "VIEW(idle)"])
                if name in ("tts run error", "prompt reply timeout", "prompt playback failed", "hub busy"):
                    self.assertEqual(r.where("OPEN_CAPTURE"), [])  # the mic never opened for a prompt that failed

QUESTION_SCRIPTS = {
    "answered": Q_ANSWERED,
    "silent": Q_SILENT,
    "muted": "link 1 0\nmute 1 5\n" + Q_PROMPT_DONE.split("\n", 1)[1],
    "tap during the prompt": Q_PLAYING + "tap 1000\n",
    "press during the prompt": Q_PLAYING + "press 1000\n",
    "press before the prompt url": Q_ASK + "press 100\n",
    "press while listening": Q_LISTENING + "press 2800\n",
    "tap while listening": Q_LISTENING + "tap 2800\n",
    "mute while listening": Q_LISTENING + "mute 1 2800\n",
    "tts run error": Q_ASK + "event RUN_ERROR 100 -\n",
    "prompt tts reply timeout": Q_ASK + "tick 20000\n",
    "prompt playback failure": Q_PLAYING + "event PLAYBACK_FAILED 500\n",
    "link loss while listening": Q_LISTENING + "link 0 3000\n",
    "link loss during the prompt": Q_PLAYING + "link 0 1000\n",
    "run start timeout": Q_PROMPT_DONE + "tone_done LISTEN 2560\ntick 2600\ntick 7500\n",
    "listening cap then no transcript": Q_LISTENING + "tick 22700\ntick 42700\n",
    "no transcript run end": Q_LISTENING + "event VAD_END 3000\nevent RUN_END 3100\n",
    "no transcript reply timeout": Q_LISTENING + "event VAD_END 3000\ntick 23000\n",
    "hub busy": Q_PROMPT_DONE + "event BUSY 2450\n",
}


class QuestionInvariant(VoiceBase):
    def test_question_one_answer_invariant(self):
        for name, script in QUESTION_SCRIPTS.items():
            with self.subTest(name):
                r = self.run_script(script + "inturn\n")
                answers = r.where("SEND_ANSWER")
                self.assertEqual(len(answers), 1, "exactly one answer")
                kinds = r.kinds()
                # the answer is the last action before the idle view that ends the turn
                self.assertEqual(kinds[-1], "VIEW(idle)")
                self.assertEqual(kinds[-2].split("(")[0], "SEND_ANSWER")
                for kind in ROUTING_KINDS:
                    self.assertEqual(r.where(kind), [], kind)
                self.assertEqual(len(r.where("SEND_RUN_TTS")), 1, "only the prompt is ever spoken")
                self.assertEqual(len(r.malat), 1)
                start = next(i for i, a in enumerate(r.acts) if a[2] == "SEND_RUN_TTS")
                views = [r.view(a) for a in r.acts[start - 1:] if a[2] == "VIEW"]  # the view that opens the turn
                self.assertTrue(all(v["origin"] == "question" for v in views))
                self.assertEqual(r.inturn[-1], 0)
                # nothing but the answered path carries a transcript
                if name != "answered":
                    self.assertEqual(answers[0][3], '""')

    def test_the_mic_never_opens_before_the_prompt_is_done_or_when_muted(self):
        for name, script in QUESTION_SCRIPTS.items():
            with self.subTest(name):
                r = self.run_script(script)
                for a in r.where("OPEN_CAPTURE"):
                    self.assertGreaterEqual(a[0], 2400, "capture before the prompt's PLAYBACK_DONE")
                if name in ("muted", "tts run error", "prompt tts reply timeout", "prompt playback failure",
                            "press before the prompt url", "tap during the prompt", "press during the prompt",
                            "link loss during the prompt"):
                    self.assertEqual(r.where("OPEN_CAPTURE"), [])
                    self.assertEqual(r.cnt["opens"], 0)

    def test_in_turn_is_false_again_right_after_a_failed_question_and_after_the_error_hold(self):
        r = self.run_script(Q_ASK + "event RUN_ERROR 100 -\ninturn\ntick 5100\ninturn\n")
        self.assertEqual(r.inturn, [0, 1, 0, 0])  # before ask, after ask, after the failure, after 5 s
        self.assertEqual(r.view(r.where("VIEW")[-1])["err"], "pipeline_error")

    def test_press_turns_are_origin_press_and_never_send_an_answer(self):
        r = self.run_script(HAPPY + "inturn\n")
        self.assertEqual(r.where("SEND_ANSWER"), [])
        self.assertTrue(all(r.view(a)["origin"] == "press" and not r.view(a)["prompt"] for a in r.where("VIEW")))
        self.assertEqual(r.inturn, [0])

    def test_after_a_question_the_next_views_belong_to_no_question(self):
        r = self.run_script(Q_ANSWERED + "mute 1 4000\npress 4100\n")
        views = [r.view(a) for a in r.acts if a[0] >= 4000 and a[2] == "VIEW"]
        self.assertTrue(views and all(v["origin"] == "press" for v in views))
        self.assertEqual(len(r.where("SEND_ANSWER")), 1)


class SourceRules(unittest.TestCase):
    def test_no_idf_header_and_no_component_manifest(self):
        for src in SOURCES:
            self.assertEqual(len(re.findall(r'#include\s*[<"](esp_|freertos)', src.read_text())), 0, src.name)
        self.assertFalse((COMP / "idf_component.yml").exists())
        router = (COMP / "ma_router.c").read_text()
        self.assertIn("MA_ROUTE_SPEAK_HA", router)
        self.assertIn("no_intent_match", router)
        # D-01: an exact compare of the structured fields, no text heuristic of any kind
        self.assertEqual(re.findall(r"strstr|strcasecmp|strncasecmp|strcasestr", router), [])
        self.assertIn("strcmp", router)


if __name__ == "__main__":
    unittest.main()
