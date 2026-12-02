#!/usr/bin/env python3
"""Host test for components/ma_face/ma_face_model.c (UI-01, UI-02, VOX-06).

The real source is compiled with the host C compiler and driven by tools/ci/ma_face_host/harness.c.
It checks the state precedence, the caption sanitiser (golden strings, bounded ASCII-only output),
the touch recogniser thresholds and the device error copy against the UI-SPEC text. It does not run
on the board.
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
SOURCE = ROOT / "components" / "ma_face" / "ma_face_model.c"
INCLUDE = ROOT / "components" / "ma_face" / "include"
MAP_SOURCE = ROOT / "components" / "ma_voice" / "ma_voice_map.c"
VOICE_INCLUDE = ROOT / "components" / "ma_voice" / "include"
TONE_INCLUDE = ROOT / "components" / "ma_tone" / "include"
VOICE_CORE_H = VOICE_INCLUDE / "ma_voice_core.h"
HARNESS = HERE / "ma_face_host" / "harness.c"
MODEL_H = INCLUDE / "ma_face_model.h"

# ma_face_state_t
IDLE, LISTENING, THINKING, SPEAKING, MUTED, ERROR, DISCONNECTED, THINKING_AGENT, RINGING = range(9)
# ma_link_t
UNCONFIGURED, WIFI_DOWN, PROVISIONING, HA_DOWN, AUTH_FAILED, UP = range(6)
# ma_face_turn_t
T_IDLE, T_LISTENING, T_THINKING, T_SPEAKING = range(4)

COPY = {
    1: "Didn't hear anything",
    2: "Home Assistant not reachable. Check the network.",
    3: "That took too long",
    4: "Assist pipeline error. See Home Assistant logs.",
    5: "Couldn't play the reply. Try asking again.",
    6: "Microphone busy. Try again.",
    7: "Home Assistant token rejected",
    8: "No fallback brain set. Open the device web page.",
    9: "Agent has no API key. Add one in the web page.",
    10: "Agent key rejected. Update it in the web page.",
    11: "Agent not reachable. Check the network.",
    12: "The agent took too long. Try again.",
    13: "HA AI did not answer. See Home Assistant logs.",
}

# ma_voice_error_t name -> the face id it must map to (plan 03-09, RESEARCH Pitfall 12). A voice error
# added later without a row here fails test_every_voice_error_has_a_mapped_face_line.
VOICE_TO_FACE = {
    "NOTHING_HEARD": 1,
    "HA_UNREACHABLE": 2,
    "TOO_LONG": 3,
    "PIPELINE_ERROR": 4,
    "REPLY_AUDIO_FAILED": 5,
    "BUSY": 6,
    "NO_BRAIN": 8,
    "AGENT_NO_KEY": 9,
    "AGENT_KEY_REJECTED": 10,
    "AGENT_UNREACHABLE": 11,
    "AGENT_TIMEOUT": 12,
    "HA_AI_FAILED": 13,
}
EYE, OK, CLOSE = "\uf06e", "\uf00c", "\uf00d"  # LV_SYMBOL_EYE_OPEN, LV_SYMBOL_OK, LV_SYMBOL_CLOSE
READ, CONTROL, BLOCKED, FAILED = range(4)
LAYOUT_P, LAYOUT_H, LAYOUT_A, LAYOUT_N = range(4)
PROMPT_NONE, PROMPT_ANNOUNCE, PROMPT_QUESTION = range(3)
BOTTOM = 456


class FaceModelCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_face_host"
        cc = shutil.which("gcc") or shutil.which("cc")
        if cc is None:
            raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
        cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
               "-I", str(INCLUDE), "-I", str(VOICE_INCLUDE), "-I", str(TONE_INCLUDE),
               str(SOURCE), str(MAP_SOURCE), str(HARNESS), "-o", str(cls.binary)]
        done = subprocess.run(cmd, capture_output=True, text=True)
        if done.returncode != 0:
            raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_h(self, args, stdin=b""):
        done = subprocess.run([str(self.binary)] + [str(a) for a in args], input=stdin,
                              capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors="replace"))
        return done.stdout.decode()

    # ---- precedence ----
    def resolve(self, link=UP, turn=T_IDLE, muted=0, error=0, until=0, now=1000, handoff=None, ringing=None):
        args = ["resolve", link, turn, muted, error, until, now]
        if handoff is not None or ringing is not None:
            args.append(handoff or 0)
        if ringing is not None:
            args.append(ringing)
        return int(self.run_h(args))

    def test_resolve_idle_when_nothing_set(self):
        self.assertEqual(self.resolve(), IDLE)

    def test_resolve_disconnected_beats_everything(self):
        for link in (UNCONFIGURED, WIFI_DOWN, PROVISIONING, HA_DOWN, AUTH_FAILED):
            self.assertEqual(self.resolve(link=link, turn=T_SPEAKING, muted=1, error=2, until=5000),
                             DISCONNECTED, link)

    def test_resolve_error_while_held_beats_turn_and_mute(self):
        self.assertEqual(self.resolve(turn=T_THINKING, muted=1, error=3, until=2000, now=1999), ERROR)

    def test_resolve_error_expired_falls_to_turn(self):
        self.assertEqual(self.resolve(turn=T_SPEAKING, error=3, until=2000, now=2000), SPEAKING)
        self.assertEqual(self.resolve(turn=T_LISTENING, error=3, until=2000, now=2500), LISTENING)

    def test_resolve_error_hold_survives_clock_wrap(self):
        self.assertEqual(self.resolve(error=3, until=100, now=0xFFFFFF00), ERROR)

    def test_resolve_turn_states_then_muted_then_idle(self):
        self.assertEqual(self.resolve(turn=T_LISTENING, muted=1), LISTENING)
        self.assertEqual(self.resolve(turn=T_THINKING), THINKING)
        self.assertEqual(self.resolve(muted=1), MUTED)
        self.assertEqual(self.resolve(error=0, until=99999), IDLE)

    # ---- sanitiser ----
    def sanitize(self, data, cap=256):
        if isinstance(data, str):
            data = data.encode("utf-8")
        out = self.run_h(["sanitize", cap], data).split()
        length = int(out[0])
        text = bytes.fromhex(out[1]) if len(out) > 1 else b""
        self.assertEqual(len(text), length)
        return text

    def test_sanitize_golden_strings(self):
        self.assertEqual(self.sanitize("It’s on…"), b"It's on...")
        self.assertEqual(self.sanitize("“Lamp” – on"), b'"Lamp" - on')
        self.assertEqual(self.sanitize("a—b"), b"a-b")
        self.assertEqual(self.sanitize("Café über straße"), b"Cafe uber stra?e")
        self.assertEqual(self.sanitize("日本"), b"??")
        self.assertEqual(self.sanitize("a b"), b"a b")

    def test_sanitize_maps_the_whole_accented_range(self):
        self.assertEqual(self.sanitize("ÄēšŽŁø"), b"AesZLo")
        # every code point in U+00C0..U+017F becomes a single ASCII letter or '?'
        every = "".join(chr(c) for c in range(0xC0, 0x180))
        out = self.sanitize(every)
        self.assertEqual(len(out), 0x180 - 0xC0)
        self.assertTrue(all(chr(b).isalpha() or b == ord("?") for b in out))

    def test_sanitize_invalid_utf8_gives_one_question_mark(self):
        self.assertEqual(self.sanitize(b"\xc3"), b"?")
        self.assertEqual(self.sanitize(b"a\xc3"), b"a?")
        self.assertEqual(self.sanitize(b"\xc0\x80ok"), b"?ok")          # overlong
        self.assertEqual(self.sanitize(b"\xed\xa0\x80ok"), b"?ok")      # surrogate
        self.assertEqual(self.sanitize(b"\xf4\x90\x80\x80ok"), b"?ok")  # above U+10FFFF
        self.assertEqual(self.sanitize(b"\xe2\x80"), b"?")              # truncated
        self.assertEqual(self.sanitize(b"\xff\xfe"), b"??")

    def test_sanitize_controls_become_spaces(self):
        self.assertEqual(self.sanitize(b"a\tb\nc\x7fd\x01"), b"a b c d ")

    def test_sanitize_output_is_always_printable_ascii(self):
        import random
        rng = random.Random(7)
        for _ in range(40):
            blob = bytes(rng.randrange(1, 256) for _ in range(rng.randrange(0, 90)))
            out = self.sanitize(blob.replace(b"\x00", b"\x01"))
            self.assertTrue(all(0x20 <= b <= 0x7E for b in out), blob)

    def test_sanitize_never_exceeds_cap(self):
        text = "Café … 日本 " * 6
        for cap in (0, 1, 2, 3, 4, 5, 9, 10):
            out = self.sanitize(text, cap)
            self.assertLessEqual(len(out), max(cap - 1, 0))
        # a three byte replacement that does not fit is dropped whole, not cut
        self.assertEqual(self.sanitize("ab…", 5), b"ab")
        self.assertEqual(self.sanitize("ab…", 6), b"ab...")

    # ---- touch recogniser ----
    def touch(self, *steps):
        script = "".join(steps).encode()
        return self.run_h(["touch"], script).split()

    def test_tap(self):
        self.assertEqual(self.touch("D 240 300 1000 0\n", "U 1120 0\n"), ["NONE", "TAP"])

    def test_tap_with_small_drift_still_taps(self):
        self.assertEqual(self.touch("D 240 300 0 0\n", "D 244 302 60 0\n", "U 120 0\n"),
                         ["NONE", "NONE", "TAP"])

    def test_slow_or_wide_touch_is_not_a_tap(self):
        self.assertEqual(self.touch("D 240 300 0 0\n", "U 600 0\n"), ["NONE", "NONE"])
        self.assertEqual(self.touch("D 240 300 0 0\n", "D 264 300 50 0\n", "U 100 0\n"),
                         ["NONE", "NONE", "NONE"])

    def test_swipe_up(self):
        self.assertEqual(self.touch("D 240 400 0 0\n", "D 250 320 300 0\n", "U 310 0\n"),
                         ["NONE", "NONE", "SWIPE_UP"])

    def test_swipe_starting_too_high_is_nothing(self):
        self.assertEqual(self.touch("D 240 150 0 0\n", "D 250 70 300 0\n", "U 310 0\n"),
                         ["NONE", "NONE", "NONE"])

    def test_swipe_up_when_the_pointer_is_lost(self):
        # 80 px up, then the controller drops the pointer: the release carries no usable position
        self.assertEqual(self.touch("D 240 400 0 0\n", "D 240 320 200 0\n", "U 260 0\n"),
                         ["NONE", "NONE", "SWIPE_UP"])

    def test_swipe_up_rejects_short_slanted_or_slow(self):
        self.assertEqual(self.touch("D 240 400 0 0\n", "D 240 340 200 0\n", "U 210 0\n")[-1], "NONE")
        self.assertEqual(self.touch("D 240 400 0 0\n", "D 330 320 200 0\n", "U 210 0\n")[-1], "NONE")
        self.assertEqual(self.touch("D 240 400 0 0\n", "D 240 320 700 0\n", "U 710 0\n")[-1], "NONE")

    def test_strip_touch_is_never_a_tap(self):
        self.assertEqual(self.touch("D 240 380 0 1\n", "U 80 1\n"), ["STRIP_TOUCH", "NONE"])

    def test_strip_swipe_down(self):
        self.assertEqual(self.touch("D 240 380 0 1\n", "D 240 430 100 1\n", "U 120 1\n"),
                         ["STRIP_TOUCH", "NONE", "STRIP_SWIPE_DOWN"])
        self.assertEqual(self.touch("D 240 380 0 1\n", "D 240 420 100 1\n", "U 120 1\n")[-1], "NONE")

    def test_tap_outside_visible_strip_hides_and_is_consumed(self):
        self.assertEqual(self.touch("D 240 100 0 1\n", "U 90 1\n"), ["NONE", "HIDE_STRIP"])

    def test_touch_at_strip_height_with_strip_hidden_is_an_ordinary_tap(self):
        self.assertEqual(self.touch("D 240 380 0 0\n", "U 90 0\n"), ["NONE", "TAP"])

    def test_release_without_press_does_nothing(self):
        self.assertEqual(self.touch("U 10 0\n"), ["NONE"])

    # ---- view merge (plan 02-09) ----
    def view(self, *lines):
        return self.run_h(["view"], "".join(l + "\n" for l in lines).encode()).splitlines()

    def test_view_merge_keeps_equal_or_newer_and_drops_older(self):
        out = self.view("M 5 1 0 0 a|b", "M 5 2 0 0 a2|b2", "M 4 3 0 0 old|old", "M 6 1 0 0 n|")
        self.assertEqual(out[0], "ACCEPT 5 1 0 a|b")
        self.assertEqual(out[1], "ACCEPT 5 1 0 a2|b2")  # same turn: kept, flag still sticky
        self.assertEqual(out[2], "DROP 5 1 0 a2|b2")     # older turn: nothing changes
        self.assertEqual(out[3], "ACCEPT 6 1 0 n|")

    def test_view_merge_sets_clear_caption_when_turn_grows_and_keeps_it_until_consumed(self):
        out = self.view("M 0 0 0 0 |", "C", "M 0 1 0 0 x|", "M 1 1 0 0 y|", "M 1 2 0 0 y|z", "C",
                        "M 1 2 0 0 y|z")
        self.assertEqual(out[1].split()[:4], ["ACCEPT", "0", "0", "0"])       # same id: no clear
        self.assertEqual(out[2].split()[:4], ["ACCEPT", "1", "1", "0"])       # id grew: clear
        self.assertEqual(out[3].split()[:4], ["ACCEPT", "1", "1", "0"])       # still pending
        self.assertEqual(out[4].split()[:4], ["ACCEPT", "1", "0", "0"])       # consumed, not re-set

    def test_view_merge_wraps_turn_id_and_carries_the_one_shot_flags(self):
        out = self.view("M 2000000000 0 0 0 a|", "C", "M 4000000000 0 0 0 b|", "C",
                        "M 1000000 0 0 1 c|", "M 4000000000 0 0 0 d|")
        self.assertTrue(out[2].startswith("ACCEPT 1000000 1 1 "))  # wrapped past 2^32 is newer
        self.assertTrue(out[3].startswith("DROP 1000000 1 1 c|"))  # the pre-wrap id is older now

    def test_view_merge_sanitises_both_texts(self):
        out = self.view("M 1 1 0 0 Turn on the lamp\u2026|It\u2019s on \u65e5")
        self.assertEqual(out[0], "ACCEPT 1 1 0 Turn on the lamp...|It's on ?")

    def test_view_merge_bounds_long_text(self):
        long = "a" * 1500
        out = self.view("M 1 1 0 0 %s|%s" % (long, long))[0]
        req, resp = out.split(" ", 4)[4].split("|")
        self.assertEqual((len(req), len(resp)), (1023, 1023))

    # ---- link wording (plan 02-09) ----
    def link(self, conn, conf, ap, ever, ha):
        out = self.run_h(["link", conn, conf, ap, ever, ha]).rstrip("\n").split(" ", 1)
        return int(out[0]), out[1]

    def test_link_wifi_down_wording_depends_on_whether_it_was_ever_up(self):
        self.assertEqual(self.link(0, 1, 0, 0, UP), (WIFI_DOWN, "Connecting to Wi-Fi..."))
        self.assertEqual(self.link(0, 1, 0, 1, UP), (WIFI_DOWN, "Reconnecting to Wi-Fi..."))

    def test_link_provisioning_only_when_unconfigured_and_ap_active(self):
        self.assertEqual(self.link(0, 0, 1, 0, UP), (PROVISIONING, "(null)"))
        self.assertEqual(self.link(0, 1, 1, 0, UP)[0], WIFI_DOWN)
        self.assertEqual(self.link(0, 0, 0, 0, UP)[0], WIFI_DOWN)

    def test_link_with_wifi_up_follows_the_ha_value(self):
        self.assertEqual(self.link(1, 1, 0, 1, HA_DOWN), (HA_DOWN, "Reconnecting to Home Assistant..."))
        self.assertEqual(self.link(1, 1, 0, 1, UNCONFIGURED),
                         (UNCONFIGURED, "Set up Home Assistant in the device web page"))
        self.assertEqual(self.link(1, 1, 0, 1, AUTH_FAILED), (AUTH_FAILED, "Home Assistant token rejected"))
        self.assertEqual(self.link(1, 1, 0, 1, UP), (UP, "(null)"))
        # the sender has no Wi-Fi opinion: with the station up that means Home Assistant is down
        self.assertEqual(self.link(1, 1, 0, 1, WIFI_DOWN)[0], HA_DOWN)
        self.assertEqual(self.link(1, 1, 0, 1, PROVISIONING)[0], HA_DOWN)

    def test_link_wifi_down_outranks_a_ha_up(self):
        self.assertEqual(self.link(0, 1, 0, 1, UP)[0], WIFI_DOWN)

    def test_provisioning_lines_are_ascii_and_in_the_spec_wording(self):
        out = self.run_h(["prov"], b"Mosaico-AB12\n192.168.4.1\n").splitlines()
        self.assertEqual(out, ['Join Wi-Fi "Mosaico-AB12"', "Then open http://192.168.4.1/ to set up"])
        odd = self.run_h(["prov"], "Caf\u00e9 \u65e5\n10.0.0.1\n".encode()).splitlines()
        self.assertEqual(odd[0], 'Join Wi-Fi "Cafe ?"')

    def test_provisioning_lines_fit_their_buffers(self):
        out = self.run_h(["prov"], (b"A" * 200 + b"\n" + b"1" * 200 + b"\n")).splitlines()
        self.assertTrue(all(len(l) < 96 and l.isascii() for l in out))

    # ---- the face's edge-swipe layer (plan 02-09) ----
    def touch_face(self, *steps):
        return self.run_h(["touchface"], "".join(steps).encode()).split()

    def test_edge_swipe_cut_short_by_the_exit_gesture_is_a_swipe_up(self):
        # display_service zeroes the pointer once 72 px are covered, so the last pressed sample is short
        steps = ("D 240 470 0 0\n", "D 242 412 120 0\n", "U 130 0\n")
        self.assertEqual(self.touch(*steps)[-1], "NONE")                    # the plain recogniser
        self.assertEqual(self.touch_face(*steps), ["NONE", "NONE", "SWIPE_UP"])

    def test_edge_layer_rejects_short_slow_slanted_and_non_edge_starts(self):
        self.assertEqual(self.touch_face("D 240 470 0 0\n", "D 240 436 120 0\n", "U 130 0\n")[-1], "NONE")
        self.assertEqual(self.touch_face("D 240 470 0 0\n", "D 240 412 700 0\n", "U 710 0\n")[-1], "NONE")
        self.assertEqual(self.touch_face("D 240 470 0 0\n", "D 290 412 120 0\n", "U 130 0\n")[-1], "NONE")
        self.assertEqual(self.touch_face("D 240 399 0 0\n", "D 240 340 120 0\n", "U 130 0\n")[-1], "NONE")

    def test_edge_layer_leaves_strip_touches_and_taps_alone(self):
        self.assertEqual(self.touch_face("D 240 440 0 1\n", "D 240 390 100 1\n", "U 110 1\n"),
                         ["STRIP_TOUCH", "NONE", "NONE"])
        self.assertEqual(self.touch_face("D 240 440 0 0\n", "U 90 0\n"), ["NONE", "TAP"])
        self.assertEqual(self.touch_face("D 240 400 0 0\n", "D 250 320 300 0\n", "U 310 0\n"),
                         ["NONE", "NONE", "SWIPE_UP"])

    # ---- error copy ----
    def test_error_copy_matches_the_ui_spec(self):
        for ident, text in COPY.items():
            got = self.run_h(["copy", ident]).rstrip("\n")
            self.assertEqual(got, text)
            self.assertTrue(got.isascii())
            self.assertLessEqual(len(got), 50)

    def test_error_copy_has_no_line_for_none_or_unknown(self):
        self.assertEqual(self.run_h(["copy", 0]).strip(), "(null)")
        self.assertEqual(self.run_h(["copy", 99]).strip(), "(null)")

    def voice_errors(self):
        body = re.search(r"typedef enum \{(.*?)\} ma_voice_error_t;", VOICE_CORE_H.read_text(), re.S).group(1)
        body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
        return re.findall(r"MA_VOICE_ERR_(\w+)", body)

    def test_face_ids_one_to_seven_keep_their_value(self):
        model = MODEL_H.read_text()
        for name, ident in (("NOTHING_HEARD", 1), ("HA_UNREACHABLE", 2), ("TOO_LONG", 3), ("PIPELINE_ERROR", 4),
                            ("REPLY_AUDIO_FAILED", 5), ("BUSY", 6), ("TOKEN_REJECTED", 7), ("NO_BRAIN", 8),
                            ("AGENT_NO_KEY", 9), ("AGENT_KEY_REJECTED", 10), ("AGENT_UNREACHABLE", 11),
                            ("AGENT_TIMEOUT", 12), ("HA_AI_FAILED", 13)):
            self.assertRegex(model, r"MA_FACE_ERR_%s = %d," % (name, ident))

    def test_every_voice_error_has_a_mapped_face_line(self):
        # Parsed from the real header: a voice error with no mapped face id (or no copy line) fails here.
        names = self.voice_errors()
        self.assertEqual(names[0], "NONE")
        self.assertEqual(self.run_h(["maperr", 0]).strip(), "0")
        for value, name in enumerate(names):
            if name == "NONE":
                continue
            self.assertIn(name, VOICE_TO_FACE, "voice error %s has no face mapping in this test" % name)
            face = int(self.run_h(["maperr", value]))
            self.assertEqual(face, VOICE_TO_FACE[name], name)
            copy = self.run_h(["copy", face]).rstrip("\n")
            self.assertNotEqual(copy, "(null)", name)
            self.assertTrue(copy.isascii() and 0 < len(copy) <= 50, name)
        self.assertEqual(set(VOICE_TO_FACE), set(names) - {"NONE"})

    def test_token_rejected_is_never_the_result_of_a_voice_error(self):
        for value in range(0, 40):
            self.assertNotEqual(int(self.run_h(["maperr", value])), 7)

    def test_unknown_voice_error_maps_to_the_pipeline_error_line(self):
        for value in (-1, 14, 99, 255):
            self.assertEqual(int(self.run_h(["maperr", value])), 4)

    def test_answerer_and_tool_kind_maps_are_explicit(self):
        self.assertEqual([int(self.run_h(["mapans", v])) for v in range(4)], [0, 1, 2, 3])
        self.assertEqual(int(self.run_h(["mapans", 77])), 0)
        self.assertEqual([int(self.run_h(["maptool", v])) for v in range(4)], [READ, CONTROL, BLOCKED, FAILED])
        self.assertEqual(int(self.run_h(["maptool", 77])), FAILED)

    # ---- ringing timer (plan 04-12, D-07, D-08) ----
    def test_ringing_ranks_above_turn_states_and_muted(self):
        for turn in (T_IDLE, T_LISTENING, T_THINKING, T_SPEAKING):
            self.assertEqual(self.resolve(turn=turn, muted=1, ringing=1), RINGING)
        self.assertEqual(self.resolve(turn=T_THINKING, handoff=1, ringing=1), RINGING)

    def test_ringing_ranks_below_error_and_disconnected(self):
        self.assertEqual(self.resolve(turn=T_THINKING, error=3, until=2000, now=1999, ringing=1), ERROR)
        self.assertEqual(self.resolve(link=HA_DOWN, ringing=1), DISCONNECTED)
        self.assertEqual(self.resolve(error=3, until=2000, now=2500, ringing=1), RINGING)

    def test_ringing_false_keeps_phase3_results(self):
        self.assertEqual(self.resolve(turn=T_THINKING, handoff=1, ringing=0), THINKING_AGENT)
        self.assertEqual(self.resolve(muted=1, ringing=0), MUTED)

    # ---- thinking-agent (D-05) ----
    def test_thinking_with_handoff_is_thinking_agent(self):
        self.assertEqual(self.resolve(turn=T_THINKING, handoff=1), THINKING_AGENT)
        self.assertEqual(self.resolve(turn=T_THINKING, handoff=0), THINKING)
        self.assertEqual(self.resolve(turn=T_THINKING), THINKING)

    def test_thinking_agent_is_outranked_by_disconnected_and_a_live_error(self):
        self.assertEqual(self.resolve(link=HA_DOWN, turn=T_THINKING, handoff=1), DISCONNECTED)
        self.assertEqual(self.resolve(turn=T_THINKING, handoff=1, error=12, until=5000, now=1000), ERROR)
        self.assertEqual(self.resolve(turn=T_THINKING, handoff=1, error=12, until=900, now=1000), THINKING_AGENT)

    def test_handoff_changes_nothing_outside_thinking(self):
        self.assertEqual(self.resolve(turn=T_SPEAKING, handoff=1), SPEAKING)
        self.assertEqual(self.resolve(turn=T_LISTENING, handoff=1), LISTENING)
        self.assertEqual(self.resolve(turn=T_IDLE, handoff=1), IDLE)
        self.assertEqual(self.resolve(turn=T_IDLE, muted=1, handoff=1), MUTED)

    # ---- layouts (03-UI-SPEC "Caption layout") ----
    def layout(self, kind, slots):
        names = ("req_y", "req_h", "has_badge", "badge_y", "tool_slots", "tool_a_y", "tool_b_y",
                 "resp_y", "resp_h", "line_y")
        return dict(zip(names, map(int, self.run_h(["layout", kind, slots]).split())))

    def test_layout_p_is_the_phase_2_error_layout(self):
        p = self.layout(LAYOUT_P, 0)
        self.assertEqual((p["req_y"], p["req_h"], p["line_y"], p["resp_y"], p["resp_h"]), (296, 44, 348, 408, 28))
        self.assertEqual((p["has_badge"], p["tool_slots"]), (0, 0))
        self.assertEqual(self.layout(LAYOUT_P, 2), p)  # P never carries tool rows

    def test_layout_h_adds_the_badge_row_and_moves_the_response_down(self):
        h = self.layout(LAYOUT_H, 0)
        self.assertEqual((h["req_y"], h["req_h"], h["badge_y"], h["resp_y"], h["resp_h"]), (296, 44, 344, 372, 84))
        self.assertEqual((h["has_badge"], h["tool_slots"]), (1, 0))

    def test_layout_a_rows_for_zero_one_and_two_slots(self):
        a0, a1, a2 = (self.layout(LAYOUT_A, n) for n in range(3))
        for a in (a0, a1, a2):
            self.assertEqual((a["req_y"], a["req_h"], a["badge_y"], a["has_badge"]), (296, 24, 324, 1))
        self.assertEqual((a0["resp_y"], a0["resp_h"], a0["tool_slots"]), (352, 84, 0))
        self.assertEqual((a1["tool_a_y"], a1["resp_y"], a1["resp_h"], a1["tool_slots"]), (352, 380, 56, 1))
        self.assertEqual((a2["tool_a_y"], a2["tool_b_y"], a2["resp_y"], a2["resp_h"], a2["tool_slots"]),
                         (352, 374, 400, 56, 2))
        self.assertEqual(self.layout(LAYOUT_A, 9), a2)  # more slots than exist count as two

    def test_no_row_of_any_layout_ends_below_456_or_overlaps_the_next(self):
        for kind in (LAYOUT_P, LAYOUT_H, LAYOUT_A, LAYOUT_N):
            for slots in range(3):
                l = self.layout(kind, slots)
                rows = [(l["req_y"], l["req_h"]), (l["resp_y"], l["resp_h"])]
                if l["has_badge"]:
                    rows.append((l["badge_y"], 24))
                if l["tool_slots"] >= 1:
                    rows.append((l["tool_a_y"], 22))
                if l["tool_slots"] >= 2:
                    rows.append((l["tool_b_y"], 22))
                for y, h in rows:
                    self.assertLessEqual(y + h, BOTTOM, (kind, slots, rows))
                if kind != LAYOUT_P:  # P hides the normal response; its rows are the error rows
                    ordered = sorted(rows)
                    for (y0, h0), (y1, _) in zip(ordered, ordered[1:]):
                        self.assertLessEqual(y0 + h0, y1, (kind, slots, rows))

    def test_tool_slots_for_zero_one_many(self):
        self.assertEqual([int(self.run_h(["slots", n])) for n in (0, 1, 2, 3, 4, 255)], [0, 1, 2, 2, 2, 2])

    # ---- tool lines (03-UI-SPEC "Tool-call lines") ----
    def tool_line(self, kind, name, outcome=""):
        return self.run_h(["toolline", kind], ("%s\n%s\n" % (name, outcome)).encode()).rstrip("\n")

    def test_tool_line_formats_per_kind(self):
        self.assertEqual(self.tool_line(CONTROL, "Kitchen Light", "off"), OK + " Kitchen Light -> off")
        self.assertEqual(self.tool_line(READ, "Front Door", "locked"), EYE + " Front Door: locked")
        self.assertEqual(self.tool_line(BLOCKED, "Front Door", "ignored"), CLOSE + " Front Door -> blocked")
        self.assertEqual(self.tool_line(FAILED, "Garage", "timeout"), CLOSE + " Garage -> failed")
        self.assertEqual(self.tool_line(99, "Garage"), CLOSE + " Garage -> failed")

    def test_tool_line_empty_outcome_defaults(self):
        self.assertEqual(self.tool_line(CONTROL, "Lamp", ""), OK + " Lamp -> done")
        self.assertEqual(self.tool_line(READ, "Lamp", ""), EYE + " Lamp: unknown")

    def test_tool_line_cuts_name_to_16_and_outcome_to_11(self):
        name = "x" * 30
        self.assertEqual(self.tool_line(CONTROL, name, "ok"), OK + " " + "x" * 13 + "... -> ok")
        self.assertEqual(self.tool_line(CONTROL, "x" * 16, "ok"), OK + " " + "x" * 16 + " -> ok")
        self.assertEqual(self.tool_line(CONTROL, "x" * 17, "ok"), OK + " " + "x" * 13 + "... -> ok")
        self.assertEqual(self.tool_line(READ, "Door", "y" * 11), EYE + " Door: " + "y" * 11)
        self.assertEqual(self.tool_line(READ, "Door", "y" * 12), EYE + " Door: " + "y" * 8 + "...")
        self.assertLessEqual(len(self.tool_line(READ, "n" * 40, "o" * 40)), 2 + 16 + 2 + 11)

    def test_tool_line_is_ascii_apart_from_the_glyph(self):
        line = self.tool_line(CONTROL, "K\u00fcche L\u00e4mpchen", "\u00e9teint")
        self.assertEqual(line, OK + " Kuche Lampchen -> eteint")
        self.assertTrue(line[2:].isascii())
        odd = self.tool_line(READ, "\u65e5\u672c \u202e\x1b[31mred\x1b[0m", "\u2018on\u2019")
        self.assertTrue(odd[2:].isascii())
        self.assertTrue(all(0x20 <= ord(c) <= 0x7E for c in odd[2:]))
        self.assertTrue(odd.startswith(EYE + " "))

    def test_tool_line_keeps_percent_signs_and_stays_within_its_buffer(self):
        self.assertEqual(self.tool_line(READ, "100%s %n", "50%"), EYE + " 100%s %n: 50%")
        # the harness gives it 48 bytes and checks the guard byte after: a long hostile name must fit
        self.tool_line(CONTROL, "A" * 400, "B" * 400)

    def test_tool_overflow(self):
        self.assertEqual(self.run_h(["overflow", 4]).strip(), "10 +3 earlier")
        self.assertEqual(self.run_h(["overflow", 3]).strip(), "10 +2 earlier")
        self.assertEqual(self.run_h(["overflow", 2]).strip(), "0")
        self.assertEqual(self.run_h(["overflow", 255]).strip(), "12 +254 earlier")

    def test_badge_text(self):
        self.assertEqual([self.run_h(["badge", n]).strip() for n in range(4)], ["(null)", "HA", "HA AI", "Agent"])
        self.assertEqual(self.run_h(["badge", 9]).strip(), "(null)")

    # ---- view merge: answerer, handoff and tool records (plan 03-09) ----
    def viewx(self, *lines):
        return self.run_h(["viewx"], "".join(l + "\n" for l in lines).encode()).splitlines()

    @staticmethod
    def vx(turn, answerer=0, handoff=0, count=0, a=(0, "", ""), b=(0, "", "")):
        return "M %d %d %d %d\t%s\t%s\t%s\t%s\t%s\t%s" % ((turn, answerer, handoff, count) + tuple(map(str, a + b)))

    def test_view_merge_keeps_answerer_handoff_and_tool_count_within_a_turn(self):
        out = self.viewx(self.vx(3, 3, 1, 1, (1, "Lamp", "off")),
                         self.vx(3, 0, 0, 0),
                         self.vx(4, 0, 0, 0))
        self.assertTrue(out[0].startswith("ACCEPT 3 3 1 1\t1\tLamp\toff"))
        self.assertTrue(out[1].startswith("ACCEPT 3 3 1 1\t1\tLamp\toff"), out[1])  # sticky
        self.assertTrue(out[2].startswith("ACCEPT 4 0 0 0\t"), out[2])                # a new turn starts clean

    def test_view_merge_tool_records_follow_a_growing_count(self):
        out = self.viewx(self.vx(1, 3, 1, 1, (0, "Door", "locked")),
                         self.vx(1, 3, 1, 2, (0, "Door", "locked"), (1, "Lamp", "off")),
                         self.vx(1, 3, 1, 1, (0, "Door", "locked")))
        self.assertTrue(out[1].startswith("ACCEPT 1 3 1 2\t0\tDoor\tlocked\t1\tLamp\toff"), out[1])
        self.assertTrue(out[2].startswith("ACCEPT 1 3 1 2\t0\tDoor\tlocked\t1\tLamp\toff"), out[2])  # no step back

    def test_view_merge_drops_an_older_turn_with_its_tool_records(self):
        out = self.viewx(self.vx(5, 3, 1, 1, (1, "Lamp", "off")), self.vx(4, 1, 0, 2, (0, "x", "y")))
        self.assertTrue(out[1].startswith("DROP 5 3 1 1\t1\tLamp\toff"), out[1])

    def test_view_merge_passes_tool_names_and_outcomes_through_the_sanitiser(self):
        out = self.viewx(self.vx(1, 3, 1, 2, (1, "K\u00fcche L\u00e4mpchen", "\u2018an\u2019"), (0, "\u65e5", "o\x1bk")))
        fields = out[0].split("\t")
        self.assertEqual(fields[2:4], ["Kuche Lampchen", "'an'"])
        self.assertEqual(fields[5:7], ["?", "o k"])
        self.assertTrue(all(all(0x20 <= ord(c) <= 0x7E for c in f) for f in fields[2:4] + fields[5:7]))

    def test_view_merge_bounds_long_tool_names(self):
        out = self.viewx(self.vx(1, 3, 1, 1, (1, "N" * 200, "O" * 200)))
        fields = out[0].split("\t")
        self.assertEqual((len(fields[2]), len(fields[3])), (47, 23))


    # ---- Layout N, announcements and HA questions (plan 04-09, HA-05, HA-06) ----
    def test_layout_n_is_a_label_row_and_a_three_line_text_row(self):
        n = self.layout(LAYOUT_N, 0)
        self.assertEqual((n["req_y"], n["req_h"], n["resp_y"], n["resp_h"]), (296, 24, 328, 84))
        self.assertEqual((n["has_badge"], n["badge_y"], n["tool_slots"], n["tool_a_y"], n["tool_b_y"]), (0, 0, 0, 0, 0))
        self.assertEqual(self.layout(LAYOUT_N, 2), n)  # N never carries tool rows

    def prompt(self, *views):
        """views: (turn_id, kind, request_text, prompt_text); returns one dict per merge."""
        stdin = "".join("M %d %d\t%s|%s\n" % v for v in views).encode()
        out = []
        for line in self.run_h(["prompt"], stdin).splitlines():
            head, _, held = line.partition("\t")
            verdict, turn, kind, layout, rest = head.split(" ", 4)
            label, show = rest.rsplit(" ", 1)
            out.append({"verdict": verdict, "turn": int(turn), "kind": int(kind), "layout": layout,
                        "label": label, "show": int(show), "text": held})
        return out

    def test_prompt_kind_selects_layout_n_with_its_label(self):
        a, q = self.prompt((1, PROMPT_ANNOUNCE, "", "Dinner is ready"), (2, PROMPT_QUESTION, "", "Lock the door?"))
        self.assertEqual((a["layout"], a["label"], a["show"], a["text"]), (str(LAYOUT_N), "Announcement", 1, "Dinner is ready"))
        self.assertEqual((q["layout"], q["label"], q["show"]), (str(LAYOUT_N), "Home Assistant asks", 1))
        self.assertIn("Home Assistant asks", MODEL_H.read_text())

    def test_prompt_none_keeps_the_phase_3_layouts(self):
        (n,) = self.prompt((1, PROMPT_NONE, "turn on the lamp", ""))
        self.assertEqual((n["layout"], n["label"], n["show"]), ("-", "-", 0))

    def test_empty_prompt_text_gives_the_label_row_only(self):
        a, q = self.prompt((1, PROMPT_ANNOUNCE, "", ""), (2, PROMPT_QUESTION, "", ""))
        self.assertEqual((a["layout"], a["show"]), (str(LAYOUT_N), 0))
        self.assertEqual((q["layout"], q["show"]), (str(LAYOUT_N), 0))

    def test_a_question_with_a_transcript_selects_layout_h(self):
        asked, answered = self.prompt((7, PROMPT_QUESTION, "", "Lock the door?"),
                                      (7, PROMPT_QUESTION, "yes please", ""))
        self.assertEqual(asked["layout"], str(LAYOUT_N))
        self.assertEqual((answered["layout"], answered["label"]), (str(LAYOUT_H), "-"))
        # an announcement never has a transcript
        (ann,) = self.prompt((8, PROMPT_ANNOUNCE, "stray", "Hello"))
        self.assertEqual(ann["layout"], str(LAYOUT_N))

    def test_prompt_survives_the_turn_and_clears_on_the_next(self):
        a, b, c = self.prompt((3, PROMPT_ANNOUNCE, "", "Hello"), (3, PROMPT_NONE, "", ""), (4, PROMPT_NONE, "hi", ""))
        self.assertEqual((a["kind"], a["text"]), (PROMPT_ANNOUNCE, "Hello"))
        self.assertEqual((b["kind"], b["text"]), (PROMPT_ANNOUNCE, "Hello"))  # same turn: kept
        self.assertEqual((c["kind"], c["text"], c["layout"]), (PROMPT_NONE, "", "-"))  # new turn: cleared

    def test_prompt_text_is_sanitised_and_bounded(self):
        (p,) = self.prompt((1, PROMPT_ANNOUNCE, "", "Caf\u00e9 \u2018hi\u2019 x"))
        self.assertEqual(p["text"], "Cafe 'hi' x")
        (long,) = self.prompt((1, PROMPT_ANNOUNCE, "", "x" * 400))
        self.assertEqual(len(long["text"]), 255)

    def test_an_older_turn_prompt_is_dropped(self):
        a, b = self.prompt((5, PROMPT_QUESTION, "", "Newer?"), (4, PROMPT_ANNOUNCE, "", "Older"))
        self.assertEqual((b["verdict"], b["kind"], b["text"]), ("DROP", PROMPT_QUESTION, "Newer?"))

    # ---- timers, ring and camera dot (plan 04-09, HA-04, PRES-03) ----
    def clock(self, seconds):
        return self.run_h(["clock", seconds]).rstrip("\n")

    def chip(self, *timers):
        """timers: (name, remaining_s, due)."""
        args = ["chip", len(timers)] + ["%s:%d:%d" % t for t in timers]
        return self.run_h(args).rstrip("\n")

    def test_clock_formats(self):
        self.assertEqual([self.clock(s) for s in (272, 9, 0, 59, 600, 3599, 3600, 3725, 36000)],
                         ["4:32", "0:09", "0:00", "0:59", "10:00", "59:59", "1:00:00", "1:02:05", "10:00:00"])

    def test_chip_text_named_more_and_unnamed(self):
        self.assertEqual(self.chip(("pasta", 272, 0)), "pasta 4:32")
        self.assertEqual(self.chip(("pasta", 272, 0), ("tea", 400, 0), ("eggs", 900, 0)), "pasta 4:32 +2")
        self.assertEqual(self.chip(("pasta", 272, 0), ("tea", 400, 0)), "pasta 4:32 +1")
        self.assertEqual(self.chip(("", 9, 0)), "Timer 0:09")
        self.assertEqual(self.chip(("pasta", 3725, 0)), "pasta 1:02:05")

    def test_chip_due_timer_waiting_during_a_turn_reads_zero(self):
        self.assertEqual(self.chip(("pasta", 0, 1)), "pasta 0:00")
        self.assertEqual(self.chip(("pasta", 17, 1)), "pasta 0:00")

    def test_chip_with_no_timer_is_empty(self):
        self.assertEqual(self.run_h(["chip", 0]).rstrip("\n"), "")

    def test_names_are_cut_to_nine_plus_dots_on_the_chip_and_eleven_on_the_card(self):
        self.assertEqual(self.chip(("abcdefghijklmnopqrst", 272, 0)), "abcdefghi... 4:32")
        self.assertEqual(self.run_h(["card", "abcdefghijklmnopqrst", 1]).rstrip("\n"), "abcdefghijk...")
        self.assertEqual(self.chip(("exactly12chr", 272, 0)), "exactly12chr 4:32")  # 12 characters stay
        self.assertEqual(self.run_h(["card", "exactly14chars", 1]).rstrip("\n"), "exactly14chars")

    def test_card_unnamed_slot_reads_timer_k(self):
        self.assertEqual(self.run_h(["card", "", 2]).rstrip("\n"), "Timer 2")

    def test_hostile_timer_names_are_sanitised(self):
        self.assertEqual(self.chip(("K\u00fcche\x1b\u65e5", 5, 0)), "Kuche ? 0:05")
        self.assertEqual(self.run_h(["card", "%s%n", 1]).rstrip("\n"), "%s%n")

    def ring(self, ringing, generic, name):
        return self.run_h(["ring", ringing, generic, name]).split("\n")[:2]

    def test_ring_lines(self):
        self.assertEqual(self.ring(1, 0, "pasta"), ["pasta is done", ""])
        self.assertEqual(self.ring(3, 0, "pasta"), ["pasta is done", "+2 more done"])
        self.assertEqual(self.ring(1, 1, "pasta"), ["Timer done", ""])
        self.assertEqual(self.ring(1, 0, ""), ["Timer done", ""])
        self.assertEqual(self.ring(2, 0, "a" * 30)[0], "aaaaaaaaa... is done")
        self.assertEqual(self.ring(2, 1, "x")[1], "+1 more done")
        self.assertIn('MA_FACE_RING_HINT "Tap or press to stop"', MODEL_H.read_text())

    def test_camera_dot_follows_the_stream_and_burn_in_cycle(self):
        self.assertEqual((self.run_h(["dot", 1]), self.run_h(["dot", 0])), ("1\n", "0\n"))
        self.assertEqual([int(self.run_h(["doty", m])) for m in (0, 9, 10, 20, 30, 40, 50, 60)],
                         [240, 240, 248, 232, 240, 240, 248, 232])

    # ---- camera consent prompt (plan 05-08, D-13) ----
    def test_consent_prompt_button_centres_hit_their_button(self):
        self.assertEqual(self.run_h(["consenthit", 144, 340]).strip(), "HIT deny")
        self.assertEqual(self.run_h(["consenthit", 336, 340]).strip(), "HIT allow")

    def test_consent_prompt_edges_are_inside_and_one_pixel_out_is_not(self):
        # (x0, x1) inclusive columns and (y0, y1) inclusive rows of each button
        for name, (x0, x1) in (("deny", (64, 223)), ("allow", (256, 415))):
            for x in (x0, x1):
                for y in (304, 375):
                    self.assertEqual(self.run_h(["consenthit", x, y]).strip(), "HIT " + name, (x, y))
            for x, y in ((x0 - 1, 340), (x1 + 1, 340), (x0 + 10, 303), (x0 + 10, 376)):
                self.assertEqual(self.run_h(["consenthit", x, y]).strip(), "HIT none", (name, x, y))

    def test_consent_prompt_gap_between_the_buttons_answers_nothing(self):
        for x in (224, 225, 240, 255):
            self.assertEqual(self.run_h(["consenthit", x, 340]).strip(), "HIT none", x)

    def test_consent_prompt_panel_text_area_and_outside_answer_nothing(self):
        for x, y in ((240, 136), (100, 200), (240, 264), (60, 120), (431, 399), (0, 0), (479, 479),
                     (240, 111), (240, 400), (47, 340), (432, 340), (144, 280), (336, 303)):
            self.assertEqual(self.run_h(["consenthit", x, y]).strip(), "HIT none", (x, y))

    def test_consent_prompt_buttons_are_at_least_64_px_wide_and_high(self):
        header = MODEL_H.read_text()
        for macro in ("BTN_W", "BTN_H"):
            self.assertGreaterEqual(int(re.search(r"#define MA_FACE_CONSENT_%s\s+(\d+)" % macro, header).group(1)), 64, macro)
        # and the hit area really spans that much: count the hit pixels along one row and one column
        wide = sum(1 for x in range(0, 480) if self.run_h(["consenthit", x, 340]).strip() == "HIT deny")
        high = sum(1 for y in range(0, 480) if self.run_h(["consenthit", 144, y]).strip() == "HIT deny")
        self.assertGreaterEqual(wide, 64)
        self.assertGreaterEqual(high, 64)

    # ---- golden widths: the worst case never leaves its box ----
    ADVANCES = json.loads((HERE / "ma_face_host" / "montserrat_advances.json").read_text())

    def px(self, font, text):
        adv = self.ADVANCES["fonts"][str(font)]
        return sum((adv[str(ord(c))] + 8) >> 4 for c in text)

    def test_the_c_width_tables_equal_the_committed_advance_table(self):
        for font in (20, 24, 32):
            for code in range(0x20, 0x7F):
                self.assertEqual(int(self.run_h(["px", font, chr(code)])), self.px(font, chr(code)), (font, code))

    def test_golden_widths(self):
        limits = {"chip": 304, "ring": 384, "card": 200, "label": 384}
        worst = []
        for letter in ("W", "M", "w", "m", "@", "%"):
            for n in (3, 9, 11, 12, 14, 20, 47):
                name = letter * n
                for timers in (1, 2, 3):
                    for remaining in (0, 599, 3600, 36000):
                        entries = [(name, remaining, 0)] * timers
                        text = self.chip(*entries)
                        worst.append(("chip", text, self.px(24, text)))
                worst.append(("card", self.run_h(["card", name, 1]).rstrip("\n"), None))
                ring = self.ring(3, 0, name)[0]
                worst.append(("ring", ring, self.px(32, ring)))
        for kind, text, width in worst:
            if kind == "card":
                width = self.px(24, text)
            self.assertLessEqual(width, limits[kind], (kind, text, width))
        for kind, font, text in (("label", 20, "Home Assistant asks"), ("label", 20, "Announcement"),
                                 ("ring", 32, "Timer done"), ("ring", 24, "+2 more done"),
                                 ("ring", 24, "Tap or press to stop")):
            self.assertLessEqual(self.px(font, text), limits[kind], text)

    def test_the_cap_still_wins_for_narrow_names(self):
        # a name of narrow letters is cut by the 12 character rule, not by the width rule
        self.assertEqual(self.chip(("i" * 20, 272, 0)), "i" * 9 + "... 4:32")
        self.assertEqual(self.ring(1, 0, "i" * 20)[0], "i" * 9 + "... is done")

    # ---- Homie (plan 04-09, D-09, D-25) ----
    def homie_wanted(self, state, answerer):
        return int(self.run_h(["homie", state, answerer]))

    def test_homie_wanted_only_when_the_agent_answers_in_a_turn_or_idle_state(self):
        ANSWER_NONE, ANSWER_HA, ANSWER_HA_AI, ANSWER_AGENT = range(4)
        for state in (THINKING, THINKING_AGENT, SPEAKING, IDLE):
            self.assertEqual(self.homie_wanted(state, ANSWER_AGENT), 1, state)
            for other in (ANSWER_NONE, ANSWER_HA, ANSWER_HA_AI):
                self.assertEqual(self.homie_wanted(state, other), 0, (state, other))
        for state in (LISTENING, MUTED, ERROR, DISCONNECTED):
            self.assertEqual(self.homie_wanted(state, ANSWER_AGENT), 0, state)

    def homie_geom(self, size):
        parts = {}
        for line in self.run_h(["homie_geom", size]).splitlines():
            f = line.split()
            parts[f[0]] = tuple(int(x) for x in f[1:])
        return parts

    def test_homie_geom_full_reproduces_the_ui_spec_table(self):
        g = self.homie_geom("full")
        self.assertEqual(g["box"], (160, 144))
        self.assertEqual(g["chimney"], (112, 8, 20, 36, 4))
        self.assertEqual(g["body"], (24, 56, 112, 88, 20))
        # eyes 16 x 32 radius 8 centred at x 64 and 96, y 96; mouth 24 x 8 radius 4 centred at x 80, y 124
        self.assertEqual(g["eye_l"], (64 - 8, 96 - 16, 16, 32, 8))
        self.assertEqual(g["eye_r"], (96 - 8, 96 - 16, 16, 32, 8))
        self.assertEqual(g["mouth"], (80 - 12, 124 - 4, 24, 8, 4))
        self.assertEqual(g["roof"], (8, 56, 80, 8, 152, 56, 14))

    def test_homie_geom_mark_is_the_same_six_parts_inside_a_40_by_36_box(self):
        g = self.homie_geom("mark")
        self.assertEqual(g["box"], (40, 36))
        bw, bh = g["box"]
        for name in ("chimney", "body", "eye_l", "eye_r", "mouth"):
            x, y, w, h, r = g[name]
            self.assertTrue(x >= 0 and y >= 0 and x + w <= bw and y + h <= bh, (name, g[name]))
            self.assertTrue(w >= 2 and h >= 2, (name, g[name]))
        x1, y1, x2, y2, x3, y3, rw = g["roof"]
        self.assertGreaterEqual(rw, 2)
        for x, y in ((x1, y1), (x2, y2), (x3, y3)):  # round caps reach half the width further
            self.assertTrue(rw // 2 <= x <= bw - rw // 2 and rw // 2 <= y <= bh - rw // 2, (x, y, rw))

    def test_homie_mark_geometry(self):
        header = MODEL_H.read_text()
        mx = int(re.search(r"#define MA_FACE_MARK_X\s+(\d+)", header).group(1))
        my = int(re.search(r"#define MA_FACE_MARK_Y\s+(\d+)", header).group(1))
        self.assertEqual((mx, my), (32, 70))
        bw, bh = self.homie_geom("mark")["box"]
        mark = (mx, my, mx + bw, my + bh)  # half open x0, y0, x1, y1

        def clear(zone):
            x0, y0, x1, y1 = zone
            return mark[2] <= x0 or mark[0] >= x1 or mark[3] <= y0 or mark[1] >= y1

        self.assertTrue(clear((24, 24, 457, 69)), "chip zone x 24..456, y 24..68")
        self.assertTrue(clear((80, 76, 401, 101)), "title box x 80..400, y 76..100")
        self.assertTrue(clear((48, 112, 433, 393)), "body zone x 48..432, y 112..392")
        self.assertTrue(mark[0] >= 0 and mark[2] <= 480 and mark[1] >= 0 and mark[3] <= 480)


if __name__ == "__main__":
    unittest.main()
