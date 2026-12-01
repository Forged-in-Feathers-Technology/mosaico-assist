#!/usr/bin/env python3
"""Tests for check_soak.py (Phase 4 SC5): logs built in memory, one fixture per verdict."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "check_soak.py"

BANNER = "ESP-ROM:esp32s31-20260101\nI (400) boot: ESP-IDF v6.2\n"


def mark(seq, n, minute, int_free=60000, largest=30000, label=None):
    return ("I (%d) ma_memprobe: MAMEM seq=%d t_us=%d label=%s int_free=%d int_largest=%d "
            "dma_free=40000 dma_largest=20000 psram_free=3000000\n"
            % (minute * 60000, seq, 1_000_000 + minute * 60_000_000,
               label or "soak.%d" % n, int_free, largest))


def soak_log(count=70, tail_drop=0, low_at=None, extra="", banner=BANNER):
    """`count` marks a minute apart; the last five lose `tail_drop` bytes of int_free."""
    out = banner
    for i in range(count):
        free = 60000 - (tail_drop if i >= count - 5 else 0)
        if i == low_at:
            free = 19000
        out += mark(i, i, i, int_free=free)
    return out + extra


def judge(text, *args):
    with tempfile.TemporaryDirectory() as tmp:
        log, out = os.path.join(tmp, "soak.log"), os.path.join(tmp, "v.json")
        with open(log, "w", encoding="utf-8") as handle:
            handle.write(text)
        proc = subprocess.run([sys.executable, str(SCRIPT), log, "--json-out", out, *args],
                              capture_output=True, text=True, timeout=60)
        report = None
        if os.path.exists(out):
            with open(out, encoding="utf-8") as handle:
                report = json.load(handle)
        return proc.returncode, proc.stdout, report


class SoakCases(unittest.TestCase):
    def test_flat_hour_passes(self):
        code, out, report = judge(soak_log())
        self.assertEqual(code, 0, out)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["marks"], 70)

    def test_warmup_step_fails_strict_and_passes_with_warmup_marks(self):
        # 04-20 bench shape: flat, a one-time 3 KB step at mark 6 (first load), then flat
        text = BANNER + "".join(mark(i, i, i, int_free=60000 if i < 6 else 57000) for i in range(66))
        code, _, report = judge(text)
        self.assertEqual((code, report["reasons"]), (1, ["drift-int_free"]))
        code, out, report = judge(text, "--warmup-marks", "6")
        self.assertEqual(code, 0, out)
        self.assertEqual((report["verdict"], report["warmup_marks"]), ("PASS", 6))
        self.assertEqual(report["drift"]["int_free"]["change"], 0)

    def test_a_leak_after_the_warmup_still_fails(self):
        text = BANNER + "".join(mark(i, i, i, int_free=60000 if i < 6 else 57000 - 60 * i) for i in range(66))
        code, _, report = judge(text, "--warmup-marks", "6")
        self.assertEqual((code, report["reasons"]), (1, ["drift-int_free"]))

    def test_warmup_leaving_too_few_marks_is_incomplete_and_negative_is_usage(self):
        code, _, report = judge(soak_log(count=12), "--warmup-marks", "4")
        self.assertEqual((code, report["verdict"]), (3, "INCOMPLETE"))
        code, _, _ = judge(soak_log(), "--warmup-marks", "-1")
        self.assertEqual(code, 64)

    def test_last_five_3kb_lower_fails_drift(self):
        code, _, report = judge(soak_log(tail_drop=3072))
        self.assertEqual(code, 1)
        self.assertEqual(report["reasons"], ["drift-int_free"])

    def test_one_mark_at_19kb_fails_floor(self):
        code, _, report = judge(soak_log(low_at=30))
        self.assertEqual(code, 1)
        self.assertEqual(report["reasons"], ["floor"])

    def test_heap_error_line_fails(self):
        code, _, report = judge(soak_log(extra="E (123) ma_face: heap alloc failed (4096 bytes)\n"))
        self.assertEqual(code, 1)
        self.assertEqual(report["reasons"], ["heap"])

    def test_second_boot_fails_reboot(self):
        code, _, report = judge(soak_log(extra=BANNER + mark(0, 0, 80, label="soak.0")))
        self.assertEqual(code, 1)
        self.assertIn("reboot", report["reasons"])

    def test_banner_before_the_first_mark_is_the_normal_boot(self):
        self.assertEqual(judge(soak_log(banner=BANNER))[0], 0)

    def test_eight_marks_are_incomplete(self):
        code, _, report = judge(soak_log(count=8))
        self.assertEqual(code, 3)
        self.assertEqual(report["verdict"], "INCOMPLETE")

    def test_forty_minutes_fails_duration(self):
        code, _, report = judge(soak_log(count=41))
        self.assertEqual(code, 1)
        self.assertEqual(report["reasons"], ["duration"])

    def test_log_without_soak_marks_is_exit_2(self):
        self.assertEqual(judge(mark(0, 0, 0, label="boot.start"))[0], 2)


if __name__ == "__main__":
    unittest.main()
