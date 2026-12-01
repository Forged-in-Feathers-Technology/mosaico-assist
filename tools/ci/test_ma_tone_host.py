#!/usr/bin/env python3
"""Host test for components/ma_tone (D-18, UI-02 tones table).

The real source is compiled with the host C compiler and its samples are read back through
tools/ci/ma_tone_host/harness.c. This checks length, peak, click-free note edges and wave shape of
the rendered numbers. It does not play anything: how the tones sound on the speaker is a board check.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
COMP = ROOT / "components" / "ma_tone"
HARNESS = HERE / "ma_tone_host" / "harness.c"

RATE = 16000
LISTEN, END, ERROR, TIMER = 0, 1, 2, 3
# (hz, ms) per note, from the UI-SPEC tones table
NOTES = {LISTEN: [(523, 70), (784, 90)], END: [(784, 60), (523, 80)], ERROR: [(330, 240)],
         TIMER: [(880, 120), (0, 80), (880, 120), (0, 80), (880, 120)]}
ATTACK = 8 * RATE // 1000      # 128 samples
RELEASE = 16 * RATE // 1000    # 256 samples
PEAK_LIMIT = 8192              # 0.25 x 32767, rounded down


class ToneCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_tone_host"
        cc = shutil.which("gcc") or shutil.which("cc")
        if cc is None:
            raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
        cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow", "-I", str(COMP / "include"),
               str(COMP / "ma_tone.c"), str(HARNESS), "-lm", "-o", str(cls.binary)]
        done = subprocess.run(cmd, capture_output=True, text=True)
        if done.returncode != 0:
            raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))
        cls.cache = {}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_h(self, *args):
        done = subprocess.run([str(self.binary), *map(str, args)], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def render(self, tone):
        if tone not in self.cache:
            out = self.run_h("render", tone, RATE, 9000).splitlines()
            self.assertEqual(out[0], "ret=%d canary=ok" % sum(ms * RATE // 1000 for _, ms in NOTES[tone]))
            self.cache[tone] = [int(x) for x in out[1].split()]
        return self.cache[tone]

    def note_slices(self, tone):
        pos = 0
        for hz, ms in NOTES[tone]:
            n = ms * RATE // 1000
            yield hz, pos, n
            pos += n

    def test_lengths_at_16_khz(self):
        self.assertEqual(self.run_h("samples", LISTEN, RATE).strip(), "2560")
        self.assertEqual(self.run_h("samples", END, RATE).strip(), "2240")
        self.assertEqual(self.run_h("samples", ERROR, RATE).strip(), "3840")
        self.assertEqual(self.run_h("samples", TIMER, RATE).strip(), "8320")

    def test_peak_is_at_most_a_quarter_of_full_scale(self):
        for tone in (LISTEN, END, ERROR, TIMER):
            peak = max(abs(s) for s in self.render(tone))
            self.assertLessEqual(peak, PEAK_LIMIT, tone)
            self.assertGreater(peak, 6000, "tone %d is much quieter than 0.25 of full scale" % tone)

    def test_every_note_starts_and_ends_within_one_ramp_step_of_zero(self):
        for tone in (LISTEN, END, ERROR, TIMER):
            s = self.render(tone)
            for hz, pos, n in self.note_slices(tone):
                if hz == 0:
                    continue
                self.assertLessEqual(abs(s[pos]), PEAK_LIMIT // ATTACK + 1, (tone, pos))
                self.assertLessEqual(abs(s[pos + n - 1]), PEAK_LIMIT // RELEASE + 1, (tone, pos + n - 1))

    def test_the_error_tone_is_a_triangle(self):
        s = self.render(ERROR)
        mid = s[ATTACK + 2:len(s) - RELEASE - 2]  # the sustain part: ramps multiply the wave
        d2 = [mid[i + 1] - 2 * mid[i] + mid[i - 1] for i in range(1, len(mid) - 1)]
        outliers = sum(1 for d in d2 if abs(d) > 3)
        turning_points = 2 * 330 * (240 - 24) // 1000 + 2
        self.assertGreater(outliers, 0, "no turning points found")
        self.assertLessEqual(outliers, 2 * turning_points)
        # a sine of the same peak would have a second difference near 68 over most of its length
        self.assertLess(sum(1 for d in d2 if abs(d) > 3) / len(d2), 0.1)

    def test_listen_tone_rises_and_end_tone_falls(self):
        # zero crossings per note give the frequency
        def freq(samples):
            crossings = sum(1 for a, b in zip(samples, samples[1:]) if a < 0 <= b)
            return crossings * RATE / len(samples)

        for tone, expect in ((LISTEN, (523, 784)), (END, (784, 523))):
            s = self.render(tone)
            got = [freq(s[pos + ATTACK:pos + n - RELEASE]) for _, pos, n in self.note_slices(tone)]
            for g, e in zip(got, expect):
                self.assertAlmostEqual(g, e, delta=e * 0.1)

    def test_timer_tone_is_three_880_hz_beeps_with_silent_gaps(self):
        s = self.render(TIMER)
        self.assertEqual(len(s), 8320)
        bursts = [(0, 1920), (3200, 1920), (6400, 1920)]
        for start, n in bursts:
            body = s[start + ATTACK:start + n - RELEASE]
            crossings = sum(1 for a, b in zip(body, body[1:]) if a < 0 <= b)
            self.assertAlmostEqual(crossings * RATE / len(body), 880, delta=88)
            self.assertLessEqual(abs(s[start]), 1, "burst starts inside the envelope")
            self.assertLessEqual(abs(s[start + n - 1]), 1, "burst ends inside the envelope")
            self.assertGreater(max(abs(x) for x in s[start:start + n]), 6000)
        for start in (1920, 5120):
            self.assertTrue(all(x == 0 for x in s[start:start + 1280]), "gap at %d is not silent" % start)

    def test_a_buffer_that_is_too_small_gets_nothing(self):
        out = self.run_h("render", LISTEN, RATE, 2559).splitlines()
        self.assertEqual(out[0], "ret=0 canary=ok")
        out = self.run_h("render", LISTEN, RATE, 2560).splitlines()
        self.assertEqual(out[0], "ret=2560 canary=ok")


if __name__ == "__main__":
    unittest.main()
