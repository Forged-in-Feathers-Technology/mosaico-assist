#!/usr/bin/env python3
"""Host test for components/ma_face/ma_face_model.c (UI-01, UI-02, VOX-06).

The real source is compiled with the host C compiler and driven by tools/ci/ma_face_host/harness.c.
It checks the state precedence, the caption sanitiser (golden strings, bounded ASCII-only output),
the touch recogniser thresholds and the device error copy against the UI-SPEC text. It does not run
on the board.
"""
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
HARNESS = HERE / "ma_face_host" / "harness.c"
MODEL_H = INCLUDE / "ma_face_model.h"

# ma_face_state_t
IDLE, LISTENING, THINKING, SPEAKING, MUTED, ERROR, DISCONNECTED = range(7)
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
}


class FaceModelCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_face_host"
        cc = shutil.which("gcc") or shutil.which("cc")
        if cc is None:
            raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
        cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
               "-I", str(INCLUDE), str(SOURCE), str(HARNESS), "-o", str(cls.binary)]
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
    def resolve(self, link=UP, turn=T_IDLE, muted=0, error=0, until=0, now=1000):
        return int(self.run_h(["resolve", link, turn, muted, error, until, now]))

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

    def test_error_ids_match_the_voice_core_enum(self):
        header = (ROOT / "components" / "ma_voice" / "include" / "ma_voice_core.h").read_text()
        # Phase 3 appended ids after BUSY; they map to face ids explicitly in plan 03-09, never by number.
        body = re.search(r"typedef enum \{(.*?)\} ma_voice_error_t;", header, re.S).group(1)
        voice = re.findall(r"MA_VOICE_ERR_(\w+)", body)
        names = [n for n in voice if n != "NONE"][:6]  # NOTHING_HEARD to BUSY
        self.assertEqual(names[0], "NOTHING_HEARD")
        self.assertEqual(names[-1], "BUSY")
        model = MODEL_H.read_text()
        for index, name in enumerate(dict.fromkeys(names), start=1):
            self.assertRegex(model, r"MA_FACE_ERR_%s = %d," % (name, index))


if __name__ == "__main__":
    unittest.main()
