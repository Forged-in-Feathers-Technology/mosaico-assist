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
        start = ["mode 0 on", "stream 50 1", "cam 50 ok"]
        self.assertEqual(self.run_script(start), ["ACT START_STREAM", "STATE clear"])
        # four samples are not yet 1,000 ms; the fifth, exactly 1,000 ms after the first, confirms
        self.assertEqual(self.run_script(start + ["face 20000 1", "face 20300 1", "face 20600 1", "face 20900 1"]),
                         ["ACT START_STREAM", "STATE clear"])
        out = self.run_script(start + ["face 20000 1", "face 20300 1", "face 20600 1", "face 20900 1", "face 21000 1"])
        self.assertEqual(out, ["ACT START_STREAM", "STATE clear", "ACT PUBLISH occupied", "ACT WAKE", "STATE occupied"])
        # no face from 21250: the last face is 21000, CLEAR comes clear_ms (120,000) after it and only once
        gone = start + ["face 20000 1", "face 20300 1", "face 20600 1", "face 20900 1", "face 21000 1",
                        "face 21250 0", "tick 140999"]
        self.assertEqual(self.run_script(gone)[5:], [])
        self.assertEqual(self.run_script(gone + ["tick 141000", "tick 141500", "face 142000 0"])[5:],
                         ["ACT PUBLISH clear", "STATE clear"])

    def test_repeated_samples_publish_nothing_and_a_non_face_sample_restarts_the_run(self):
        base = ["mode 0 on"]
        out = self.run_script(base + ["face 1000 1", "face 1500 1", "face 1900 1", "face 2000 0", "face 2100 1",
                                      "face 2600 1", "face 3000 1"])
        self.assertEqual(out, ["ACT START_STREAM", "STATE clear"])  # run restarted at 2100: 3000 is only 900 ms
        out = self.run_script(base + ["face 1000 1", "face 1500 1", "face 2000 1", "face 2300 1", "face 5000 1"])
        self.assertEqual(out[2:], ["ACT PUBLISH occupied", "ACT WAKE", "STATE occupied"])  # once, then nothing more

    def test_the_wake_needs_ten_seconds_without_a_face(self):
        first = ["mode 0 on"] + faces(1000, 2000, 500)
        # next run starts 5,000 ms after the last face: occupied already, no WAKE
        out = self.run_script(first + ["face 2500 0"] + faces(7000, 8000, 500))
        self.assertEqual(out[2:], ["ACT PUBLISH occupied", "ACT WAKE", "STATE occupied"])
        out = self.run_script(first + ["face 2500 0", "face 11999 0"] + faces(12000, 13000, 500))
        self.assertEqual(out[5:], ["ACT WAKE"])


if __name__ == "__main__":
    unittest.main()
