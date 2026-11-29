#!/usr/bin/env python3
"""Tests for parse_malat.py (VOX-02 leg b, VOX-04): MALAT and MAPRIV lines in the exact
format that components/ma_voice prints. Logs here are synthetic text."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import parse_malat as pm  # noqa: E402


def malat(turn, outcome="ok", eos=1800, stt_end=2100, conv_end=2400, tts_url=2500,
          first_audio=2900, capture_open=60, idle=6000, press=0):
    def f(v):
        return "-" if v is None else str(v)
    return ("MALAT turn=%s outcome=%s press=%s capture_open=%s eos=%s stt_end=%s conv_end=%s "
            "tts_url=%s first_audio=%s idle=%s" % (turn, outcome, press, f(capture_open), f(eos),
                                                   f(stt_end), f(conv_end), f(tts_url),
                                                   f(first_audio), f(idle)))


def mapriv(boot_s=301, presses=0, turns=0, opens=0, frames=0):
    return ("MAPRIV boot_s=%s presses=%s turns=%s subscriber_opens=%s frames_sent=%s"
            % (boot_s, presses, turns, opens, frames))


def run_main(argv, stdin=None):
    out, err = io.StringIO(), io.StringIO()
    old_stdin = sys.stdin
    if stdin is not None:
        sys.stdin = io.StringIO(stdin)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = pm.main(argv)
            except SystemExit as exc:
                code = exc.code
    finally:
        sys.stdin = old_stdin
    return code, out.getvalue(), err.getvalue()


THREE_TURNS = "\n".join([
    malat(1, eos=1800, stt_end=2100, conv_end=2400, tts_url=2500, first_audio=2900),
    malat(2, eos=2000, stt_end=2500, conv_end=2900, tts_url=3000, first_audio=3400),
    malat(3, eos=1500, stt_end=1700, conv_end=2000, tts_url=2150, first_audio=2400),
]) + "\n"


class LatencyCases(unittest.TestCase):
    def test_three_ok_turns_give_rows_median_and_max(self):
        code, out, err = run_main(["-"], THREE_TURNS)
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        rows = [l for l in lines if l.split() and l.split()[0] in ("1", "2", "3")]
        self.assertEqual(len(rows), 3)
        # turn 1: eos to first audio 1100, stages 300 300 100 400
        self.assertEqual(rows[0].split()[2:7], ["1100", "300", "300", "100", "400"])
        self.assertIn("summary over 3 ok turns", out)
        median = [l for l in lines if l.strip().startswith("eos_to_first_audio")][0]
        self.assertIn("median 1100", median)
        self.assertIn("max 1400", median)      # turn 2: 3400 - 2000

    def test_json_has_stage_deltas_median_and_max(self):
        code, out, err = run_main(["--format", "json", "-"], THREE_TURNS)
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["turns"][0]["eos_to_first_audio"], 1100)
        self.assertEqual(data["turns"][0]["eos_to_stt_end"], 300)
        self.assertEqual(data["turns"][0]["stt_end_to_conv_end"], 300)
        self.assertEqual(data["turns"][0]["conv_end_to_tts_url"], 100)
        self.assertEqual(data["turns"][0]["tts_url_to_first_audio"], 400)
        s = data["summary"]
        self.assertEqual(s["turns"], 3)
        self.assertEqual(s["eos_to_first_audio"], {"median": 1100, "max": 1400})
        self.assertEqual(s["eos_to_stt_end"], {"median": 300, "max": 500})

    def test_median_of_an_even_count_is_the_midpoint(self):
        log = malat(1, eos=1000, first_audio=1500, stt_end=1100, conv_end=1200, tts_url=1300) + "\n" + \
            malat(2, eos=1000, first_audio=1700, stt_end=1100, conv_end=1200, tts_url=1300) + "\n"
        code, out, err = run_main(["--format", "json", "-"], log)
        self.assertEqual(json.loads(out)["summary"]["eos_to_first_audio"]["median"], 600)

    def test_cancelled_turn_is_listed_but_not_summarised(self):
        log = THREE_TURNS + malat(4, outcome="cancel", eos=None, stt_end=None, conv_end=None,
                                  tts_url=None, first_audio=None) + "\n"
        code, out, err = run_main(["--format", "json", "-"], log)
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(len(data["turns"]), 4)
        self.assertEqual(data["summary"]["turns"], 3)
        self.assertFalse(data["turns"][3]["in_summary"])
        self.assertIsNone(data["turns"][3]["eos_to_first_audio"])
        code, out, err = run_main(["-"], log)
        self.assertIn("4  cancel", out.replace("   ", "  "))
        self.assertIn("1 turn listed but left out", out)

    def test_error_turn_with_every_stage_is_still_left_out(self):
        log = malat(1, outcome="error_pipeline_error") + "\n" + malat(2) + "\n"
        code, out, err = run_main(["--format", "json", "-"], log)
        self.assertEqual(json.loads(out)["summary"]["turns"], 1)

    def test_no_ok_turn_prints_a_clear_line(self):
        log = malat(1, outcome="cancel", eos=None, stt_end=None, conv_end=None, tts_url=None,
                    first_audio=None) + "\n"
        code, out, err = run_main(["-"], log)
        self.assertEqual(code, 0, err)
        self.assertIn("nothing to summarise", out)

    def test_prefix_colour_and_carriage_return_parse(self):
        log = ("I (1234) ma_voice: " + malat(1) + "\r\n"
               "\x1b[0;32mI (5678) ma_voice: " + malat(2) + "\x1b[0m\r\n")
        code, out, err = run_main(["--format", "json", "-"], log)
        self.assertEqual(code, 0, err)
        self.assertEqual([t["turn"] for t in json.loads(out)["turns"]], [1, 2])

    def test_a_repeated_line_counts_once(self):
        code, out, err = run_main(["--format", "json", "-"], malat(1) + "\n" + malat(1) + "\n")
        data = json.loads(out)
        self.assertEqual((len(data["turns"]), data["duplicates"]), (1, 1))


class FirmwareFormatCases(unittest.TestCase):
    """The literal lines pinned by tools/ci/test_ma_voice_host.py (plan 02-02)."""

    def test_lines_the_firmware_formatter_prints_parse(self):
        log = ("MALAT turn=1 outcome=ok press=0 capture_open=200 eos=2380 stt_end=2500 "
               "conv_end=2680 tts_url=2890 first_audio=3260 idle=4800\n"
               "MALAT turn=2 outcome=cancel press=0 capture_open=- eos=- stt_end=- conv_end=- "
               "tts_url=- first_audio=- idle=50\n"
               "MAPRIV boot_s=300 presses=1 turns=1 subscriber_opens=1 frames_sent=10\n")
        code, out, err = run_main(["--format", "json", "-"], log)
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["turns"][0]["eos_to_first_audio"], 880)
        self.assertEqual(data["summary"]["turns"], 1)
        code, out, err = run_main(["--check-privacy", "-"], log)
        self.assertEqual(code, 3)       # the only MAPRIV line has a press: window not proven


class BrainFieldCases(unittest.TestCase):
    """Phase 3 appends brain= and brain_end=; the Phase 2 line shape keeps parsing."""

    def test_a_phase_3_line_with_the_brain_pair_parses(self):
        log = (malat(1) + " brain=agent brain_end=2750\n" + malat(2) + " brain=none brain_end=-\n" +
               malat(3) + " brain=ha_ai brain_end=2700\n")
        code, out, err = run_main(["--format", "json", "-"], log)
        self.assertEqual(code, 0, err)
        turns = json.loads(out)["turns"]
        self.assertEqual([(t["brain"], t["brain_end"]) for t in turns],
                         [("agent", 2750), ("none", None), ("ha_ai", 2700)])

    def test_a_phase_2_line_without_the_pair_still_parses_with_empty_brain_columns(self):
        code, out, err = run_main(["--format", "json", "-"], THREE_TURNS)
        self.assertEqual(code, 0, err)
        turns = json.loads(out)["turns"]
        self.assertEqual([(t["brain"], t["brain_end"]) for t in turns], [(None, None)] * 3)
        code, out, _ = run_main(["-"], THREE_TURNS)
        self.assertIn("brain_end", out)

    def test_a_bad_brain_name_or_a_half_pair_is_malformed(self):
        for tail in (" brain=claw brain_end=1", " brain=agent", " brain_end=1", " brain=agent brain_end=x"):
            code, _, err = run_main(["-"], malat(1) + tail + "\n")
            self.assertEqual(code, 1, tail)


class MalformedCases(unittest.TestCase):
    def assert_bad(self, line, text=None):
        code, out, err = run_main(["-"], line + "\n")
        self.assertEqual(code, 1, line)
        self.assertIn("line 1", err)

    def test_malformed_lines_exit_1(self):
        good = malat(1)
        for bad in (
            good.replace(" outcome=ok", ""),                       # a key missing
            good.replace("eos=1800", "eos=abc"),                   # not a number
            good.replace("eos=1800", "eos=-5"),                    # negative
            good.replace("outcome=ok", "outcome=maybe"),           # unknown outcome
            good + " extra=1",                                     # an extra key
            good.replace("eos=1800 stt_end=2100", "stt_end=2100 eos=1800"),   # out of order
            good.replace("turn=1", "turn=-"),                      # turn cannot be -
            good.replace("stt_end=2100", "stt_end=1000"),          # a stage earlier than eos
            good.replace("eos=1800", "eos=99999999999"),           # beyond 32 bits
        ):
            self.assert_bad(bad)

    def test_no_malat_line_exits_2(self):
        code, out, err = run_main(["-"], "I (1) boot: nothing here\n" + mapriv() + "\n")
        self.assertEqual(code, 2)
        self.assertIn("no MALAT line", err)

    def test_missing_file_exits_1_and_bad_usage_exits_64(self):
        code, _, _ = run_main(["/nonexistent/log.txt"])
        self.assertEqual(code, 1)
        code, _, _ = run_main([])
        self.assertEqual(code, 64)
        code, _, _ = run_main(["--format", "xml", "-"], "")
        self.assertEqual(code, 64)

    def test_json_out_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "r.json")
            code, out, err = run_main(["--json-out", path, "-"], THREE_TURNS)
            self.assertEqual(code, 0, err)
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["summary"]["turns"], 3)


class PrivacyCases(unittest.TestCase):
    def check(self, log):
        return run_main(["--check-privacy", "-"], log)

    def test_clean_idle_counters_pass(self):
        code, out, err = self.check(mapriv(boot_s=301) + "\n")
        self.assertEqual(code, 0, err)
        self.assertIn("privacy: PASS", out)

    def test_boot_line_and_five_minute_line_both_clean_pass(self):
        code, out, err = self.check(mapriv(boot_s=2) + "\n" + mapriv(boot_s=300) + "\n")
        self.assertEqual(code, 0, err)

    def test_a_subscriber_open_without_a_press_fails(self):
        code, out, err = self.check(mapriv(boot_s=301, opens=1) + "\n")
        self.assertEqual(code, 1)
        self.assertIn("privacy: FAIL", out)
        self.assertIn("subscriber_opens=1", out)

    def test_a_frame_sent_without_a_press_fails(self):
        code, out, err = self.check(mapriv(boot_s=301, frames=640) + "\n")
        self.assertEqual(code, 1)

    def test_a_violation_before_the_window_still_fails(self):
        code, out, err = self.check(mapriv(boot_s=40, frames=1) + "\n" + mapriv(boot_s=301) + "\n")
        self.assertEqual(code, 1)

    def test_window_not_reached_exits_3(self):
        code, out, err = self.check(mapriv(boot_s=299) + "\n" + mapriv(boot_s=10) + "\n")
        self.assertEqual(code, 3)
        self.assertIn("INCOMPLETE", out)

    def test_a_pressed_line_does_not_count_for_the_window_and_may_open(self):
        log = mapriv(boot_s=500, presses=2, turns=2, opens=2, frames=900) + "\n"
        code, out, err = self.check(log)
        self.assertEqual(code, 3)
        log += mapriv(boot_s=310) + "\n"
        code, out, err = self.check(log)
        self.assertEqual(code, 0, err)

    def test_no_mapriv_line_exits_2_even_with_malat_lines(self):
        code, out, err = self.check(THREE_TURNS)
        self.assertEqual(code, 2)
        self.assertIn("no MAPRIV line", err)

    def test_malat_not_needed_with_check_privacy_but_table_prints_when_present(self):
        code, out, err = self.check(THREE_TURNS + mapriv(boot_s=305) + "\n")
        self.assertEqual(code, 0, err)
        self.assertIn("summary over 3 ok turns", out)
        self.assertIn("privacy: PASS", out)

    def test_malformed_mapriv_exits_1(self):
        for bad in (mapriv().replace("frames_sent=0", "frames_sent=x"),
                    mapriv().replace(" turns=0", ""),
                    mapriv().replace("boot_s=301 presses=0", "presses=0 boot_s=301")):
            code, out, err = self.check(bad + "\n")
            self.assertEqual(code, 1, bad)

    def test_prefix_and_colour_parse(self):
        code, out, err = self.check("\x1b[0;32mI (301000) ma_voice: " + mapriv() + "\x1b[0m\r\n")
        self.assertEqual(code, 0, err)

    def test_privacy_result_is_in_the_json(self):
        code, out, err = run_main(["--check-privacy", "--format", "json", "-"],
                                  mapriv(opens=3) + "\n")
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual(data["privacy"]["verdict"], "FAIL")
        self.assertEqual(data["privacy"]["violations"][0]["subscriber_opens"], 3)


if __name__ == "__main__":
    unittest.main()
