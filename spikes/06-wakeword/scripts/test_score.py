#!/usr/bin/env python3
"""Tests of the wake-word prompt script and scorer (plan 01-24). Standard library only, no board,
no audio, no network. The sessions are built by running the real bench_prompts.py with a
simulated clock, then writing the device log a board would have produced.

  python3 -m unittest discover -s spikes/06-wakeword/scripts -p 'test_score.py'
"""
import ast
import contextlib
import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_prompts as bp  # noqa: E402
import score  # noqa: E402

T0 = 1_795_600_000_000          # session start, epoch ms
BOOT = T0 - 120_000             # the board's boot, epoch ms
IDX = {"wn10_mosaico": 0, "wn10_hiesp": 1}
MOS, HIE = "wn10_mosaico", "wn10_hiesp"


def run_bench(path, tv_minutes=61, models=None, start=T0, abort_after=None, typed_end=False):
    """The real prompt script, a fake clock. Returns (exit code, records)."""
    state = {"now": start, "asks": 0}

    def sleep(ms):
        state["now"] += ms

    def ask(text):
        state["asks"] += 1
        if "window is over" in text:
            state["now"] += int(tv_minutes * 60000)
            return "end" if typed_end else ""
        if abort_after is not None and state["asks"] > abort_after:
            raise EOFError
        state["now"] += 3000     # walking to the mark
        return ""

    argv = ["--out", str(path)] + (["--models", ",".join(models)] if models else [])
    with contextlib.redirect_stderr(io.StringIO()):
        code = bp.main(argv, clock=lambda: state["now"], sleep=sleep, ask=ask, say=lambda t: None)
    return code, read_records(path)


class BoundedSink(io.StringIO):
    """A stdout stand-in that fails instead of growing: a looping mutant must not eat memory."""

    def write(self, text):
        if self.tell() > 200_000:
            raise AssertionError("output is unbounded")
        return super().write(text)


