#!/usr/bin/env python3
"""Host test for components/ma_voice (the push-to-talk turn core, VOX-01..06, CFG-04, HA-02, UI-02).

The real sources are compiled with the host C compiler and driven through tools/ci/ma_voice_host/
harness.c on a fake clock: no sound, no socket, no Home Assistant, no board. The script format and
the action lines are described at the top of the harness.
"""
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
SOURCES = [COMP / "ma_voice_core.c", COMP / "ma_router.c"]
INCLUDES = [COMP / "include", ROOT / "components" / "ma_tone" / "include"]

ACTION = re.compile(r'^A t=(\d+) turn=(\d+) (\w+)(?: (.*))?$')
VIEW = re.compile(r'state=(\w+) muted=(\d) link=(\d) err=(\w+) blink=(\d) clear=(\d) req="(.*?)" resp="(.*)"$')


def compile_harness(out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow"]
    for inc in INCLUDES:
        cmd += ["-I", str(inc)]
    cmd += [*map(str, SOURCES), str(HARNESS), "-lm", "-o", str(out)]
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
            elif ln.startswith("F t="):
                self.fwd.append(ln.endswith("fwd=1"))

    @staticmethod
    def compact(act):
        t, turn, kind, rest = act
        if kind == "VIEW":
            v = VIEW.match(rest)
            return "VIEW(%s)" % v.group(1)
        if kind in ("PLAY_TONE", "SEND_CONVERSATION", "SEND_RUN_TTS"):
            return "%s(%s)" % (kind, rest.strip('"'))
        if kind == "PLAY_URL":
            return "PLAY_URL"
        return kind

    def view(self, act):
        m = VIEW.match(act[3])
        return {"state": m.group(1), "muted": m.group(2) == "1", "link": m.group(3) == "1", "err": m.group(4),
                "blink": m.group(5) == "1", "clear": m.group(6) == "1", "req": m.group(7), "resp": m.group(8)}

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
                                   "conv_end=2680 tts_url=2890 first_audio=3260 idle=4800"])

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
    def test_every_conversation_outcome_is_spoken_by_ha_in_phase_2(self):
        cases = [("Turned on the lamp", "action_done", "-"), ("Sorry, I couldn't understand that", "error", "no_intent_match"),
                 ("", "error", "no_valid_targets"), ("x", "error", "failed_to_handle")]
        for speech, rtype, code in cases:
            done = subprocess.run([str(self.binary), "route", speech, rtype, code], capture_output=True, text=True)
            self.assertEqual(done.stdout.strip(), "0", (speech, rtype, code))


class SourceRules(unittest.TestCase):
    def test_no_idf_header_and_no_component_manifest(self):
        for src in SOURCES:
            self.assertEqual(len(re.findall(r'#include\s*[<"](esp_|freertos)', src.read_text())), 0, src.name)
        self.assertFalse((COMP / "idf_component.yml").exists())
        self.assertIn("MA_ROUTE_SPEAK_HA", (COMP / "ma_router.c").read_text())


if __name__ == "__main__":
    unittest.main()
