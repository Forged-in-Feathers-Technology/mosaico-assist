#!/usr/bin/env python3
"""Host test for components/ma_presence/ma_presence_core.c (PRES-01, PRES-02, PRES-04; D-13, D-15, D-19, D-20, D-24).

The pure presence core is compiled with the host C compiler (strict flags) and driven by
tools/ci/ma_presence_host/harness.c, one command per line on a fake clock. The camera and esp-dl glue
(plan 04-19) needs the board and is not covered here; its only input to the core is one boolean per sample.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
HARNESS = HERE / "ma_presence_host" / "harness.c"
PRES = ROOT / "components" / "ma_presence"


def compile_harness(out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
           "-I", str(PRES / "include"), str(PRES / "ma_presence_core.c"), str(HARNESS), "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


def faces(start, end, step=300):
    """Face samples from start to end inclusive; the last sample lands exactly on `end`."""
    lines, t = [], start
    while t < end:
        lines.append("face %d 1" % t)
        t += step
    lines.append("face %d 1" % end)
    return lines


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_presence_host"
        compile_harness(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_script(self, lines):
        done = subprocess.run([str(self.binary)], input=("\n".join(lines) + "\n").encode("utf-8"),
                              capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode("utf-8").splitlines()


class WalkUpAndLeaveTracer(HostCase):
    def test_someone_walks_up_and_leaves_gives_one_occupied_one_wake_one_clear(self):
        start = ["restore on", "mode 0 on", "stream 50 1", "cam 50 ok"]
        self.assertEqual(self.run_script(start), ["ACT START_STREAM", "STATE clear"])
        # the first face wakes the screen at once; four samples are not yet 1,000 ms, the fifth (exactly
        # 1,000 ms after the first) confirms and publishes
        self.assertEqual(self.run_script(start + ["face 20000 1", "face 20300 1", "face 20600 1", "face 20900 1"]),
                         ["ACT START_STREAM", "STATE clear", "ACT WAKE"])
        out = self.run_script(start + ["face 20000 1", "face 20300 1", "face 20600 1", "face 20900 1", "face 21000 1"])
        self.assertEqual(out, ["ACT START_STREAM", "STATE clear", "ACT WAKE", "ACT PUBLISH occupied", "STATE occupied"])
        # no face from 21250: the last face is 21000, CLEAR comes clear_ms (120,000) after it and only once
        gone = start + ["face 20000 1", "face 20300 1", "face 20600 1", "face 20900 1", "face 21000 1",
                        "face 21250 0", "tick 140999"]
        self.assertEqual(self.run_script(gone)[5:], [])
        self.assertEqual(self.run_script(gone + ["tick 141000", "tick 141500", "face 142000 0"])[5:],
                         ["ACT PUBLISH clear", "STATE clear"])

    def test_repeated_samples_publish_nothing_and_only_a_long_miss_restarts_the_run(self):
        base = ["restore on", "mode 0 on"]
        # a gap over miss_ms (5,000) restarts the run at 7000: 7900 is only 900 ms into it
        out = self.run_script(base + ["face 1000 1", "face 1500 1", "face 1900 1", "face 4000 0", "face 6901 0",
                                      "face 7000 1", "face 7500 1", "face 7900 1"])
        self.assertEqual(out, ["ACT START_STREAM", "STATE clear", "ACT WAKE"])  # the wake at 1000 only
        out = self.run_script(base + ["face 1000 1", "face 1500 1", "face 1900 1", "face 4000 0", "face 6901 0",
                                      "face 7000 1", "face 7500 1", "face 8000 1"])
        # the run from 7000 confirms; faces 5.1 s earlier, so no second wake (wake_gap 10 s)
        self.assertEqual(out[2:], ["ACT WAKE", "ACT PUBLISH occupied", "STATE occupied"])
        out = self.run_script(base + ["face 1000 1", "face 1500 1", "face 2000 1", "face 2300 1", "face 5000 1"])
        self.assertEqual(out[2:], ["ACT WAKE", "ACT PUBLISH occupied", "STATE occupied"])  # once, then nothing more

    def test_glances_with_misses_between_confirm(self):
        # 04-20 bench: the model fires only while the person looks at the camera; misses inside miss_ms keep the run
        out = self.run_script(["restore on", "mode 0 on", "face 1000 1", "face 1300 0", "face 1600 0", "face 2500 0",
                               "face 3000 1"])
        self.assertEqual(out[2:], ["ACT WAKE", "ACT PUBLISH occupied", "STATE occupied"])
        out = self.run_script(["cfg 1000 120000 10000 stop 1000", "restore on", "mode 0 on", "face 1000 1", "face 2500 0",
                               "face 3000 1"])
        self.assertNotIn("ACT PUBLISH occupied", out)  # a shorter miss window ends the run at 2500

    def test_the_wake_needs_ten_seconds_without_a_face(self):
        first = ["restore on", "mode 0 on"] + faces(1000, 2000, 500)
        # next run starts 5,000 ms after the last face: occupied already, no WAKE
        out = self.run_script(first + ["face 2500 0"] + faces(7000, 8000, 500))
        self.assertEqual(out[2:], ["ACT WAKE", "ACT PUBLISH occupied", "STATE occupied"])
        out = self.run_script(first + ["face 2500 0", "face 11999 0"] + faces(12000, 13000, 500))
        self.assertEqual(out[5:], ["ACT WAKE"])


# streaming and occupied at 21000 (stream open, camera ok), default cfg (stop strategy)
OCC = ["restore on", "mode 0 on", "stream 50 1", "cam 50 ok"] + faces(20000, 21000, 250)
OCC_OUT = ["ACT START_STREAM", "STATE clear", "ACT WAKE", "ACT PUBLISH occupied", "STATE occupied"]
LINE_RE = re.compile(r"^(ACT (START_STREAM|STOP_STREAM|DISCARD|PUBLISH (occupied|clear)|WAKE|CONSENT_(ASK|CLOSE)|CONSENT_SAVE (off|on|ha))"
                     r"|STATE (off|wait|clear|occupied|nocam|error|ask|denied)|MAPRES( [a-z_]+=\d+)+)$")
SHAPE_SCRIPTS = [
    OCC + ["turn 22000 1", "face 22500 1", "turn 23000 0", "tick 143000", "mapres"],
    OCC + ["cfg 1000 120000 10000 hold", "turn 22000 1", "face 22500 1", "turn 23000 0", "mapres"],
    ["restore ha", "mode 0 ha", "remote 10 1", "remote 20 0", "cam 30 none", "cam 40 error", "mode 50 off", "mapres"],
    OCC + ["mode 30000 off", "remote 31000 1", "mode 32000 ha", "mapres", "state"],
    ["mode 0 on", "stream 5 1", "cam 6 ok", "shown 100 1", "consent 200 allow", "mode 300 ha", "shown 400 1",
     "tick 40000", "mode 41000 off", "mapres", "state"],
]


class TurnPause(HostCase):
    def test_stop_strategy_stops_the_stream_ignores_samples_and_restarts_the_countdown_at_turn_end(self):
        out = self.run_script(OCC + ["turn 22000 1", "face 22500 1", "face 23000 1", "turn 25000 0"])
        self.assertEqual(out[len(OCC_OUT):], ["ACT STOP_STREAM", "ACT START_STREAM", "ACT DISCARD"])
        script = OCC + ["turn 22000 1", "face 22500 1", "face 23000 1", "turn 25000 0"]
        # the countdown was frozen during the turn and restarts at its end: CLEAR at 25000 + 120000
        out = self.run_script(script + ["tick 144999", "mapres"])
        self.assertNotIn("ACT PUBLISH clear", out)
        self.assertIn("paused_ignored=2", out[-1])
        self.assertIn("faces=5", out[-1])  # the paused samples are not counted as faces
        out = self.run_script(script + ["tick 145000"])
        self.assertEqual(out[-2:], ["ACT PUBLISH clear", "STATE clear"])
        # no clear while the turn is still running, however long
        out = self.run_script(OCC + ["turn 22000 1", "tick 900000"])
        self.assertEqual(out[len(OCC_OUT):], ["ACT STOP_STREAM"])

    def test_the_first_sample_after_resume_starts_a_fresh_run(self):
        out = self.run_script(["restore on", "mode 0 on", "face 1000 1", "face 1500 1", "turn 1600 1", "turn 2000 0",
                               "face 2100 1", "face 2600 1", "face 3000 1", "face 3200 1"])
        # without the reset the run from 1000 would confirm at once; the run restarts at 2100 and confirms at 3200
        # faces were seen 1.1 s earlier, so the confirmation publishes occupied but does not wake
        self.assertEqual(out[-2:], ["ACT PUBLISH occupied", "STATE occupied"])
        self.assertEqual(out.count("ACT PUBLISH occupied"), 1)
        early = self.run_script(["restore on", "mode 0 on", "face 1000 1", "face 1500 1", "turn 1600 1", "turn 2000 0",
                                 "face 2100 1", "face 2600 1", "face 3000 1"])
        self.assertNotIn("ACT PUBLISH occupied", early)

    def test_hold_strategy_keeps_the_stream_and_only_discards_at_turn_end(self):
        out = self.run_script(OCC + ["cfg 1000 120000 10000 hold", "turn 22000 1", "face 22500 1"])
        self.assertEqual(out[len(OCC_OUT):], [])
        out = self.run_script(OCC + ["cfg 1000 120000 10000 hold", "turn 22000 1", "face 22500 1", "turn 23000 0",
                                     "mapres"])
        self.assertEqual(out[len(OCC_OUT):-1], ["ACT DISCARD"])
        self.assertIn("stream_stops=0", out[-1])
        self.assertIn("paused_ignored=1", out[-1])

    def test_a_turn_with_no_stream_wanted_emits_nothing(self):
        self.assertEqual(self.run_script(["turn 10 1", "turn 20 0"]), [])
        self.assertEqual(self.run_script(["restore ha", "mode 0 ha", "turn 10 1", "turn 20 0"]), ["STATE wait"])


class ModesAndRemote(HostCase):
    def test_mode_ha_follows_the_remote_and_publishes_clear_when_it_stops(self):
        self.assertEqual(self.run_script(["restore ha", "mode 0 ha"]), ["STATE wait"])
        self.assertEqual(self.run_script(["restore ha", "mode 0 ha", "remote 10 1"]), ["STATE wait", "ACT START_STREAM", "STATE clear"])
        out = self.run_script(["restore ha", "mode 0 ha", "remote 10 1"] + faces(20000, 21000, 250) + ["remote 22000 0"])
        self.assertEqual(out[-3:], ["ACT STOP_STREAM", "ACT PUBLISH clear", "STATE wait"])
        # remote already on when the user picks HA mode
        self.assertEqual(self.run_script(["restore ha", "remote 0 1", "mode 5 ha"]), ["ACT START_STREAM", "STATE clear"])

    def test_the_remote_changes_nothing_in_mode_off_or_on(self):
        self.assertEqual(self.run_script(["remote 1 1", "remote 2 0", "remote 3 1"]), [])
        self.assertEqual(self.run_script(["restore on", "mode 0 on", "remote 1 1", "remote 2 0", "remote 3 1"]),
                         ["ACT START_STREAM", "STATE clear"])

    def test_mode_off_is_the_master_and_clears_once(self):
        out = self.run_script(OCC + ["mode 30000 off", "remote 31000 1", "tick 32000", "mapres"])
        self.assertEqual(out[len(OCC_OUT):-1], ["ACT STOP_STREAM", "ACT PUBLISH clear", "ACT CONSENT_SAVE off", "STATE off"])
        self.assertIn("clear=1", out[-1])
        out = self.run_script(["restore ha", "mode 0 ha", "remote 1 1", "mode 2 off", "remote 3 0", "remote 4 1"])
        self.assertEqual(out.count("ACT START_STREAM"), 1)
        self.assertEqual(out[-3:], ["ACT STOP_STREAM", "ACT CONSENT_SAVE off", "STATE off"])

    def test_no_camera_and_camera_error_give_states_and_no_retry_loop(self):
        # (a change between on and ha now asks again, D-14, so the two modes run as separate scripts)
        out = self.run_script(["restore on", "cam 0 none", "mode 1 on", "remote 3 1", "remote 5 0"])
        self.assertNotIn("ACT START_STREAM", out)
        self.assertEqual(out, ["STATE nocam"])
        out = self.run_script(["restore ha", "cam 0 none", "mode 2 ha", "remote 3 1", "remote 5 0"])
        self.assertNotIn("ACT START_STREAM", out)
        self.assertEqual(out, ["STATE wait", "STATE nocam", "STATE wait"])
        out = self.run_script(["restore on", "mode 0 on", "cam 1 error", "tick 2", "tick 100000", "remote 200000 1", "mode 3 on"])
        self.assertEqual(out, ["ACT START_STREAM", "STATE clear", "STATE error"])
        out = self.run_script(["restore on", "mode 0 on", "cam 1 error", "cam 2 ok"])
        self.assertEqual(out, ["ACT START_STREAM", "STATE clear", "STATE error", "ACT START_STREAM", "STATE clear"])
        out = self.run_script(["restore on", "cam 0 none", "mode 1 on", "cam 2 ok"])
        self.assertEqual(out, ["STATE nocam", "ACT START_STREAM", "STATE clear"])

    def test_samples_are_ignored_when_the_camera_is_not_wanted(self):
        out = self.run_script(["restore ha", "face 1 1", "face 2000 1", "mode 3000 ha", "face 4000 1", "face 5000 1", "mapres"])
        self.assertEqual(out[-1], "MAPRES boot_s=5 samples=0 faces=0 paused_ignored=0 stream_starts=0 stream_stops=0 "
                                  "discards=0 occupied=0 clear=0 wakes=0 asks=0 allows=0 denies=0 timeouts=0")


class OutputShape(HostCase):
    def test_output_shape_counters_only(self):
        for script in SHAPE_SCRIPTS:
            for row in self.run_script(script):
                self.assertRegex(row, LINE_RE, script)
        out = self.run_script(SHAPE_SCRIPTS[0])
        self.assertEqual(out[-1], "MAPRES boot_s=143 samples=5 faces=5 paused_ignored=1 stream_starts=2 stream_stops=1 "
                                  "discards=1 occupied=1 clear=1 wakes=1 asks=0 allows=0 denies=0 timeouts=0")
        for word in ("box", "score", "size", "entity", "width", "height"):
            self.assertNotIn(word, out[-1])


class ClearDelayAndDefaults(HostCase):
    def test_clear_is_exact_for_every_web_value(self):
        for secs in (30, 60, 120, 300, 600):
            ms = secs * 1000
            last = 21000
            script = ["cfg 1000 %d 10000 stop" % ms] + OCC + ["tick %d" % (last + ms - 1)]
            self.assertEqual(self.run_script(script)[len(OCC_OUT):], [], secs)
            out = self.run_script(script + ["tick %d" % (last + ms), "tick %d" % (last + ms + 1)])
            self.assertEqual(out[len(OCC_OUT):], ["ACT PUBLISH clear", "STATE clear"], secs)

    def test_a_new_clear_applies_from_the_last_face_time(self):
        # last face 21000; at 100000 a shorter delay (30 s) is already over, so CLEAR is published at once
        out = self.run_script(OCC + ["tick 100000", "cfg 1000 30000 10000 stop"])
        self.assertEqual(out[len(OCC_OUT):], ["ACT PUBLISH clear", "STATE clear"])
        # a longer delay moves the deadline: nothing at 141000, clear at 21000 + 300000
        out = self.run_script(OCC + ["cfg 1000 300000 10000 stop", "tick 141000", "tick 320999"])
        self.assertEqual(out[len(OCC_OUT):], [])
        out = self.run_script(OCC + ["cfg 1000 300000 10000 stop", "tick 321000"])
        self.assertEqual(out[len(OCC_OUT):], ["ACT PUBLISH clear", "STATE clear"])

    def test_set_cfg_keeps_the_other_settings_working(self):
        out = self.run_script(["cfg 500 120000 2000 stop", "restore on", "mode 0 on", "face 100 1", "face 600 1"])
        self.assertEqual(out[-3:], ["ACT WAKE", "ACT PUBLISH occupied", "STATE occupied"])

    def test_default_off_d19(self):
        script = ["state", "wants", "mapres"]
        self.assertEqual(self.run_script(script)[:2], ["STATE off", "WANTS 0"])
        busy = ["remote %d 1" % t for t in (10, 20)] + ["face %d 1" % (100 + i * 500) for i in range(1000)]
        out = self.run_script(busy + ["turn 900000 1", "turn 900100 0", "tick 9000000", "cam 9000001 ok",
                                      "stream 9000002 1", "state", "wants", "mapres"])
        self.assertEqual(out[:-1], ["STATE off", "WANTS 0"])
        self.assertIn("samples=0", out[-1])
        self.assertIn("stream_starts=0", out[-1])
        self.assertNotIn("ACT START_STREAM", out)
        # only the device setting starts it
        self.assertEqual(self.run_script(["restore on", "mode 5 on", "wants"]), ["ACT START_STREAM", "STATE clear", "WANTS 1"])
        self.assertEqual(self.run_script(["restore ha", "remote 1 1", "mode 5 ha", "wants"]), ["ACT START_STREAM", "STATE clear", "WANTS 1"])
        self.assertEqual(self.run_script(["restore ha", "mode 5 ha", "wants"]), ["STATE wait", "WANTS 0"])


class Consent(HostCase):
    ASK = ["ACT CONSENT_ASK", "STATE ask"]

    def test_a_remote_mode_change_asks_and_only_an_on_device_allow_starts_the_camera(self):
        self.assertEqual(self.run_script(["mode 0 on"]), self.ASK)
        out = self.run_script(["mode 0 on", "stream 5 1", "cam 6 ok", "remote 7 1", "face 8 1", "wants"])
        self.assertEqual(out, self.ASK + ["WANTS 0"])
        out = self.run_script(["mode 0 on", "shown 100 1", "consent 200 allow", "wants"])
        self.assertEqual(out, self.ASK + ["ACT CONSENT_CLOSE", "ACT CONSENT_SAVE on", "ACT START_STREAM",
                                          "STATE clear", "WANTS 1"])
        self.assertEqual(self.run_script(["mode 0 ha"]), self.ASK)
        self.assertEqual(self.run_script(["mode 0 ha", "remote 1 1", "wants"]), self.ASK + ["WANTS 0"])

    def test_an_answer_needs_a_pending_visible_prompt(self):
        self.assertEqual(self.run_script(["mode 0 on", "consent 100 allow", "consent 101 deny", "wants"]),
                         self.ASK + ["WANTS 0"])
        self.assertEqual(self.run_script(["consent 100 allow", "shown 100 1", "consent 101 allow"]), [])
        out = self.run_script(["mode 0 on", "shown 100 1", "consent 200 allow", "consent 300 deny", "shown 400 1"])
        self.assertEqual(out[-1], "STATE clear")  # the second answer and the late shown say nothing

    def test_the_answer_window_starts_at_visible_and_denies_at_exactly_thirty_seconds(self):
        base = ["mode 0 on", "shown 100 1"]
        self.assertEqual(self.run_script(base + ["tick 30099"]), self.ASK)
        out = self.run_script(base + ["tick 30100", "tick 40000", "remote 40001 1", "face 40002 1", "stream 40003 1",
                                      "cam 40004 ok", "wants"])
        self.assertEqual(out, self.ASK + ["ACT CONSENT_CLOSE", "STATE denied", "WANTS 0"])
        self.assertEqual(self.run_script(["mode 0 on", "tick 99999999"]), self.ASK)  # never shown: no window

    def test_hiding_the_prompt_stops_the_window_and_showing_it_restarts_it(self):
        base = ["mode 0 on", "shown 100 1", "shown 5000 0", "tick 40000"]
        self.assertEqual(self.run_script(base), self.ASK)
        self.assertEqual(self.run_script(base + ["shown 40000 1", "tick 69999"]), self.ASK)
        self.assertEqual(self.run_script(base + ["shown 40000 1", "tick 70000"])[-2:],
                         ["ACT CONSENT_CLOSE", "STATE denied"])
        # a repeated shown does not extend the window
        self.assertEqual(self.run_script(["mode 0 on", "shown 100 1", "shown 20000 1", "tick 30100"])[-2:],
                         ["ACT CONSENT_CLOSE", "STATE denied"])

    def test_deny_leaves_the_camera_off_until_the_mode_is_set_to_off(self):
        out = self.run_script(["mode 0 on", "shown 100 1", "consent 200 deny", "mode 300 ha", "remote 400 1", "wants"])
        self.assertEqual(out, self.ASK + ["ACT CONSENT_CLOSE", "STATE denied", "WANTS 0"])
        out = self.run_script(["mode 0 on", "shown 100 1", "tick 30100", "mode 31000 off"])
        self.assertEqual(out[-1], "STATE off")
        self.assertNotIn("ACT CONSENT_SAVE off", out)  # nothing was granted
        out = self.run_script(["mode 0 on", "shown 100 1", "tick 30100", "mode 31000 off", "mode 32000 on"])
        self.assertEqual(out[-2:], self.ASK)  # off reset the denial: asks again
        out = self.run_script(["mode 0 on", "mode 100 off"])
        self.assertEqual(out[-2:], ["ACT CONSENT_CLOSE", "STATE off"])  # an open prompt is taken down

    def test_after_allow_in_ha_the_remote_starts_and_stops_with_no_prompt_until_the_mode_changes(self):
        out = self.run_script(["mode 0 ha", "shown 10 1", "consent 20 allow", "remote 30 1", "remote 40 0",
                               "remote 50 1"])
        self.assertEqual(out[2:], ["ACT CONSENT_CLOSE", "ACT CONSENT_SAVE ha", "STATE wait", "ACT START_STREAM",
                                   "STATE clear", "ACT STOP_STREAM", "STATE wait", "ACT START_STREAM", "STATE clear"])

    def test_a_change_between_on_and_ha_forgets_the_grant_and_asks_again(self):
        granted = ["mode 0 on", "shown 10 1", "consent 20 allow", "stream 30 1"]
        out = self.run_script(granted + ["mode 40 ha"])
        self.assertEqual(out[-4:], ["ACT STOP_STREAM", "ACT CONSENT_SAVE off", "ACT CONSENT_ASK", "STATE ask"])
        out = self.run_script(granted + ["mode 40 off"])
        self.assertEqual(out[-3:], ["ACT STOP_STREAM", "ACT CONSENT_SAVE off", "STATE off"])
        out = self.run_script(granted + ["mode 40 off", "mode 50 on"])
        self.assertEqual(out[-2:], self.ASK)

    def test_a_stored_grant_for_the_stored_mode_starts_without_a_prompt_and_any_other_grant_asks(self):
        out = self.run_script(["restore on", "mode 0 on"])
        self.assertEqual(out, ["ACT START_STREAM", "STATE clear"])
        out = self.run_script(["restore ha", "mode 0 on"])
        self.assertEqual(out, ["ACT CONSENT_SAVE off", "ACT CONSENT_ASK", "STATE ask"])
        self.assertEqual(self.run_script(["restore on", "mode 0 ha"])[-2:], self.ASK)
        self.assertEqual(self.run_script(["restore off", "mode 0 on"]), self.ASK)

    def test_only_an_on_device_allow_ever_emits_a_grant_to_store(self):
        script = []
        for i in range(10):
            t = i * 40000
            script += ["restore %s" % ("on" if i % 2 else "ha"), "mode %d %s" % (t, "ha" if i % 2 else "on"),
                       "remote %d %d" % (t + 1, i % 2), "shown %d 1" % (t + 2), "tick %d" % (t + 30002),
                       "shown %d 0" % (t + 30003), "mode %d off" % (t + 30004)]
        out = self.run_script(script)
        for row in out:
            self.assertNotIn("CONSENT_SAVE on", row)
            self.assertNotIn("CONSENT_SAVE ha", row)
        self.assertNotIn("ACT START_STREAM", out)
        # the same sequence with an Allow does save
        out = self.run_script(["mode 0 on", "shown 1 1", "consent 2 allow"])
        self.assertIn("ACT CONSENT_SAVE on", out)

    def test_state_names_and_counters(self):
        out = self.run_script(["mode 0 on", "state", "shown 1 1", "tick 30001", "state", "mapres"])
        self.assertEqual(out[1], "STATE ask")
        self.assertEqual(out[-2], "STATE denied")
        self.assertTrue(out[-1].endswith("asks=1 allows=0 denies=0 timeouts=1"), out[-1])
        out = self.run_script(["mode 0 on", "shown 1 1", "consent 2 deny", "mapres"])
        self.assertTrue(out[-1].endswith("asks=1 allows=0 denies=1 timeouts=0"), out[-1])
        out = self.run_script(["mode 0 on", "shown 1 1", "consent 2 allow", "mapres"])
        self.assertTrue(out[-1].endswith("asks=1 allows=1 denies=0 timeouts=0"), out[-1])


if __name__ == "__main__":
    unittest.main()
