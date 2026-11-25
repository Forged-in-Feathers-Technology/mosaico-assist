#!/usr/bin/env python3
"""Median and worst end-of-speech to first-audio time per design and row, and the CONTEXT rule.

  timing.py FIXTURE_DIR [--a-cancel-proven yes|no]

Reads `design-a-*.jsonl` and `design-b-*.jsonl` (written by capture.py) and prints one JSON
object: runs_count, failed_count, design_a and design_b with median_ms and worst_ms, the
rows under each, and the rule's choice.

The rule (01-CONTEXT.md, Claude's Discretion; it is fixed here and is not tuned):

    choose B unless B's median end-of-speech to first-audio time exceeds 2.5 s (the extra
    round trip exceeds the budget) AND A's TTS cancel path is proven.

Exactly 2.5 s is within the budget. A's own timing is reported and is never an input of the
rule. "B's median" is the highest per-row median, so a slow row cannot hide in a pooled
figure; the pooled median is reported next to it.

A run counts only when its status is `ok` and its time is a positive finite number; every
other run is skipped and counted (`failed_count`, and per status in `failed_by_status`).
Standard library only.
"""
import argparse
import json
import math
import statistics
import sys
from pathlib import Path

BUDGET_MS = 2500


def median_ms(values):
    """Median of a non-empty list of numbers (milliseconds)."""
    values = list(values)
    if not values:
        raise ValueError("no values")
    return statistics.median(values)


def apply_rule(b_median_ms, a_cancel_proven, budget_ms=BUDGET_MS):
    """"B" or "A". A only when B's median is strictly over the budget and A's cancel path is
    proven; otherwise B. A's own speed never enters."""
    if type(a_cancel_proven) is not bool:
        raise TypeError("a_cancel_proven must be true or false")
    if not isinstance(b_median_ms, (int, float)) or isinstance(b_median_ms, bool) \
            or not math.isfinite(b_median_ms) or b_median_ms < 0:
        raise ValueError("b_median_ms must be a finite, non-negative number")
    return "A" if (b_median_ms > budget_ms and a_cancel_proven) else "B"


def _valid_time(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value) and value > 0


def _round(value):
    return None if value is None else round(float(value), 1)


def _summary(rows):
    """rows: {row id: [run dicts]} -> the summary of one design."""
    pooled, per_row, failed, failed_by_status = [], {}, 0, {}
    for row, runs in sorted(rows.items()):
        good, row_failed = [], 0
        for run in runs:
            value = run.get("eos_to_first_audio_ms")
            if run.get("status") == "ok" and _valid_time(value):
                good.append((run.get("run"), float(value), run.get("eos_to_decision_ms")))
            else:
                row_failed += 1
                status = run.get("status") if run.get("status") != "ok" else "bad-timing"
                status = status if isinstance(status, str) else "unknown"
                failed_by_status[status] = failed_by_status.get(status, 0) + 1
        times = [g[1] for g in good]
        pooled += times
        first = next((g[1] for g in good if g[0] == 1), None)
        decisions = [g[2] for g in good if _valid_time(g[2])]
        per_row[row] = {
            "runs_count": len(good), "failed_count": row_failed,
            "median_ms": _round(median_ms(times)) if times else None,
            "worst_ms": _round(max(times)) if times else None,
            "best_ms": _round(min(times)) if times else None,
            "first_run_ms": _round(first),
            "decision_median_ms": _round(median_ms(decisions)) if decisions else None,
        }
        failed += row_failed
    medians = [r["median_ms"] for r in per_row.values() if r["median_ms"] is not None]
    return {
        "runs_count": len(pooled), "failed_count": failed, "failed_by_status": failed_by_status,
        "median_ms": _round(median_ms(pooled)) if pooled else None,
        "worst_ms": _round(max(pooled)) if pooled else None,
        "row_median_max_ms": _round(max(medians)) if medians else None,
        "rows": per_row,
    }


def load_runs(directory):
    """{design: {row: [run dicts]}} from the fixture files. A line that is not JSON, or a run
    without a design and a row, is an error: nothing is skipped silently."""
    found = {"design-a": {}, "design-b": {}}
    for path in sorted(Path(directory).glob("design-[ab]-*.jsonl")):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                raise ValueError("%s line %d is not JSON" % (path.name, number)) from None
            if not isinstance(record, dict) or record.get("type") != "run":
                continue
            design, row = record.get("format"), record.get("kind")
            if design not in found or not isinstance(row, str):
                raise ValueError("%s line %d: a run without a design and a row" % (path.name, number))
            found[design].setdefault(row, []).append(record)
    return found


def summarize(runs, a_cancel_proven=False, budget_ms=BUDGET_MS):
    """The JSON the decision record quotes. `runs` is the dict load_runs() returns."""
    a, b = _summary(runs.get("design-a", {})), _summary(runs.get("design-b", {}))
    out = {"runs_count": a["runs_count"] + b["runs_count"],
           "failed_count": a["failed_count"] + b["failed_count"],
           "design_a": a, "design_b": b}
    basis = b["row_median_max_ms"]
    out["rule"] = {"budget_ms": budget_ms, "a_cancel_proven": a_cancel_proven,
                   "b_median_basis_ms": basis,
                   "choice": apply_rule(basis, a_cancel_proven, budget_ms) if basis is not None else None}
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(prog="timing.py", description=__doc__.split("\n")[0])
    parser.add_argument("directory")
    parser.add_argument("--a-cancel-proven", choices=("yes", "no"), default="no")
    args = parser.parse_args(argv)
    try:
        result = summarize(load_runs(args.directory), args.a_cancel_proven == "yes")
    except (OSError, ValueError) as error:
        print("timing: %s" % error, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
