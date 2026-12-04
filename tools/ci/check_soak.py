#!/usr/bin/env python3
"""Judge the one-hour presence soak (Phase 4 SC5, PRES-04, UI-SPEC backstop) from a board log.

The firmware (CONFIG_MA_SOAK_MARKS) prints one MAMEM line labelled soak.<n> every
CONFIG_MA_SOAK_PERIOD_S seconds. Soak marks exist only in bench builds
(`tools/host/docker_build.sh LABEL --profile tools/cmake/profiles/bench.cmake`, D-15). The rows come from parse_mem.parse; every other MAMEM mark in
the log counts only for the floor rule. The verdict:

  PASS        all rules hold
  FAIL        a rule is broken (reasons below); a FAIL outranks INCOMPLETE
  INCOMPLETE  fewer than --min-marks (10) soak marks and nothing else wrong: the log cannot
              show a trend, so it is never a pass

  duration          the first and last soak mark are less than --min-seconds (3600) apart
                    (judged only with at least --min-marks marks)
  drift-int_free    the median int_free of the last five soak marks differs from the median of
  drift-int_largest the first five by more than --drift (2048) bytes; the same for the median
                    largest internal free block (int_largest). With --warmup-marks N the first
                    five are counted from mark N: the marks before the load starts carry the
                    one-time cost of first use (04-20 bench: -3 KB at the first agent screen,
                    then flat for an hour), which is not a leak. Duration, floor and reboot
                    still judge every mark.
  floor             the lowest int_free of any MAMEM mark from the first soak mark on is below
                    --floor (20480)
  reboot            a boot banner (ESP-ROM, rst:0x, boot: ESP-IDF, Calling app_main) appears
                    after the first soak mark, two lines share one seq with other contents (the
                    log spans two boots), or one soak.<n> number appears twice
  heap              an error-level log line names the heap or a failed allocation, or a
                    CORRUPT HEAP line appears

The floor and the drift are proposals (RESEARCH A9); the bench result may move them (plan 04-20).

Exit codes: 0 PASS, 1 FAIL, 2 the log cannot be read, has no MAMEM line or no soak mark, or a
MAMEM line is malformed, 3 INCOMPLETE, 64 bad command line.

  check_soak.py LOG [--floor 20480] [--drift 2048] [--min-seconds 3600] [--min-marks 10]
                    [--warmup-marks 0]
                    [--json-out FILE]

Standard library only.
"""
import argparse
import json
import re
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import parse_mem  # noqa: E402

EXIT_PASS, EXIT_FAIL, EXIT_BAD, EXIT_INCOMPLETE, EXIT_USAGE = 0, 1, 2, 3, 64

SOAK_RE = re.compile(r"^soak\.([0-9]+)$")
BANNER_RE = re.compile(r"ESP-ROM:|\brst:0x|\bboot: ESP-IDF|Calling app_main")
ERROR_RE = re.compile(r"(?:^|\s)E \(\d+\)")
HEAP_WORDS_RE = re.compile(r"heap|alloc(?:ation)? failed|failed to alloc|out of memory|no mem\b",
                           re.IGNORECASE)
HEAP_ANY_RE = re.compile(r"CORRUPT HEAP|heap_caps_alloc failed")
DRIFT_FIELDS = ("int_free", "int_largest")
EDGE = 5


def scan_log(text, first_soak_line):
    """(banner after the first soak mark, heap error seen) from the raw log lines."""
    reboot = heap = False
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = parse_mem.ANSI_RE.sub("", raw)
        if first_soak_line is not None and lineno > first_soak_line and BANNER_RE.search(line):
            reboot = True
        if HEAP_ANY_RE.search(line) or (ERROR_RE.search(line) and HEAP_WORDS_RE.search(line)):
            heap = True
    return reboot, heap