def read_records(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def stamped(stamp, text):
    return "[%d] %s" % (stamp, text)


def wake_text(stamp, model, boot=BOOT, idx=None):
    return "WAKE t_ms=%d model=%s idx=%d frame_ms=32" % (stamp - boot, model, IDX[model] if idx is None else idx)


def cpu_text(detect_us, frames=312, window_ms=10000):
    return "SPIKE_CPU window_ms=%d detect_us_avg=%s frames=%d" % (window_ms, detect_us, frames)


def device_log(records, hits=None, fa_tv=None, gaps=(), latency=1200, alive_end_pad=60000, alive_from=None,
               extra_events=(), drop=lambda stamp: False, boot=BOOT):
    """The stamped device log of a session. `hits` maps (model, distance) to the number of cues
    answered (default all); `fa_tv` maps a model to false accepts placed inside the TV window;
    `gaps` are (lo, hi) epoch ranges in which the board printed nothing."""
    hits = hits or {}
    events = []
    prompts = [r for r in records if r["kind"] == "prompt"]
    seen = {}
    for p in prompts:
        key = (p["model"], p["distance_m"])
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= hits.get(key, PER_CELL):
            events.append((p["t_ms"] + latency, wake_text(p["t_ms"] + latency, p["model"], boot)))
    tv = [r for r in records if r["kind"] == "tv_window"]
    start = tv[0]["t_ms"] if tv else None
    end = tv[1]["t_ms"] if len(tv) > 1 else None
    for model, count in (fa_tv or {}).items():
        for k in range(count):
            at = start + 300_000 + k * 600_000 + 777
            events.append((at, wake_text(at, model, boot)))
    for at, model in extra_events:
        events.append((at, wake_text(at, model, boot)))
    first = (alive_from if alive_from is not None else records[1]["t_ms"] - 30_000)
    last = (end if end is not None else records[-1]["t_ms"]) + alive_end_pad
    at = first
    while at <= last:
        if not any(lo <= at <= hi for lo, hi in gaps):
            events.append((at, cpu_text(5000)))
        at += 10_000
    events = [e for e in events if not drop(e[0])]
    events.sort(key=lambda e: e[0])
    return "\n".join(stamped(s, t) for s, t in events) + "\n"


PER_CELL = bp.PER_CELL


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.count = 0

    def path(self, name):
        return self.dir / name

    def write(self, name, text):
        p = self.path(name)
        p.write_text(text)
        return p

    def session(self, tv_minutes=61, models=None, **log_args):
        self.count += 1
        prompts = self.path("prompts%d.jsonl" % self.count)
        code, records = run_bench(prompts, tv_minutes=tv_minutes, models=models, typed_end=tv_minutes < 60)
        self.assertEqual(code, 0)
        wake = self.write("wake%d.log" % self.count, device_log(records, **log_args))
        return wake, prompts, records

    def cpu(self, name, pct, windows=30):
        text = "\n".join(stamped(T0 + 1000 * i, cpu_text(int(round(pct * 320)))) for i in range(windows)) + "\n"
        return self.write(name, text)

    def run_score(self, wake, prompts, cpu=None, extra=()):
        """Run main(); returns (exit code, stdout, stderr)."""
        args = []
        for model, pct in (cpu if cpu is not None else {MOS: 20.0, HIE: 25.0}).items():
            args += ["--cpu", "%s=%s" % (model, self.cpu("cpu-%s-%s.log" % (model, str(pct)), pct))]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = score.main(args + list(extra) + [str(wake), str(prompts)])
        return code, out.getvalue(), err.getvalue()

    def result(self, wake, prompts, cpu=None):
        """The scored result structure for one session (inputs must be loadable)."""
        tables = {m: [score.load_cpu_log(self.cpu("c-%s.log" % m, pct))] for m, pct in (cpu if cpu is not None else {MOS: 20.0, HIE: 25.0}).items()}
        return score.score(score.load_wake_log(wake), score.load_prompts(prompts), tables)


# ======================================================================== the prompt script

class PromptScriptTests(Base):
    def test_dry_run_writes_forty_prompts_and_both_markers(self):
        out = self.path("dry.jsonl")
        with contextlib.redirect_stdout(BoundedSink()):
            self.assertEqual(bp.main(["--dry-run", "--out", str(out)]), 0)
        records = read_records(out)
        self.assertEqual(sum(r["kind"] == "prompt" for r in records), 40)
        self.assertEqual([r["edge"] for r in records if r["kind"] == "tv_window"], ["start", "end"])
        self.assertTrue(records[0]["dry_run"])
        self.assertEqual(records[0]["models"], [MOS, HIE])
        starts, ends = [r["t_ms"] for r in records if r["kind"] == "tv_window"]
        self.assertGreaterEqual(ends - starts, 60 * 60 * 1000)
        text = out.read_text()
        self.assertGreaterEqual(text.count('"kind": "prompt"'), 40)       # the plan's grep

    def test_order_cells_and_phrases(self):
        _, records = run_bench(self.path("p.jsonl"))
        prompts = [r for r in records if r["kind"] == "prompt"]
        cells = [(p["model"], p["distance_m"]) for p in prompts]
        expected = [(m, d) for m in (MOS, HIE) for d in (1, 3) for _ in range(10)]
        self.assertEqual(cells, expected)
        self.assertTrue(all(p["phrase_id"] == bp.PHRASE_ID[p["model"]] for p in prompts))
        self.assertEqual([p["n"] for p in prompts[:10]], list(range(1, 11)))

    def test_both_models_get_the_same_pauses_and_they_stay_above_the_window(self):
        _, records = run_bench(self.path("p.jsonl"))
        prompts = [r for r in records if r["kind"] == "prompt"]
        gaps = {}
        for model in (MOS, HIE):
            for distance in (1, 3):
                cell = [p["t_ms"] for p in prompts if p["model"] == model and p["distance_m"] == distance]
                gaps[(model, distance)] = [b - a for a, b in zip(cell, cell[1:])]
        self.assertEqual(gaps[(MOS, 1)], gaps[(HIE, 1)])
        self.assertEqual(gaps[(MOS, 3)], gaps[(HIE, 3)])
        self.assertNotEqual(gaps[(MOS, 1)], gaps[(MOS, 3)])
        self.assertGreaterEqual(min(min(g) for g in gaps.values()), score.MIN_PROMPT_GAP_MS)
        self.assertEqual(records[0]["gaps_ms"]["1"][:9], gaps[(MOS, 1)])

    def test_seed_is_recorded_and_changes_the_pauses(self):
        a, b = self.path("a.jsonl"), self.path("b.jsonl")
        with contextlib.redirect_stdout(BoundedSink()):
            bp.main(["--dry-run", "--out", str(a)])
            bp.main(["--dry-run", "--seed", "7", "--out", str(b)])
        ha, hb = read_records(a)[0], read_records(b)[0]
        self.assertEqual((ha["seed"], hb["seed"]), (bp.DEFAULT_SEED, 7))
        self.assertNotEqual(ha["gaps_ms"], hb["gaps_ms"])

    def test_an_existing_log_is_never_overwritten_by_a_session(self):
        target = self.write("keep.jsonl", "earlier session\n")
        with contextlib.redirect_stderr(io.StringIO()):
            ticks = itertools.count(T0, 3_600_000)         # a clock that moves, so a broken refusal ends too
            code = bp.main(["--out", str(target)], clock=lambda: next(ticks), sleep=lambda ms: None,
                           ask=lambda t: "", say=lambda t: None)
        self.assertEqual(code, 2)
        self.assertEqual(target.read_text(), "earlier session\n")

    def test_a_dry_run_replaces_only_a_dry_run_log(self):
        target = self.path("d.jsonl")
        with contextlib.redirect_stdout(BoundedSink()):
            self.assertEqual(bp.main(["--dry-run", "--out", str(target)]), 0)
            self.assertEqual(bp.main(["--dry-run", "--out", str(target)]), 0)
        real = self.path("real.jsonl")
        run_bench(real)
        before = real.read_text()
        with contextlib.redirect_stdout(BoundedSink()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bp.main(["--dry-run", "--out", str(real)]), 2)
        self.assertEqual(real.read_text(), before)

    def test_interrupted_session_keeps_a_valid_partial_log_marked_aborted(self):
        path = self.path("p.jsonl")
        code, records = run_bench(path, abort_after=3)
        self.assertEqual(code, 130)
        self.assertEqual(records[-1]["kind"], "aborted")
        self.assertEqual(sum(r["kind"] == "prompt" for r in records), 30)
        for line in path.read_text().splitlines():
            json.loads(line)                                        # no half-written line

    def test_early_end_is_recorded_as_a_short_window(self):
        _, records = run_bench(self.path("p.jsonl"), tv_minutes=20, typed_end=True)
        a, b = [r["t_ms"] for r in records if r["kind"] == "tv_window"]
        self.assertEqual(b - a, 20 * 60000)

    def test_the_window_loop_ends_by_itself_when_time_never_passes(self):
        # Found by a mutation run that hung and ate memory: a clock that never moves and a key press
        # that is never "end" must still end the session, with bounded output.
        said = []

        def say(text):
            said.append(text)
            if len(said) > 5000:
                raise AssertionError("the session keeps talking: unbounded loop")

        out = self.path("stuck.jsonl")
        code = bp.main(["--out", str(out)], clock=lambda: T0, sleep=lambda ms: None, ask=lambda t: "", say=say)
        self.assertEqual(code, 0)
        records = read_records(out)
        self.assertEqual(records[-1]["kind"], "tv_window")
        self.assertEqual(records[-1]["edge"], "end")
        self.assertLessEqual(len(said), 500)
        self.assertEqual(sum(r["kind"] == "prompt" for r in records), 40)

    def test_closed_input_ends_the_session_at_once(self):
        def ask(text):
            raise EOFError
        out = self.path("eof.jsonl")
        with contextlib.redirect_stderr(io.StringIO()):
            code = bp.main(["--out", str(out)], clock=lambda: T0, sleep=lambda ms: None, ask=ask, say=lambda t: None)
        self.assertEqual(code, 130)
        self.assertEqual([r["kind"] for r in read_records(out)], ["header", "aborted"])

    def test_models_keep_the_fixed_order_whatever_the_argument_order(self):
        out = self.path("o.jsonl")
        with contextlib.redirect_stdout(BoundedSink()):
            self.assertEqual(bp.main(["--dry-run", "--models", "wn10_hiesp,wn10_mosaico", "--out", str(out)]), 0)
        self.assertEqual(read_records(out)[0]["models"], [MOS, HIE])

    def test_phrase_ids_are_two_different_fixed_names(self):
        self.assertEqual(bp.PHRASE_ID, {MOS: "mosaico", HIE: "hi_esp"})

    def test_every_record_is_synced_to_disk_as_it_is_written(self):
        calls = []
        real = os.fsync
        bp.os.fsync = lambda fd: calls.append(fd) or real(fd)
        try:
            run_bench(self.path("sync.jsonl"))
        finally:
            bp.os.fsync = real
        self.assertEqual(len(calls), len(read_records(self.path("sync.jsonl"))))

    def test_an_early_press_does_not_end_the_window(self):
        state = {"now": T0, "presses": 0}
        said = []

        def ask(text):
            if "window is over" in text:
                state["presses"] += 1
                state["now"] += 10 * 60000 if state["presses"] == 1 else 60 * 60000
            return ""

        out = self.path("early.jsonl")
        bp.main(["--out", str(out)], clock=lambda: state["now"], sleep=lambda ms: state.update(now=state["now"] + ms),
                ask=ask, say=said.append)
        tv = [r["t_ms"] for r in read_records(out) if r["kind"] == "tv_window"]
        self.assertGreaterEqual(tv[1] - tv[0], 60 * 60000)
        self.assertEqual(state["presses"], 2)
        self.assertTrue(any("Only" in line for line in said))

    def test_single_model_session_keeps_the_fixed_order(self):
        _, records = run_bench(self.path("p.jsonl"), models=[HIE])
        self.assertEqual(records[0]["models"], [HIE])
        self.assertEqual({r["model"] for r in records if r["kind"] == "prompt"}, {HIE})

    def test_bad_arguments_exit_64(self):
        for argv in (["--out", str(self.path("x")), "--models", "nope"], ["--out", str(self.path("x")),
                     "--phrase-text", "wn10_hiesp="], ["--bogus"]):
            with contextlib.redirect_stderr(io.StringIO()):
                try:
                    code = bp.main(argv)
                except SystemExit as exc:
                    code = exc.code
            self.assertEqual(code, 64, argv)

    def test_no_audio_no_network_no_other_program(self):
        allowed = {"bench_prompts": {"argparse", "json", "os", "random", "sys", "time"},
                   "score": {"argparse", "bisect", "json", "os", "re", "sys", "tempfile", "time", "fractions",
                             "pathlib", "bench_prompts"}}
        for name, ok in allowed.items():
            source = (HERE / (name + ".py")).read_text()
            tree = ast.parse(source)
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported |= {a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.ImportFrom):
                    imported.add((node.module or "").split(".")[0])
            self.assertLessEqual(imported, ok, name)
            for needle in ("/dev/snd", "arecord", "alsa", "pyaudio", "sounddevice", "socket", "urlopen"):
                self.assertNotIn(needle, source.lower(), (name, needle))
            calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
            self.assertFalse(calls & {"exec", "eval", "__import__", "compile"}, name)

    def test_a_dry_run_log_cannot_be_scored(self):
        out = self.path("dry.jsonl")
        with contextlib.redirect_stdout(BoundedSink()):
            bp.main(["--dry-run", "--out", str(out)])
        wake = self.write("w.log", stamped(T0 + 5000, wake_text(T0 + 5000, MOS)) + "\n")
        code, _, err = self.run_score(wake, out)
        self.assertEqual(code, 2)
        self.assertIn("dry run", err)


# ======================================================================== the thresholds

class VerdictBoundaryTests(Base):
    """The four boundaries of D-02 at the verdict function: one below, at, one above."""

    def call(self, **over):
        args = dict(hits_1m=10, seen_1m=10, hits_3m=10, seen_3m=10, false_accepts_tv=0, tv_ms=score.TV_MIN_MS,
                    cpu_pct=Fraction(20))
        args.update(over)
        return score.verdict(**args)[0]

    def test_baseline_passes(self):
        self.assertEqual(self.call(), "GO")

    def test_one_metre_8_of_10_passes_7_fails(self):
        self.assertEqual(self.call(hits_1m=8), "GO")
        self.assertEqual(self.call(hits_1m=7), "NO-GO")

    def test_three_metres_6_of_10_passes_5_fails(self):
        self.assertEqual(self.call(hits_3m=6), "GO")
        self.assertEqual(self.call(hits_3m=5), "NO-GO")

    def test_two_false_accepts_pass_three_fail(self):
        self.assertEqual(self.call(false_accepts_tv=2), "GO")
        self.assertEqual(self.call(false_accepts_tv=3), "NO-GO")

    def test_cpu_34_9_passes_35_0_fails(self):
        self.assertEqual(self.call(cpu_pct=Fraction("34.9")), "GO")
        self.assertEqual(self.call(cpu_pct=Fraction("34.99999")), "GO")
        self.assertEqual(self.call(cpu_pct=Fraction("35.0")), "NO-GO")
        self.assertEqual(self.call(cpu_pct=35.0), "NO-GO")
        self.assertEqual(self.call(cpu_pct=Fraction("35.1")), "NO-GO")

    def test_window_of_exactly_sixty_minutes_counts_a_millisecond_less_does_not(self):
        self.assertEqual(self.call(tv_ms=score.TV_MIN_MS), "GO")
        self.assertEqual(self.call(tv_ms=score.TV_MIN_MS - 1), "INCOMPLETE")
        self.assertEqual(self.call(tv_ms=None), "INCOMPLETE")
        self.assertEqual(self.call(tv_ms=0), "INCOMPLETE")

    def test_missing_pieces_are_incomplete_never_go(self):
        self.assertEqual(self.call(cpu_pct=None), "INCOMPLETE")
        self.assertEqual(self.call(seen_1m=8, hits_1m=8), "INCOMPLETE")     # 8 of 8 is not 8 of 10
        self.assertEqual(self.call(seen_3m=0, hits_3m=0), "INCOMPLETE")      # nothing asked at 3 m
        self.assertEqual(self.call(tv_covered=False), "INCOMPLETE")
        self.assertEqual(self.call(reliable_1m=False), "INCOMPLETE")
        self.assertEqual(self.call(cpu_enough=False), "INCOMPLETE")
        self.assertEqual(self.call(ran=False), "INCOMPLETE")

    def test_a_failure_that_more_data_cannot_undo_is_final_even_when_incomplete(self):
        self.assertEqual(self.call(false_accepts_tv=3, tv_ms=5 * 60000), "NO-GO")
        self.assertEqual(self.call(false_accepts_tv=3, tv_ms=None), "NO-GO")
        self.assertEqual(self.call(hits_1m=3, seen_1m=6), "NO-GO")           # 3 hits + 4 cues left = 7 < 8
        self.assertEqual(self.call(hits_1m=4, seen_1m=6), "INCOMPLETE")      # 4 + 4 = 8 can still reach it
        self.assertEqual(self.call(hits_1m=3, seen_1m=5), "INCOMPLETE")      # 3 + 5 = 8 can still reach it

    def test_impossible_counts_are_a_caller_bug(self):
        with self.assertRaises(ValueError):
            self.call(hits_1m=11, seen_1m=11)
        with self.assertRaises(ValueError):
            self.call(hits_3m=5, seen_3m=4)

    def test_overall_rules(self):
        o = score.overall
        self.assertEqual(o(["NO-GO", "NO-GO"]), "NO-GO")
        self.assertEqual(o(["GO", "NO-GO"]), "GO")
        self.assertEqual(o(["GO", "GO"]), "GO")
        self.assertEqual(o(["GO", "INCOMPLETE"]), "INCOMPLETE")
        self.assertEqual(o(["NO-GO", "INCOMPLETE"]), "INCOMPLETE")
        self.assertEqual(o(["INCOMPLETE", "INCOMPLETE"]), "INCOMPLETE")


class EndToEndBoundaryTests(Base):
    """The same boundaries through the whole chain: prompt script, device log, scorer."""

    def state(self, model=MOS, cpu=None, **log_args):
        wake, prompts, _ = self.session(**log_args)
        result = self.result(wake, prompts, cpu)
        return result["models"][model]

    def test_one_metre_8_of_10_vs_7(self):
        self.assertEqual(self.state(hits={(MOS, 1): 8})["state"], "GO")
        r = self.state(hits={(MOS, 1): 7})
        self.assertEqual((r["state"], r["hits_1m"]), ("NO-GO", 7))

    def test_three_metres_6_of_10_vs_5(self):
        self.assertEqual(self.state(hits={(MOS, 3): 6})["state"], "GO")
        r = self.state(hits={(MOS, 3): 5})
        self.assertEqual((r["state"], r["hits_3m"]), ("NO-GO", 5))

    def test_false_accepts_2_vs_3(self):
        r = self.state(fa_tv={MOS: 2})
        self.assertEqual((r["state"], r["false_accepts_tv"]), ("GO", 2))
        r = self.state(fa_tv={MOS: 3})
        self.assertEqual((r["state"], r["false_accepts_tv"]), ("NO-GO", 3))

    def test_cpu_from_a_log_34_9_vs_35_0(self):
        self.assertEqual(self.state(cpu={MOS: 34.9, HIE: 25.0})["state"], "GO")
        r = self.state(cpu={MOS: 35.0, HIE: 25.0})
        self.assertEqual(r["state"], "NO-GO")
        self.assertEqual(r["cpu_pct"], 35)

    def test_good_session_is_go_with_exit_0(self):
        wake, prompts, _ = self.session()
        code, out, err = self.run_score(wake, prompts)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("overall: GO", out)
        self.assertIn("tie-break order: 3 m hits, then false accepts in the TV window, then CPU, then model size, "
                      "then wn10_hiesp", out)


# ======================================================================== ties

class TieBreakTests(Base):
    def entry(self, **over):
        base = {"hits_3m": 8, "false_accepts_tv": 1, "cpu_pct": Fraction(20), "model_size_bytes": 500000}
        base.update(over)
        return base

    def decide(self, a, b):
        return score.tie_break({MOS: a, HIE: b})

    def test_three_metre_hits_come_first(self):
        winner, reason = self.decide(self.entry(hits_3m=9, false_accepts_tv=2, cpu_pct=Fraction(30)),
                                     self.entry(hits_3m=8, false_accepts_tv=0, cpu_pct=Fraction(10)))
        self.assertEqual(winner, MOS)
        self.assertIn("3 m hits", reason)

    def test_then_false_accepts(self):
        winner, reason = self.decide(self.entry(false_accepts_tv=2, cpu_pct=Fraction(10)),
                                     self.entry(false_accepts_tv=1, cpu_pct=Fraction(30)))
        self.assertEqual(winner, HIE)
        self.assertIn("false accepts", reason)

    def test_then_cpu_compared_at_the_printed_precision(self):
        winner, reason = self.decide(self.entry(cpu_pct=Fraction("20.04")), self.entry(cpu_pct=Fraction("20.31")))
        self.assertEqual(winner, MOS)
        self.assertIn("CPU", reason)
        winner, reason = self.decide(self.entry(cpu_pct=Fraction("20.04"), model_size_bytes=900),
                                     self.entry(cpu_pct=Fraction("20.01"), model_size_bytes=800))
        self.assertEqual(winner, HIE)                                      # equal at 20.0, so the size decides
        self.assertIn("model size", reason)

    def test_then_model_size(self):
        winner, reason = self.decide(self.entry(model_size_bytes=100), self.entry(model_size_bytes=200))
        self.assertEqual(winner, MOS)
        self.assertIn("model size", reason)

    def test_last_the_named_model_wins(self):
        winner, reason = self.decide(self.entry(), self.entry())
        self.assertEqual(winner, HIE)
        self.assertIn("wn10_hiesp", reason)

    def test_each_earlier_key_beats_all_later_ones(self):
        better = self.entry(hits_3m=9, false_accepts_tv=5, cpu_pct=Fraction(99), model_size_bytes=10 ** 9)
        self.assertEqual(self.decide(better, self.entry())[0], MOS)
        better = self.entry(false_accepts_tv=0, cpu_pct=Fraction(99), model_size_bytes=10 ** 9)
        self.assertEqual(self.decide(better, self.entry())[0], MOS)
        better = self.entry(cpu_pct=Fraction(10), model_size_bytes=10 ** 9)
        self.assertEqual(self.decide(better, self.entry())[0], MOS)

    def test_end_to_end_tie_is_decided_and_printed(self):
        wake, prompts, _ = self.session(fa_tv={MOS: 1, HIE: 1})
        sizes = ["--model-size", "%s=500" % MOS, "--model-size", "%s=500" % HIE]
        code, out, _ = self.run_score(wake, prompts, cpu={MOS: 20.0, HIE: 20.0}, extra=sizes)
        self.assertEqual(code, 0)
        self.assertIn("winner wn10_hiesp (all figures equal; wn10_hiesp wins by rule)", out)
        code, out, _ = self.run_score(wake, prompts, cpu={MOS: 15.0, HIE: 20.0}, extra=sizes)
        self.assertIn("winner wn10_mosaico (decided by CPU", out)

    def test_one_passing_model_wins_without_a_tie(self):
        wake, prompts, _ = self.session(hits={(HIE, 1): 2})
        code, out, _ = self.run_score(wake, prompts)
        self.assertEqual(code, 0)
        self.assertIn("winner wn10_mosaico (the only model that passes)", out)
        self.assertNotIn("tie-break order", out)


# ======================================================================== refusing bad input

class RefusalTests(Base):
    def refused(self, wake, prompts, fragment=None):
        code, out, err = self.run_score(wake, prompts)
        self.assertEqual(code, 2, (out, err))
        self.assertEqual(out, "", "nothing may be scored from refused input")
        if fragment:
            self.assertIn(fragment, err)
        return err

    def good(self):
        return self.session()

    def test_empty_logs(self):
        wake, prompts, _ = self.good()
        empty = self.write("empty.log", "")
        blank = self.write("blank.log", "\n\n   \n")
        self.refused(empty, empty, "empty")
        self.refused(wake, empty, "prompt log is empty")
        self.refused(empty, prompts, "device log is empty")
        self.refused(blank, prompts, "empty")
        self.refused(wake, blank, "empty")

    def test_dev_null_exits_2_through_the_real_command(self):
        done = subprocess.run([sys.executable, str(HERE / "score.py"), "/dev/null", "/dev/null"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        self.assertIn("empty", done.stderr)
        self.assertEqual(done.stdout, "")

    def test_missing_file_is_refused(self):
        wake, prompts, _ = self.good()
        self.refused(self.path("nope.log"), prompts, "cannot read")

    def test_a_session_without_a_single_wake_is_not_scored_as_zero_of_ten(self):
        wake, prompts, records = self.good()
        only_cpu = "\n".join(l for l in wake.read_text().splitlines() if "SPIKE_CPU" in l) + "\n"
        self.refused(self.write("nowake.log", only_cpu), prompts, "no WAKE line")
        self.refused(self.write("noise.log", "boot: nothing here\nI (5) app: ready\n"), prompts, "no WAKE line")

    def test_prompt_log_without_prompts(self):
        wake, prompts, records = self.good()
        header_only = self.write("h.jsonl", json.dumps(records[0]) + "\n")
        self.refused(wake, header_only, "no prompts")
        no_prompts = [r for r in records if r["kind"] != "prompt"]
        self.refused(wake, self.write("np.jsonl", "\n".join(json.dumps(r) for r in no_prompts) + "\n"), "no prompts")

    def test_unparseable_prompt_lines(self):
        wake, prompts, records = self.good()
        text = prompts.read_text()
        for bad in ("{not json}", "[1, 2]", '{"kind": "other"}', '{"kind": "prompt"}', "NaN", '"kind"'):
            self.refused(wake, self.write("bad.jsonl", text + bad + "\n"))
        dup = '{"kind": "aborted", "t_ms": %d, "t_ms": %d}\n' % (T0, T0)
        self.refused(wake, self.write("dup.jsonl", text + dup), "JSON")

    def test_unparseable_device_lines(self):
        wake, prompts, _ = self.good()
        text = wake.read_text()
        stamp = T0 + 1
        bad_lines = [
            "WAKE t_ms=5 model=%s idx=0" % MOS,                                # frame_ms missing
            "WAKE model=%s t_ms=5 idx=0 frame_ms=32" % MOS,                    # fields out of order
            "WAKE t_ms=5 model=%s idx=0 frame_ms=32 extra" % MOS,              # trailing text
            "WAKE t_ms=-5 model=%s idx=0 frame_ms=32" % MOS,
            "WAKE t_ms=5 model=%s idx=0 frame_ms=3x" % MOS,
            "WAKE t_ms=5 model=nonsense idx=7 frame_ms=32",                    # unknown model, fresh idx
            "WAKE t_ms=",
            "WAKE",
            "SPIKE_CPU window_ms=10000 detect_us_avg=1 frames",
            "SPIKE_CPU frames=3 window_ms=10000 detect_us_avg=1",
        ]
        for line in bad_lines:
            self.refused(self.write("bad.log", text + stamped(stamp + 10 ** 9, line) + "\n"), prompts, "device log line")

    def test_wake_line_without_a_host_stamp(self):
        wake, prompts, _ = self.good()
        err = self.refused(self.write("raw.log", wake.read_text() + wake_text(T0, MOS) + "\n"), prompts, "no host time stamp")
        self.assertIn("score.py stamp", err)
        raw = "\n".join(l.split("] ", 1)[1] for l in wake.read_text().splitlines()) + "\n"
        self.refused(self.write("raw2.log", raw), prompts, "no host time stamp")

    def test_stamps_must_not_go_backwards(self):
        wake, prompts, _ = self.good()
        lines = wake.read_text().splitlines()
        lines[10], lines[40] = lines[40], lines[10]
        self.refused(self.write("rev.log", "\n".join(lines) + "\n"), prompts, "backwards")

    def test_a_log_joined_with_itself_is_refused_not_double_counted(self):
        wake, prompts, _ = self.session(fa_tv={MOS: 1})
        self.refused(self.write("twice.log", wake.read_text() * 2), prompts)
        lines = wake.read_text().splitlines()
        first = next(i for i, l in enumerate(lines) if "WAKE" in l)
        doubled = lines[:first + 1] + [lines[first]] + lines[first + 1:]      # same line twice, order intact
        self.refused(self.write("dupline.log", "\n".join(doubled) + "\n"), prompts, "twice")

    def test_buffered_capture_that_clumps_stamps_is_refused(self):
        wake, prompts, _ = self.good()
        lines = []
        for line in wake.read_text().splitlines():
            stamp, body = line[1:].split("] ", 1)
            if "WAKE" in body:
                stamp = str((int(stamp) // 20000 + 1) * 20000)                    # held back to the next 20 s flush
            lines.append("[%s] %s" % (stamp, body))
        lines.sort(key=lambda l: int(l[1:14]))
        self.refused(self.write("clump.log", "\n".join(lines) + "\n"), prompts, "disagree")

    def test_a_clock_jump_inside_one_boot_is_refused(self):
        wake, prompts, _ = self.good()
        lines = wake.read_text().splitlines()
        wakes = [i for i, l in enumerate(lines) if "WAKE" in l]
        cut = wakes[len(wakes) // 2]
        shifted = []
        for i, line in enumerate(lines):
            stamp, body = line[1:].split("] ", 1)
            shifted.append("[%d] %s" % (int(stamp) + (5000 if i >= cut else 0), body))
        self.refused(self.write("jump.log", "\n".join(shifted) + "\n"), prompts, "disagree")

    def test_one_model_cannot_wake_twice_at_one_device_time(self):
        wake, prompts, _ = self.good()
        lines = wake.read_text().splitlines()
        first = next(l for l in lines if "WAKE" in l)
        stamp, body = first[1:].split("] ", 1)
        clone = "[%d] %s" % (int(stamp) + 100, body)                   # same t_ms, same model, other stamp
        i = lines.index(first)
        lines.insert(i + 1, clone)
        self.refused(self.write("same.log", "\n".join(lines) + "\n"), prompts, "one device time")

    def test_records_out_of_time_order_are_refused(self):
        wake, prompts, _ = self.good()
        late_marker = json.dumps({"kind": "aborted", "t_ms": T0})
        self.refused(wake, self.write("late.jsonl", prompts.read_text() + late_marker + "\n"), "time order")

    def test_model_index_must_stay_with_its_model(self):
        wake, prompts, _ = self.good()
        extra = stamped(T0 + 10 ** 7, wake_text(T0 + 10 ** 7, MOS, idx=1))
        self.refused(self.write("idx.log", wake.read_text() + extra + "\n"), prompts, "idx")

    def test_prompt_with_the_wrong_phrase_is_a_mislabeled_log(self):
        wake, prompts, records = self.good()
        for r in records:
            if r["kind"] == "prompt" and r["model"] == HIE:
                r["phrase_id"] = "mosaico"
        self.refused(wake, self.write("m.jsonl", "\n".join(json.dumps(r) for r in records) + "\n"), "phrase")

    def test_unknown_model_or_distance_in_a_prompt(self):
        wake, prompts, records = self.good()
        for field, value in (("model", "wn9_other"), ("distance_m", 2), ("n", 0), ("n", 11), ("n", True)):
            mutated = [dict(r) for r in records]
            first = next(r for r in mutated if r["kind"] == "prompt")
            first[field] = value
            self.refused(wake, self.write("u.jsonl", "\n".join(json.dumps(r) for r in mutated) + "\n"))

    def test_duplicated_and_extra_prompts(self):
        wake, prompts, records = self.good()
        first = next(r for r in records if r["kind"] == "prompt")
        self.refused(wake, self.write("d.jsonl", prompts.read_text() + json.dumps(dict(first, t_ms=first["t_ms"] + 9 * 10 ** 7)) + "\n"))
        two = self.write("two.jsonl", prompts.read_text() * 2)
        self.refused(wake, two)

    def test_cues_too_close_for_their_windows(self):
        wake, prompts, records = self.good()
        mutated = [dict(r) for r in records]
        ps = [r for r in mutated if r["kind"] == "prompt"]
        ps[1]["t_ms"] = ps[0]["t_ms"] + 3999
        self.refused(wake, self.write("c.jsonl", "\n".join(json.dumps(r) for r in mutated) + "\n"), "overlap")

    def test_cue_inside_the_tv_window(self):
        wake, prompts, records = self.good()
        tv_start = next(r for r in records if r["kind"] == "tv_window")["t_ms"]
        last = [r for r in records if r["kind"] == "prompt"][-1]
        stray = dict(last, t_ms=tv_start + 600_000)                 # the last cue, moved into the window
        lines = [json.dumps(r) for r in records if r is not last]
        lines.insert(len(lines) - 1, json.dumps(stray))             # before the end marker: order stays valid
        self.refused(wake, self.write("s.jsonl", "\n".join(lines) + "\n"), "TV window")

    def test_header_that_asks_for_a_lower_bar(self):
        wake, prompts, records = self.good()
        for key, value in (("per_cell", 5), ("tv_window_min", 30), ("distances_m", [1, 2])):
            mutated = [dict(r) for r in records]
            mutated[0][key] = value
            self.refused(wake, self.write("h.jsonl", "\n".join(json.dumps(r) for r in mutated) + "\n"), "bar")

    def test_records_before_a_header_and_reordered_records(self):
        wake, prompts, records = self.good()
        lines = [json.dumps(r) for r in records]
        self.refused(wake, self.write("nh.jsonl", "\n".join(lines[1:]) + "\n"), "header")
        swapped = lines[:]
        swapped[3], swapped[8] = swapped[8], swapped[3]
        self.refused(wake, self.write("sw.jsonl", "\n".join(swapped) + "\n"))

    def test_tv_marker_problems(self):
        wake, prompts, records = self.good()
        lines = [json.dumps(r) for r in records]
        self.refused(wake, self.write("e.jsonl", "\n".join(lines[:-2] + [lines[-1]]) + "\n"), "without a start")
        self.refused(wake, self.write("dd.jsonl", "\n".join(lines + [lines[-2]]) + "\n"))
        self.refused(wake, self.write("dd2.jsonl", "\n".join(lines + [lines[-1]]) + "\n"), "twice")

    def test_header_phrases_must_match_the_models(self):
        wake, prompts, records = self.good()
        mutated = [dict(r) for r in records]
        mutated[0]["phrases"] = {MOS: "hi_esp", HIE: "mosaico"}
        self.refused(wake, self.write("ph.jsonl", "\n".join(json.dumps(r) for r in mutated) + "\n"), "phrase ids")

    def test_a_model_in_two_sessions_is_refused(self):
        wake, prompts, records = self.good()
        self.refused(wake, self.write("both.jsonl", prompts.read_text() + json.dumps(records[0]) + "\n"), "two sessions")

    def test_json_out_never_overwrites_an_input_and_nothing_is_written_on_refusal(self):
        wake, prompts, _ = self.good()
        code, _, err = self.run_score(wake, prompts, extra=["--json-out", str(prompts)])
        self.assertEqual(code, 64)
        out = self.path("score.json")
        empty = self.write("empty.log", "")
        self.run_score(empty, prompts, extra=["--json-out", str(out)])
        self.assertFalse(out.exists())
        out.write_text("older result\n")
        self.run_score(empty, prompts, extra=["--json-out", str(out)])
        self.assertEqual(out.read_text(), "older result\n")


# ======================================================================== timing and matching

class MatchingTests(Base):
    def hit(self, offset):
        """Is the single first cue of the first cell hit by a wake `offset` ms after it?"""
        wake, prompts, records = self.session(hits={(MOS, 1): 0})
        first = next(r for r in records if r["kind"] == "prompt")
        at = first["t_ms"] + offset
        extra = stamped(at, wake_text(at, MOS))
        lines = wake.read_text().splitlines() + [extra]
        lines.sort(key=lambda l: int(l[1:14]))
        log = self.write("w2.log", "\n".join(lines) + "\n")
        r = self.result(log, prompts)["models"][MOS]
        return r["hits_1m"], r["false_accepts_outside"]

    def test_the_window_is_200_to_4000_ms_inclusive(self):
        self.assertEqual(self.hit(199), (0, 1))
        self.assertEqual(self.hit(200), (1, 0))
        self.assertEqual(self.hit(2500), (1, 0))
        self.assertEqual(self.hit(4000), (1, 0))
        self.assertEqual(self.hit(4001), (0, 1))
        self.assertEqual(self.hit(-5), (0, 1))

    def test_a_wake_before_the_cue_is_not_credited_to_it(self):
        self.assertEqual(self.hit(-1500), (0, 1))

    def test_wake_time_uses_the_least_delayed_stamp_not_the_latest(self):
        wake, prompts, records = self.session(hits={(MOS, 1): 0})
        cue = next(r for r in records if r["kind"] == "prompt")
        at = cue["t_ms"] + 3900                                         # inside the window by 100 ms
        tv = next(r["t_ms"] for r in records if r["kind"] == "tv_window")
        late = tv + 100_000                                             # a wake whose line reached the host 800 ms late
        lines = wake.read_text().splitlines() + [stamped(at, wake_text(at, MOS)),
                                                  "[%d] WAKE t_ms=%d model=%s idx=0 frame_ms=32" % (late + 800, late - BOOT, MOS)]
        lines.sort(key=lambda l: int(l[1:14]))
        r = self.result(self.write("jit.log", "\n".join(lines) + "\n"), prompts)["models"][MOS]
        self.assertEqual(r["hits_1m"], 1)

    def test_each_cue_is_hit_once_and_extra_wakes_are_reported(self):
        wake, prompts, records = self.session()
        first = next(r for r in records if r["kind"] == "prompt")
        at = first["t_ms"] + 2500
        lines = wake.read_text().splitlines() + [stamped(at, wake_text(at, MOS))]
        lines.sort(key=lambda l: int(l[1:14]))
        r = self.result(self.write("x.log", "\n".join(lines) + "\n"), prompts)["models"][MOS]
        self.assertEqual((r["hits_1m"], r["extra_wakes_in_own_prompts"], r["false_accepts_outside"]), (10, 1, 0))

    def test_the_other_model_in_a_cue_is_reported_not_a_false_accept_and_not_a_hit(self):
        wake, prompts, records = self.session(hits={(MOS, 1): 0})
        mos_cue = [r for r in records if r["kind"] == "prompt" and r["model"] == MOS and r["distance_m"] == 1][:4]
        extra = [(r["t_ms"] + 1500, HIE) for r in mos_cue]
        lines = wake.read_text().splitlines() + [stamped(t, wake_text(t, m)) for t, m in extra]
        lines.sort(key=lambda l: int(l[1:14]))
        r = self.result(self.write("w3.log", "\n".join(lines) + "\n"), prompts)
        mos, hie = r["models"][MOS], r["models"][HIE]
        self.assertEqual(mos["hits_1m"], 0)                    # the other model's wakes are not mine
        self.assertEqual(mos["other_model_wakes_in_own_prompts"], 4)
        self.assertEqual(hie["false_accepts_tv"] + hie["false_accepts_outside"], 0)

    def test_a_wake_logged_under_the_other_model_name_does_not_count(self):
        wake, prompts, records = self.session()
        swapped = "\n".join(l.replace(MOS, "TMP").replace(HIE, MOS).replace("TMP", HIE) if "WAKE" in l else l
                            for l in wake.read_text().splitlines()) + "\n"
        swapped = swapped.replace("idx=0", "idx=X").replace("idx=1", "idx=0").replace("idx=X", "idx=1")
        r = self.result(self.write("sw.log", swapped), prompts)
        # every cue of a model is answered by the other model's name: nothing counts as a hit
        self.assertEqual(r["models"][MOS]["hits_1m"], 0)
        self.assertEqual(r["models"][HIE]["hits_3m"], 0)
        self.assertNotEqual(r["overall"], "GO")

    def test_false_accepts_are_split_between_the_tv_window_and_outside_it(self):
        wake, prompts, records = self.session(fa_tv={MOS: 2})
        first_cue = next(r for r in records if r["kind"] == "prompt")["t_ms"]
        stray = first_cue - 20_000                      # while walking to the mark, before the first cue
        lines = wake.read_text().splitlines() + [stamped(stray, wake_text(stray, MOS))]
        lines.sort(key=lambda l: int(l[1:14]))
        r = self.result(self.write("o.log", "\n".join(lines) + "\n"), prompts)["models"][MOS]
        self.assertEqual((r["false_accepts_tv"], r["false_accepts_outside"]), (2, 1))
        self.assertEqual(r["state"], "GO")                 # only the TV window decides D-02

    def test_the_tv_window_edges_are_inclusive_and_a_wake_after_it_is_outside(self):
        wake, prompts, records = self.session()
        tv = [r["t_ms"] for r in records if r["kind"] == "tv_window"]
        extra = [(tv[0], MOS), (tv[1], MOS), (tv[1] + 1, MOS), (tv[0] - 1, MOS)]
        lines = wake.read_text().splitlines() + [stamped(t, wake_text(t, m)) for t, m in extra]
        lines.sort(key=lambda l: int(l[1:14]))
        r = self.result(self.write("edge.log", "\n".join(lines) + "\n"), prompts)["models"][MOS]
        self.assertEqual((r["false_accepts_tv"], r["false_accepts_outside"]), (2, 2))

    def test_a_second_wake_of_one_model_inside_the_other_models_cue_is_not_an_extra_of_its_own(self):
        wake, prompts, records = self.session()
        cue = next(r for r in records if r["kind"] == "prompt" and r["model"] == MOS)
        extra = [(cue["t_ms"] + 2000, HIE), (cue["t_ms"] + 3000, HIE)]
        lines = wake.read_text().splitlines() + [stamped(t, wake_text(t, m)) for t, m in extra]
        lines.sort(key=lambda l: int(l[1:14]))
        r = self.result(self.write("x2.log", "\n".join(lines) + "\n"), prompts)["models"]
        self.assertEqual(r[HIE]["extra_wakes_in_own_prompts"], 0)
        self.assertEqual(r[MOS]["other_model_wakes_in_own_prompts"], 2)

    def test_a_reboot_in_the_middle_starts_a_new_clock_but_not_a_new_session(self):
        wake, prompts, records = self.session()
        lines = wake.read_text().splitlines()
        cut = int([l for l in lines if "WAKE" in l][25][1:14])           # in the middle of the second model's cues
        out = []
        for line in lines:
            stamp, body = line[1:].split("] ", 1)
            if "WAKE" in body and int(stamp) >= cut:
                new_boot = cut - 5000
                body = wake_text(int(stamp), body.split("model=")[1].split()[0], boot=new_boot)
            out.append("[%s] %s" % (stamp, body))
        r = self.result(self.write("reboot.log", "\n".join(out) + "\n"), prompts)
        self.assertEqual(r["wake_log"]["boots"], 2)
        self.assertEqual(r["models"][MOS]["hits_1m"], 10)


# ======================================================================== partial and mistimed data

class CompletenessTests(Base):
    def test_a_cell_with_only_some_prompts_never_scores_a_pass(self):
        wake, prompts, records = self.session()
        keep = [r for r in records if not (r["kind"] == "prompt" and r["model"] == MOS and r["distance_m"] == 1 and r["n"] > 8)]
        short = self.write("short.jsonl", "\n".join(json.dumps(r) for r in keep) + "\n")
        r = self.result(wake, short)["models"][MOS]
        self.assertEqual((r["hits_1m"], r["seen_1m"]), (8, 8))
        self.assertEqual(r["state"], "INCOMPLETE")
        code, out, _ = self.run_score(wake, short)
        self.assertEqual(code, 3)

    def test_every_prefix_of_the_prompt_log_is_never_go(self):
        wake, prompts, records = self.session()
        lines = [json.dumps(r) for r in records]
        for cut in range(2, len(lines)):
            part = self.write("pre.jsonl", "\n".join(lines[:cut]) + "\n")
            try:
                result = self.result(wake, part)
            except score.InputError:
                continue
            self.assertNotEqual(result["overall"], "GO", "prefix of %d lines scored GO" % cut)

    def test_a_device_log_cut_short_is_never_go_at_any_cut_before_the_window_ends(self):
        wake, prompts, records = self.session()
        lines = wake.read_text().splitlines()
        end = records[-1]["t_ms"]
        stamps = [int(l[1:14]) for l in lines]
        for cut_at in range(stamps[0] + 60_000, end - 35_000, 90_000):
            kept = [l for l, s in zip(lines, stamps) if s <= cut_at]
            try:
                result = self.result(self.write("cut.log", "\n".join(kept) + "\n"), prompts)
            except score.InputError:
                continue
            self.assertNotEqual(result["overall"], "GO", "device log cut at +%d s scored GO" % ((cut_at - stamps[0]) // 1000))

    def test_a_device_gap_inside_the_tv_window_makes_it_incomplete_even_with_no_false_accepts(self):
        wake0, prompts0, records0 = self.session()
        tv = [r["t_ms"] for r in records0 if r["kind"] == "tv_window"]
        mid = tv[0] + 30 * 60000
        wake, prompts, records = self.session(gaps=[(mid, mid + 31_000)])
        r = self.result(wake, prompts)["models"][MOS]
        self.assertEqual(r["state"], "INCOMPLETE")
        self.assertGreater(r["tv_max_log_gap_ms"], 30_000)
        self.assertEqual(r["false_accepts_tv"], 0)
        wake, prompts, records = self.session(gaps=[(mid, mid + 19_000)])        # a 30 s silence is tolerated
        self.assertEqual(self.result(wake, prompts)["models"][MOS]["state"], "GO")

    def test_a_device_log_that_starts_after_the_cues_is_incomplete_not_no_go(self):
        wake, prompts, records = self.session(hits={(MOS, 1): 0}, alive_from=T0 + 10 * 60000)
        r = self.result(wake, prompts)["models"][MOS]
        self.assertEqual((r["hits_1m"], r["state"]), (0, "INCOMPLETE"))       # 0 of 10 with nobody listening

    def test_a_silence_of_exactly_30_seconds_in_a_cell_is_tolerated_30_001_ms_is_not(self):
        _, prompts, records = self.session()
        loaded = score.load_prompts(prompts)
        cell = [p for p in loaded["prompts"] if p["model"] == MOS and p["distance_m"] == 1]
        lo, hi = cell[0]["t_ms"], cell[-1]["t_ms"] + score.WINDOW_MAX_MS
        far = records[-1]["t_ms"] + 3_600_000                            # one wake of each model, far from every cue
        def log(step):
            alive = [lo + step * k for k in range(1, (hi - lo) // step + 1)]
            return {"wakes": [{"model": m, "idx": IDX[m], "t_ms": 1, "stamp_ms": far, "time_ms": far + i,
                               "frame_ms": 32.0, "boot": 1} for i, m in enumerate((MOS, HIE))],
                    "alive": alive, "segments": 1, "cpu_lines": 0}
        state = lambda step: score.score(log(step), loaded)["models"][MOS]["state"]
        self.assertEqual(state(score.MAX_LIVE_GAP_MS), "NO-GO")          # watched throughout: 0 of 10 is a result
        self.assertEqual(state(score.MAX_LIVE_GAP_MS + 1), "INCOMPLETE")  # a gap: nobody can say it was 0 of 10

    def test_a_window_of_59_minutes_is_incomplete(self):
        wake, prompts, _ = self.session(tv_minutes=59)
        r = self.result(wake, prompts)["models"][MOS]
        self.assertEqual(r["state"], "INCOMPLETE")
        self.assertAlmostEqual(r["tv_window_ms"] / 60000, 59, places=3)
        code, out, _ = self.run_score(wake, prompts)
        self.assertEqual(code, 3)
        self.assertIn("at least 60 are required", out)

    def test_a_window_of_exactly_sixty_minutes_counts(self):
        wake, prompts, _ = self.session(tv_minutes=60)
        self.assertEqual(self.result(wake, prompts)["models"][MOS]["state"], "GO")

    def test_a_short_window_with_three_false_accepts_is_already_no_go(self):
        wake, prompts, _ = self.session(tv_minutes=59, fa_tv={MOS: 3})
        self.assertEqual(self.result(wake, prompts)["models"][MOS]["state"], "NO-GO")

    def test_no_end_marker_and_no_start_marker(self):
        wake, prompts, records = self.session()
        no_end = [json.dumps(r) for r in records[:-1]]
        r = self.result(wake, self.write("ne.jsonl", "\n".join(no_end) + "\n"))["models"][MOS]
        self.assertEqual(r["state"], "INCOMPLETE")
        self.assertFalse(r["tv_window_has_end_marker"])
        no_tv = [json.dumps(r) for r in records if r["kind"] != "tv_window"]
        r = self.result(wake, self.write("nt.jsonl", "\n".join(no_tv) + "\n"))["models"][MOS]
        self.assertEqual(r["state"], "INCOMPLETE")

    def test_a_device_log_from_another_day_is_incomplete_everywhere(self):
        wake, prompts, records = self.session()
        old = "\n".join("[%d] %s" % (int(l[1:14]) - 86_400_000, l.split("] ", 1)[1]) for l in wake.read_text().splitlines()) + "\n"
        result = self.result(self.write("old.log", old), prompts)
        self.assertEqual(result["overall"], "INCOMPLETE")
        self.assertEqual({result["models"][m]["hits_1m"] for m in (MOS, HIE)}, {0})

    def test_a_model_that_never_woke_is_not_declared_no_go_from_nothing(self):
        wake, prompts, _ = self.session(hits={(HIE, 1): 0, (HIE, 3): 0})
        result = self.result(wake, prompts)
        self.assertEqual(result["models"][HIE]["state"], "INCOMPLETE")
        self.assertIn("no WAKE line of this model", " ".join(t for _, _, t in result["models"][HIE]["checks"]))
        self.assertEqual(result["overall"], "INCOMPLETE")

    def test_a_model_that_woke_only_elsewhere_and_failed_is_no_go(self):
        wake, prompts, _ = self.session(hits={(HIE, 1): 0, (HIE, 3): 0}, fa_tv={HIE: 1})
        result = self.result(wake, prompts)
        self.assertEqual(result["models"][HIE]["state"], "NO-GO")

    def test_the_second_model_missing_from_the_prompt_log(self):
        wake, prompts, records = self.session(models=[MOS])
        result = self.result(wake, prompts)
        self.assertEqual(result["models"][MOS]["state"], "GO")
        self.assertEqual(result["models"][HIE]["state"], "INCOMPLETE")
        self.assertEqual(result["overall"], "INCOMPLETE")
        code, out, _ = self.run_score(wake, prompts)
        self.assertEqual(code, 3)
        self.assertIn("winner cannot be named", out)

    def test_two_single_model_sessions_joined_are_scored_together(self):
        a = self.path("a.jsonl")
        b = self.path("b.jsonl")
        _, ra = run_bench(a, models=[MOS], start=T0)
        _, rb = run_bench(b, models=[HIE], start=T0 + 4 * 3600_000)
        text_a = device_log(ra)
        text_b = device_log(rb, boot=T0 + 4 * 3600_000 - 120_000)
        wake = self.write("both.log", text_a + text_b)
        prompts = self.write("both.jsonl", a.read_text() + b.read_text())
        result = self.result(wake, prompts)
        self.assertEqual(result["overall"], "GO")
        self.assertEqual(result["wake_log"]["boots"], 2)

    def test_a_stopped_session_is_noted_and_incomplete(self):
        path = self.path("ab.jsonl")
        code, records = run_bench(path, abort_after=2)
        self.assertEqual(code, 130)
        wake = self.write("ab.log", device_log(records, alive_end_pad=60_000))
        result = self.result(wake, path)
        self.assertEqual(result["overall"], "INCOMPLETE")
        self.assertIn("stopped early", " ".join(result["models"][MOS]["notes"]))

    def test_both_models_failing_is_no_go_with_exit_1(self):
        wake, prompts, _ = self.session(hits={(MOS, 1): 3, (HIE, 3): 2})
        code, out, _ = self.run_score(wake, prompts)
        self.assertEqual(code, 1)
        self.assertIn("overall: NO-GO", out)

    def test_one_model_failing_and_one_incomplete_is_incomplete(self):
        wake, prompts, _ = self.session(hits={(MOS, 1): 3}, tv_minutes=30)
        self.assertEqual(self.result(wake, prompts)["models"][MOS]["state"], "NO-GO")
        self.assertEqual(self.result(wake, prompts)["models"][HIE]["state"], "INCOMPLETE")
        self.assertEqual(self.result(wake, prompts)["overall"], "INCOMPLETE")


# ======================================================================== CPU

class CpuTests(Base):
    def test_percent_is_detect_time_over_the_32_ms_frame(self):
        windows = score.load_cpu_log(self.write("c.log", "".join(
            stamped(T0 + i, cpu_text(8000)) + "\n" for i in range(10))))
        table = score.cpu_table(windows)
        self.assertEqual(table["avg_pct"], Fraction(25))
        self.assertEqual((table["min_pct"], table["max_pct"], table["windows"]), (25, 25, 10))

    def test_average_is_weighted_by_frames_and_min_max_are_per_window(self):
        text = "\n".join([cpu_text(3200, frames=100), cpu_text(9600, frames=300), cpu_text(6400, frames=100)]) + "\n"
        table = score.cpu_table(score.load_cpu_log(self.write("w.log", text)))
        self.assertEqual(table["avg_pct"], Fraction(100 * (3200 * 100 + 9600 * 300 + 6400 * 100), 500 * 32000))
        self.assertEqual(table["avg_pct"], 24)                          # an unweighted mean would be 20
        self.assertEqual((table["min_pct"], table["max_pct"]), (10, 30))

    def test_a_fractional_average_is_accepted(self):
        table = score.cpu_table(score.load_cpu_log(self.write("f.log", cpu_text("11168.5") + "\n")))
        self.assertEqual(table["avg_pct"], Fraction("11168.5") * 100 / 32000)

    def test_highest_log_of_a_model_is_its_figure(self):
        wake, prompts, _ = self.session()
        quiet, steady = self.cpu("q.log", 12.0), self.cpu("s.log", 36.0)
        code, out, _ = self.run_score(wake, prompts, cpu={}, extra=["--cpu", "%s=%s" % (MOS, quiet), "--cpu", "%s=%s" % (MOS, steady),
                                                                    "--cpu", "%s=%s" % (HIE, quiet)])
        self.assertIn("36.00", out)
        self.assertEqual(code, 0)                       # hiesp passes, mosaico fails: hiesp wins
        self.assertIn("winner wn10_hiesp", out)

    def test_cpu_log_problems(self):
        for text in ("", "nothing here\n", cpu_text(5000, frames=0) + "\n", cpu_text(5000, frames=10 ** 6) + "\n",
                     cpu_text(5000, window_ms=0) + "\n", "SPIKE_CPU window_ms=10000 detect_us_avg=x frames=5\n"):
            with self.assertRaises(score.InputError, msg=text):
                score.load_cpu_log(self.write("bad.log", text))

    def test_every_cpu_log_of_a_model_must_be_long_enough(self):
        wake, prompts, _ = self.session()
        long_, short = self.cpu("long.log", 10.0), self.cpu("short2.log", 10.0, windows=3)
        code, out, _ = self.run_score(wake, prompts, cpu={}, extra=["--cpu", "%s=%s" % (MOS, long_), "--cpu", "%s=%s" % (MOS, short),
                                                                    "--cpu", "%s=%s" % (HIE, long_)])
        self.assertEqual(self.result_state(out, MOS), "INCOMPLETE")
        self.assertEqual(code, 3)

    def result_state(self, out, model):
        return next(line.split()[-1] for line in out.splitlines() if line.startswith(model + "  "))

    def test_less_than_a_minute_of_windows_is_incomplete(self):
        wake, prompts, _ = self.session()
        short = self.cpu("short.log", 10.0, windows=3)
        code, out, _ = self.run_score(wake, prompts, cpu={}, extra=["--cpu", "%s=%s" % (MOS, short), "--cpu", "%s=%s" % (HIE, short)])
        self.assertEqual(code, 3)
        self.assertIn("less than a minute", out)

    def test_no_cpu_table_is_incomplete(self):
        wake, prompts, _ = self.session()
        code, out, _ = self.run_score(wake, prompts, cpu={})
        self.assertEqual(code, 3)
        self.assertIn("no CPU table", out)

    def test_bad_cpu_arguments(self):
        wake, prompts, _ = self.session()
        for extra in (["--cpu", "wn9_x=file"], ["--cpu", "nofile"], ["--model-size", "%s=0" % MOS], ["--model-size", "%s=ten" % MOS]):
            code, _, err = self.run_score(wake, prompts, extra=extra)
            self.assertEqual(code, 64, extra)
        code, _, _ = self.run_score(wake, prompts, extra=["--cpu", "%s=%s" % (MOS, self.path("absent.log"))])
        self.assertEqual(code, 2)


# ======================================================================== outputs and the stamp helper

class OutputTests(Base):
    def test_json_report_is_complete_and_atomic(self):
        wake, prompts, _ = self.session(fa_tv={MOS: 1})
        out = self.path("score.json")
        code, _, _ = self.run_score(wake, prompts, extra=["--json-out", str(out)])
        self.assertEqual(code, 0)
        data = json.loads(out.read_text())
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["overall"], "GO")
        m = data["models"][MOS]
        for key in ("hits_1m", "hits_3m", "seen_1m", "false_accepts_tv", "false_accepts_outside", "tv_window_ms",
                    "cpu_pct", "model_size_bytes", "state", "other_model_wakes_in_own_prompts"):
            self.assertIn(key, m)
        self.assertEqual(data["bar"]["cpu_pct_under"], 35)
        self.assertEqual(data["tie_break_order"][0], "3 m hits")
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".score-")], [])
        self.assertNotIn(str(self.dir), out.read_text())              # no path of the machine in a fixture

    def test_report_names_the_failing_criterion_and_its_numbers(self):
        wake, prompts, _ = self.session(hits={(MOS, 1): 7})
        code, out, _ = self.run_score(wake, prompts)
        self.assertRegex(out, r"1 m\s+FAIL\s+7 of 10 prompts answered, bar 8 of 10")

    def test_stamp_prefixes_each_line_when_it_arrives(self):
        times = iter([1_795_600_000.125, 1_795_600_001.5, 1_795_600_002.0])
        source = io.BytesIO(b"first\nsecond\r\nlast without newline")
        sink = io.BytesIO()
        score.stamp_stream(source, sink, clock=lambda: next(times))
        self.assertEqual(sink.getvalue().split(b"\n")[:2], [b"[1795600000125] first", b"[1795600001500] second\r"])
        self.assertTrue(sink.getvalue().endswith(b"last without newline\n"))

    def test_stamp_through_the_real_command_feeds_the_scorer(self):
        raw = "boot\nI (12) app: ready\n" + wake_text(BOOT + 5000, MOS) + "\n" + cpu_text(5000) + "\n"
        done = subprocess.run([sys.executable, str(HERE / "score.py"), "stamp"], input=raw.encode(), capture_output=True)
        self.assertEqual(done.returncode, 0)
        lines = done.stdout.decode().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertTrue(all(l.startswith("[") and l[14:16] == "] " for l in lines))
        log = score.load_wake_log(self.write("st.log", done.stdout.decode()))
        self.assertEqual(len(log["wakes"]), 1)
        self.assertEqual(log["wakes"][0]["model"], MOS)

    def test_esp_idf_prefix_and_colour_codes_are_read(self):
        at = T0 + 1000
        text = "[%d] \x1b[0;32mI (1234) wake: WAKE t_ms=%d model=%s idx=0 frame_ms=32\x1b[0m\r\n" % (at, at - BOOT, MOS)
        text += "[%d] I (99) cpu: SPIKE_CPU window_ms=10000 detect_us_avg=5000 frames=312\n" % (at + 5)
        log = score.load_wake_log(self.write("p.log", text))
        self.assertEqual(log["wakes"][0]["time_ms"], at)
        self.assertEqual(len(log["alive"]), 2)

    def test_lines_that_are_not_ours_are_ignored(self):
        at = T0 + 1000
        text = "[%d] I (5) afe: wake word model loaded\n[%d] %s\n" % (at, at + 1, wake_text(at + 1, HIE))
        self.assertEqual(len(score.load_wake_log(self.write("n.log", text))["wakes"]), 1)


if __name__ == "__main__":
    unittest.main()
