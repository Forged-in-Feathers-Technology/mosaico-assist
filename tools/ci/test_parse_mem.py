#!/usr/bin/env python3
"""Tests for parse_mem.py (FND-05): the MAMEM line format and the host parser.

Logs here are synthetic text; no board is involved."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import parse_mem as pm  # noqa: E402

SCRIPT = HERE / "parse_mem.py"


def line(seq, t_us, label, int_free=100000, int_largest=60000, dma_free=90000,
         dma_largest=50000, psram_free=8000000):
    return ("MAMEM seq=%s t_us=%s label=%s int_free=%s int_largest=%s dma_free=%s "
            "dma_largest=%s psram_free=%s" % (seq, t_us, label, int_free, int_largest,
                                              dma_free, dma_largest, psram_free))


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


class ParseLineCases(unittest.TestCase):
    def test_all_fields(self):
        row = pm.parse_line(line(7, 1234567, "board.pre", 1, 2, 3, 4, 5), 1)
        self.assertEqual(row, {"seq": 7, "t_us": 1234567, "label": "board.pre", "int_free": 1,
                               "int_largest": 2, "dma_free": 3, "dma_largest": 4,
                               "psram_free": 5})

    def test_missing_field_fails_for_every_field(self):
        for name in pm.FIELDS:
            tokens = [t for t in line(1, 2, "x").split() if not t.startswith(name + "=")]
            with self.assertRaises(pm.ParseError, msg=name) as ctx:
                pm.parse_line(" ".join(tokens), 3)
            self.assertIn("missing field: " + name, str(ctx.exception))
            self.assertEqual(ctx.exception.line, 3)

    def test_two_missing_fields_are_both_named(self):
        text = "MAMEM seq=1 t_us=2 label=x int_free=3 int_largest=4 dma_free=5"
        with self.assertRaises(pm.ParseError) as ctx:
            pm.parse_line(text, 1)
        self.assertIn("dma_largest, psram_free", str(ctx.exception))

    def test_empty_label_is_rejected(self):
        text = line(1, 2, "")
        self.assertIn("label= int_free", text)
        with self.assertRaises(pm.ParseError) as ctx:
            pm.parse_line(text, 1)
        self.assertIn("label is empty", str(ctx.exception))

    def test_label_characters_the_firmware_never_emits(self):
        for bad in ("a-b", "a/b", "a:b", "a,b", "café", "a=b"):
            with self.subTest(label=bad):
                with self.assertRaises(pm.ParseError):
                    pm.parse_line(line(1, 2, bad), 1)

    def test_label_with_space_is_rejected(self):
        with self.assertRaises(pm.ParseError):
            pm.parse_line(line(1, 2, "two words"), 1)

    def test_valid_label_characters(self):
        for good in ("boot", "board.pre", "wifi.start.post", "A_1.b", "unnamed", "0"):
            with self.subTest(label=good):
                self.assertEqual(pm.parse_line(line(1, 2, good), 1)["label"], good)

    def test_malformed_numbers(self):
        for field in pm.NUMBERS:
            for bad in ("", "12x", "-5", "+5", "1.5", "0x10", "1e3", "\u0663"):
                tokens = [t if not t.startswith(field + "=") else "%s=%s" % (field, bad)
                          for t in line(1, 2, "x").split()]
                with self.subTest(field=field, value=bad):
                    with self.assertRaises(pm.ParseError):
                        pm.parse_line(" ".join(tokens), 1)

    def test_numbers_out_of_range(self):
        with self.assertRaises(pm.ParseError):
            pm.parse_line(line(1, 2, "x", int_free=2 ** 32), 1)
        with self.assertRaises(pm.ParseError):
            pm.parse_line(line(2 ** 32, 2, "x"), 1)
        with self.assertRaises(pm.ParseError):
            pm.parse_line(line(1, 2 ** 63, "x"), 1)
        self.assertEqual(pm.parse_line(line(1, 2 ** 63 - 1, "x", int_free=2 ** 32 - 1), 1)["t_us"],
                         2 ** 63 - 1)

    def test_duplicate_unknown_and_misordered_fields(self):
        base = line(1, 2, "x")
        with self.assertRaises(pm.ParseError) as ctx:
            pm.parse_line(base + " int_free=9", 1)
        self.assertIn("more than once", str(ctx.exception))
        with self.assertRaises(pm.ParseError) as ctx:
            pm.parse_line(base + " extra=9", 1)
        self.assertIn("unknown field extra", str(ctx.exception))
        swapped = base.replace("int_free=100000 int_largest=60000",
                               "int_largest=60000 int_free=100000")
        with self.assertRaises(pm.ParseError) as ctx:
            pm.parse_line(swapped, 1)
        self.assertIn("out of order", str(ctx.exception))

    def test_token_without_equals(self):
        with self.assertRaises(pm.ParseError):
            pm.parse_line(line(1, 2, "x") + " stray", 1)


class ParseCases(unittest.TestCase):
    def test_adjacent_rows_with_same_label_stay_two_rows_in_order(self):
        text = "\n".join([line(0, 100, "boot"),
                          line(1, 200, "fs.pre", int_free=90000),
                          line(2, 300, "fs.pre", int_free=80000),
                          line(3, 400, "fs.pre", int_free=70000)])
        result = pm.parse(text)
        self.assertEqual([r["label"] for r in result["rows"]],
                         ["boot", "fs.pre", "fs.pre", "fs.pre"])
        self.assertEqual([r["seq"] for r in result["rows"]], [0, 1, 2, 3])
        self.assertEqual([r["int_free"] for r in result["rows"]],
                         [100000, 90000, 80000, 70000])
        self.assertEqual(result["duplicates"], 0)
        self.assertEqual(result["rows"][2]["delta"]["int_free"], -10000)

    def test_same_label_same_numbers_with_different_seq_are_not_merged(self):
        result = pm.parse("\n".join([line(4, 500, "x"), line(5, 500, "x")]))
        self.assertEqual(len(result["rows"]), 2)
        self.assertEqual(result["duplicates"], 0)

    def test_equal_timestamps_keep_log_order(self):
        result = pm.parse("\n".join([line(1, 500, "first"), line(2, 500, "second"),
                                     line(3, 500, "third")]))
        self.assertEqual([r["label"] for r in result["rows"]], ["first", "second", "third"])
        # log order, not seq order, decides a tie
        result = pm.parse("\n".join([line(9, 500, "a"), line(8, 500, "b"), line(7, 500, "c")]))
        self.assertEqual([r["label"] for r in result["rows"]], ["a", "b", "c"])
        self.assertEqual([r["seq"] for r in result["rows"]], [9, 8, 7])

    def test_rows_are_ordered_by_time_and_carry_seq_and_line(self):
        result = pm.parse("\n".join([line(1, 300, "late"), "noise", line(0, 100, "early")]))
        self.assertEqual([r["label"] for r in result["rows"]], ["early", "late"])
        self.assertEqual([(r["seq"], r["line"]) for r in result["rows"]], [(0, 3), (1, 1)])

    def test_replay_after_late_attach_is_deduplicated_by_seq(self):
        live = [line(5, 6000, "f"), line(6, 7000, "g")]
        replay = [line(n, 1000 * (n + 1), "abcdefg"[n]) for n in range(7)]
        result = pm.parse("\n".join(live + ["--- later ---"] + replay))
        self.assertEqual([r["seq"] for r in result["rows"]], [0, 1, 2, 3, 4, 5, 6])
        self.assertEqual([r["label"] for r in result["rows"]], list("abcdefg"))
        self.assertEqual(result["duplicates"], 2)
        self.assertEqual(result["missing_seq"], [])
        self.assertFalse(any(r["gap_before"] for r in result["rows"]))

    def test_replay_of_everything_adds_no_rows(self):
        first = [line(n, 100 * (n + 1), "m%d" % n) for n in range(4)]
        result = pm.parse("\n".join(first + first))
        self.assertEqual(len(result["rows"]), 4)
        self.assertEqual(result["duplicates"], 4)

    def test_same_seq_with_other_contents_is_an_error_naming_both_lines(self):
        text = "\n".join([line(0, 100, "boot"), "x", line(0, 90, "boot")])
        with self.assertRaises(pm.ParseError) as ctx:
            pm.parse(text)
        self.assertEqual(ctx.exception.line, 3)
        self.assertIn("line 1", str(ctx.exception))
        self.assertIn("two boots", str(ctx.exception))

    def test_missing_sequence_numbers_are_reported(self):
        result = pm.parse("\n".join([line(3, 300, "a"), line(4, 400, "b"), line(7, 700, "c")]))
        self.assertEqual(result["missing_seq"], [[0, 2], [5, 6]])
        self.assertEqual([r["gap_before"] for r in result["rows"]], [False, False, True])

    def test_deltas_between_consecutive_rows(self):
        result = pm.parse("\n".join([
            line(0, 1000, "a", 100, 80, 90, 70, 1000),
            line(1, 1600, "b", 70, 80, 95, 40, 900)]))
        first, second = result["rows"]
        self.assertIsNone(first["delta"])
        self.assertEqual(second["delta"], {"t_us": 600, "int_free": -30, "int_largest": 0,
                                           "dma_free": 5, "dma_largest": -30,
                                           "psram_free": -100})

    def test_line_embedded_in_other_log_text(self):
        body = line(2, 4242, "wifi.start.post")
        text = "\r\n".join([
            "ESP-ROM:esp32s31-20260101",
            "I (1234) main: Starting app",
            "I (1250) ma_memprobe: " + body,
            "\x1b[0;32mI (1251) ma_memprobe: " + line(3, 4300, "audio.pre") + "\x1b[0m",
            "MAMEM probe armed",              # mentions the prefix but is not a data line
            "W (1260) wifi: something else",
        ])
        result = pm.parse(text)
        self.assertEqual([(r["seq"], r["label"]) for r in result["rows"]],
                         [(2, "wifi.start.post"), (3, "audio.pre")])
        self.assertEqual(result["rows"][0]["t_us"], 4242)

    def test_word_before_mamem_must_be_separate(self):
        self.assertEqual(pm.parse("XMAMEM seq=1 t_us=1 label=x")["rows"], [])

    def test_empty_and_unrelated_logs_have_no_rows(self):
        for text in ("", "\n\n", "I (1) main: hello\nW (2) x: y\n"):
            self.assertEqual(pm.parse(text), {"rows": [], "duplicates": 0, "missing_seq": []})

    def test_malformed_line_reports_its_line_number(self):
        text = "\n".join(["ok", line(0, 1, "a"), "MAMEM seq=1 t_us=2 label=b"])
        with self.assertRaises(pm.ParseError) as ctx:
            pm.parse(text)
        self.assertEqual(ctx.exception.line, 3)


class MainCases(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def write(self, text, name="log.txt"):
        path = os.path.join(self.dir.name, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    GOOD = "\n".join([line(0, 1000, "boot", int_free=200000),
                      line(1, 2000, "board.pre", int_free=190000),
                      line(2, 3000, "board.post", int_free=150000)]) + "\n"

    def test_table_output(self):
        code, out, err = run_main([self.write(self.GOOD)])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("board.post", out)
        self.assertIn("-40000", out)
        self.assertIn("3 rows, 0 repeated lines dropped", out)
        self.assertTrue([l for l in out.splitlines() if l.lstrip().startswith("0 ")])

    def test_json_output_and_json_out(self):
        target = os.path.join(self.dir.name, "out.json")
        code, out, _ = run_main(["--format", "json", "--json-out", target, self.write(self.GOOD)])
        self.assertEqual(code, 0)
        parsed = json.loads(out)
        self.assertEqual([r["label"] for r in parsed["rows"]], ["boot", "board.pre", "board.post"])
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), parsed)

    def test_table_run_also_writes_json_out(self):
        target = os.path.join(self.dir.name, "out.json")
        code, out, _ = run_main(["--json-out", target, self.write(self.GOOD)])
        self.assertEqual(code, 0)
        self.assertNotIn('"rows"', out)
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(len(json.load(handle)["rows"]), 3)

    def test_stdin(self):
        code, out, _ = run_main(["-"], stdin=self.GOOD)
        self.assertEqual(code, 0)
        self.assertIn("board.pre", out)

    def test_empty_log_exits_2(self):
        for text in ("", "I (1) main: no probe here\n"):
            code, out, err = run_main([self.write(text)])
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("no MAMEM line", err)

    def test_malformed_line_exits_1_with_line_number(self):
        path = self.write(line(0, 1, "a") + "\n" + line(1, 2, "") + "\n")
        code, out, err = run_main([path])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("line 2", err)
        self.assertIn("label is empty", err)

    def test_missing_file_exits_1(self):
        code, _, err = run_main([os.path.join(self.dir.name, "absent.txt")])
        self.assertEqual(code, 1)
        self.assertIn("cannot read", err)

    def test_usage_error_is_not_exit_2(self):
        code, _, err = run_main([])
        self.assertEqual(code, 64)
        code, _, _ = run_main(["--format", "xml", "x"])
        self.assertEqual(code, 64)

    def test_as_a_script(self):
        empty = self.write("")
        done = subprocess.run([sys.executable, str(SCRIPT), empty], capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        done = subprocess.run([sys.executable, str(SCRIPT), "/dev/null"], capture_output=True,
                              text=True)
        self.assertEqual(done.returncode, 2)
        done = subprocess.run([sys.executable, str(SCRIPT), self.write(self.GOOD)],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_gap_marker_in_table(self):
        path = self.write(line(2, 100, "a") + "\n" + line(5, 200, "b") + "\n")
        code, out, _ = run_main([path])
        self.assertEqual(code, 0)
        self.assertIn("~5", out)
        self.assertIn("seq never seen: 0-1, 3-4", out)


if __name__ == "__main__":
    unittest.main()
