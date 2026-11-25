#!/usr/bin/env python3
"""Tests for timing.py: the CONTEXT rule at its boundary, the medians and the failed-run count.
Standard library only."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import timing  # noqa: E402


def run_record(design, row, value, run=1, status="ok", decision=None):
    out = {"type": "run", "format": design, "kind": row, "status": status, "run": run}
    if value is not None:
        out["eos_to_first_audio_ms"] = value
    if decision is not None:
        out["eos_to_decision_ms"] = decision
    return out


def runs_of(design, row, values, **kw):
    return [run_record(design, row, v, run=i + 1, **kw) for i, v in enumerate(values)]


class RuleCases(unittest.TestCase):
    def test_exactly_two_and_a_half_seconds_keeps_b(self):
        self.assertEqual(timing.apply_rule(2500, True), "B")
        self.assertEqual(timing.apply_rule(2500.0, True), "B")
        self.assertEqual(timing.apply_rule(2500, False), "B")

    def test_just_over_the_budget_with_the_cancel_proven_is_a(self):
        self.assertEqual(timing.apply_rule(2501, True), "A")
        self.assertEqual(timing.apply_rule(2500.001, True), "A")

    def test_just_over_the_budget_with_the_cancel_unproven_is_b(self):
        self.assertEqual(timing.apply_rule(2501, False), "B")
        self.assertEqual(timing.apply_rule(60000, False), "B")

    def test_a_fast_b_stays_b_even_when_the_cancel_is_proven(self):
        self.assertEqual(timing.apply_rule(0, True), "B")
        self.assertEqual(timing.apply_rule(800, True), "B")

    def test_a_slow_a_with_the_cancel_proven_is_still_a_when_b_is_over_budget(self):
        runs = {"design-a": {"x": runs_of("design-a", "x", [9000] * 10)},
                "design-b": {"x": runs_of("design-b", "x", [2600] * 10)}}
        out = timing.summarize(runs, a_cancel_proven=True)
        self.assertEqual(out["rule"]["choice"], "A")
        self.assertEqual(out["design_a"]["median_ms"], 9000.0)

    def test_a_fast_a_never_makes_the_choice(self):
        runs = {"design-a": {"x": runs_of("design-a", "x", [100] * 10)},
                "design-b": {"x": runs_of("design-b", "x", [2500] * 10)}}
        self.assertEqual(timing.summarize(runs, a_cancel_proven=True)["rule"]["choice"], "B")
        slow_b = {"design-a": runs["design-a"], "design-b": {"x": runs_of("design-b", "x", [2501] * 10)}}
        self.assertEqual(timing.summarize(slow_b, a_cancel_proven=False)["rule"]["choice"], "B")

    def test_the_inputs_are_checked(self):
        for bad in (None, "2500", True, float("nan"), float("inf"), -1):
            with self.assertRaises((ValueError, TypeError)):
                timing.apply_rule(bad, True)
        for proven in (None, 1, "yes"):
            with self.assertRaises(TypeError):
                timing.apply_rule(2501, proven)

    def test_the_slowest_row_decides_not_the_pooled_median(self):
        rows = {"fast": runs_of("design-b", "fast", [500] * 10), "slow": runs_of("design-b", "slow", [3000] * 4)}
        out = timing.summarize({"design-a": {}, "design-b": rows}, a_cancel_proven=True)
        self.assertEqual(out["design_b"]["median_ms"], 500.0)  # pooled
        self.assertEqual(out["design_b"]["row_median_max_ms"], 3000.0)
        self.assertEqual(out["rule"]["choice"], "A")


class SummaryCases(unittest.TestCase):
    def test_median_and_worst_of_an_odd_and_an_even_count(self):
        self.assertEqual(timing.median_ms([3, 1, 2]), 2)
        self.assertEqual(timing.median_ms([4, 1, 3, 2]), 2.5)
        with self.assertRaises(ValueError):
            timing.median_ms([])
        rows = {"r": runs_of("design-b", "r", [900, 100, 500, 300])}
        out = timing.summarize({"design-a": {}, "design-b": rows})
        self.assertEqual(out["design_b"]["rows"]["r"]["median_ms"], 400.0)
        self.assertEqual(out["design_b"]["rows"]["r"]["worst_ms"], 900.0)
        self.assertEqual(out["design_b"]["rows"]["r"]["best_ms"], 100.0)
        self.assertEqual(out["design_b"]["rows"]["r"]["first_run_ms"], 900.0)

    def test_failed_runs_are_skipped_and_counted_by_status(self):
        rows = runs_of("design-a", "r", [100, 200, 300])
        rows += [run_record("design-a", "r", None, run=4, status="error"),
                 run_record("design-a", "r", 150, run=5, status="transcript-mismatch"),
                 run_record("design-a", "r", None, run=6, status="no-speech"),
                 run_record("design-a", "r", None, run=7, status="ok"),  # ok without a time
                 run_record("design-a", "r", -5, run=8),
                 run_record("design-a", "r", 0, run=9),
                 run_record("design-a", "r", float("nan"), run=10),
                 run_record("design-a", "r", True, run=11)]
        out = timing.summarize({"design-a": {"r": rows}, "design-b": {}})
        a = out["design_a"]
        self.assertEqual(a["runs_count"], 3)
        self.assertEqual(a["failed_count"], 8)
        self.assertEqual(a["failed_by_status"], {"error": 1, "transcript-mismatch": 1, "no-speech": 1, "bad-timing": 5})
        self.assertEqual(a["median_ms"], 200.0)
        self.assertEqual(out["runs_count"], 3)
        self.assertEqual(out["failed_count"], 8)

    def test_a_design_with_no_good_run_has_no_median_and_no_choice(self):
        rows = {"r": [run_record("design-b", "r", None, status="error")]}
        out = timing.summarize({"design-a": {}, "design-b": rows})
        self.assertIsNone(out["design_b"]["median_ms"])
        self.assertIsNone(out["design_b"]["worst_ms"])
        self.assertIsNone(out["rule"]["choice"])
        self.assertEqual(out["design_b"]["failed_count"], 1)

    def test_output_has_the_keys_the_decision_record_quotes(self):
        rows = {"r": runs_of("design-b", "r", [100] * 10)}
        out = timing.summarize({"design-a": {"r": runs_of("design-a", "r", [200] * 10)}, "design-b": rows})
        self.assertEqual(out["runs_count"], 20)
        for design in ("design_a", "design_b"):
            self.assertIn("median_ms", out[design])
            self.assertIn("worst_ms", out[design])
            self.assertIn("runs_count", out[design])
        json.dumps(out)  # serialisable

    def test_the_decision_median_is_reported_separately(self):
        rows = {"r": runs_of("design-b", "r", [1000, 1000, 1000], decision=300)}
        out = timing.summarize({"design-a": {}, "design-b": rows})
        self.assertEqual(out["design_b"]["rows"]["r"]["decision_median_ms"], 300.0)


class LoadCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, records):
        (self.dir / name).write_text("".join(json.dumps(r) + "\n" for r in records))

    def test_runs_are_read_from_the_fixture_files_and_other_lines_are_ignored(self):
        self.write("design-b-r.jsonl", [{"type": "meta", "kind": "r", "format": "design-b"}]
                   + runs_of("design-b", "r", [100, 200]) + [{"type": "shape", "kind": "r"}])
        self.write("design-a-r.jsonl", runs_of("design-a", "r", [300]))
        self.write("text-r.jsonl", [{"type": "text-case", "kind": "r", "format": "text"}])
        runs = timing.load_runs(self.dir)
        self.assertEqual(len(runs["design-b"]["r"]), 2)
        self.assertEqual(len(runs["design-a"]["r"]), 1)

    def test_a_broken_line_is_an_error_not_a_skip(self):
        (self.dir / "design-a-r.jsonl").write_text("{not json}\n")
        with self.assertRaises(ValueError):
            timing.load_runs(self.dir)

    def test_a_run_without_a_row_is_an_error(self):
        self.write("design-a-r.jsonl", [{"type": "run", "format": "design-a", "status": "ok"}])
        with self.assertRaises(ValueError):
            timing.load_runs(self.dir)

    def test_the_command_line_prints_json_and_fails_on_a_missing_input(self):
        self.write("design-b-r.jsonl", runs_of("design-b", "r", [100] * 10))
        import io
        import contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(timing.main([str(self.dir)]), 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["design_b"]["runs_count"], 10)
        self.assertEqual(data["rule"]["choice"], "B")
        with contextlib.redirect_stderr(io.StringIO()):
            (self.dir / "design-a-x.jsonl").write_text("garbage\n")
            self.assertEqual(timing.main([str(self.dir)]), 2)


if __name__ == "__main__":
    unittest.main()