def judge(text, floor=20480, drift=2048, min_seconds=3600.0, min_marks=10, warmup=0):
    """The verdict dict. Raises parse_mem.ParseError for a malformed line and ValueError when
    the log holds no soak mark."""
    fail, rebooted = set(), False
    try:
        result = parse_mem.parse(text)
    except parse_mem.ParseError as exc:
        if "spans two boots" not in exc.message:
            raise
        # The two boots share a seq: a reboot, but the rows cannot be trusted any further.
        return {"verdict": "FAIL", "reasons": ["reboot"], "marks": 0, "span_s": 0.0,
                "floor_seen": None, "drift": {}, "detail": exc.message}
    rows = result["rows"]
    soak = []
    for row in rows:
        found = SOAK_RE.match(row["label"])
        if found:
            soak.append((int(found.group(1)), row))
    if not soak:
        raise ValueError("no soak.<n> mark in the log")
    soak_rows = [r for _, r in sorted(soak, key=lambda p: p[1]["t_us"])]
    numbers = [n for n, _ in soak]
    if len(set(numbers)) != len(numbers):
        rebooted = True
    first_line = min(r["line"] for r in soak_rows)
    banner, heap = scan_log(text, first_line)
    rebooted = rebooted or banner
    if rebooted:
        fail.add("reboot")
    if heap:
        fail.add("heap")

    t_first = soak_rows[0]["t_us"]
    low = min(r["int_free"] for r in rows if r["t_us"] >= t_first)
    if low < floor:
        fail.add("floor")
    span = (soak_rows[-1]["t_us"] - t_first) / 1e6

    drifts = {}
    enough = len(soak_rows) >= min_marks and len(soak_rows) - warmup >= 2 * EDGE
    if enough:
        if span < min_seconds:
            fail.add("duration")
        for field in DRIFT_FIELDS:
            head = statistics.median(r[field] for r in soak_rows[warmup:warmup + EDGE])
            tail = statistics.median(r[field] for r in soak_rows[-EDGE:])
            drifts[field] = {"first5_median": head, "last5_median": tail, "change": tail - head}
            if abs(tail - head) > drift:
                fail.add("drift-" + field)
    incomplete = [] if enough else ["too-few-marks"]
    verdict = "FAIL" if fail else ("INCOMPLETE" if incomplete else "PASS")
    return {"verdict": verdict, "reasons": sorted(fail) + (incomplete if not fail else []),
            "marks": len(soak_rows), "span_s": round(span, 1), "floor_seen": low,
            "floor": floor, "drift_limit": drift, "min_seconds": min_seconds,
            "warmup_marks": warmup, "drift": drifts}


EXIT_FOR = {"PASS": EXIT_PASS, "FAIL": EXIT_FAIL, "INCOMPLETE": EXIT_INCOMPLETE}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("check_soak: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    ap = _Parser(prog="check_soak.py", description="Judge the one-hour soak from a board log.")
    ap.add_argument("log", help="board log file, or - for stdin")
    ap.add_argument("--floor", type=int, default=20480, help="lowest int_free allowed (20480)")
    ap.add_argument("--drift", type=int, default=2048, help="largest median drift in bytes (2048)")
    ap.add_argument("--min-seconds", type=float, default=3600.0, help="shortest soak (3600)")
    ap.add_argument("--min-marks", type=int, default=10, help="fewest soak marks (10)")
    ap.add_argument("--warmup-marks", type=int, default=0, metavar="N",
                    help="leave the first N soak marks out of the drift baseline (0)")
    ap.add_argument("--json-out", metavar="FILE", help="also write the JSON verdict to FILE")
    args = ap.parse_args(argv)
    if args.warmup_marks < 0:
        ap.error("--warmup-marks must not be negative")
    try:
        if args.log == "-":
            text = sys.stdin.read()
        else:
            with open(args.log, "r", encoding="utf-8", errors="replace", newline=None) as handle:
                text = handle.read()
    except OSError as exc:
        sys.stderr.write("check_soak: cannot read %s: %s\n" % (args.log, exc.strerror))
        return EXIT_BAD
    try:
        report = judge(text, args.floor, args.drift, args.min_seconds, args.min_marks, args.warmup_marks)
    except (parse_mem.ParseError, ValueError) as exc:
        sys.stderr.write("check_soak: %s\n" % exc)
        return EXIT_BAD
    if args.json_out:
        try:
            with open(args.json_out, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
        except OSError as exc:
            sys.stderr.write("check_soak: cannot write %s: %s\n" % (args.json_out, exc.strerror))
            return EXIT_BAD
    sys.stdout.write("soak %s: %d marks over %.0f s, lowest int_free %s%s\n" % (
        report["verdict"], report["marks"], report["span_s"], report["floor_seen"],
        "" if not report["reasons"] else ", reasons: " + ", ".join(report["reasons"])))
    return EXIT_FOR[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
