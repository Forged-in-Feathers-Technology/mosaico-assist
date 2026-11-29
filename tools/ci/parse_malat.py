#!/usr/bin/env python3
"""Host parser for the MALAT and MAPRIV lines printed by components/ma_voice (VOX-02, VOX-04).

The firmware prints one MALAT line per finished voice turn, in milliseconds after the press
(`-` for a stage the turn never reached):

  MALAT turn=<n> outcome=<ok|cancel|error_<name>> press=<n> capture_open=<ms> eos=<ms> stt_end=<ms> conv_end=<ms> tts_url=<ms> first_audio=<ms> idle=<ms> [brain=<none|ha_ai|agent> brain_end=<ms|->]

The trailing brain pair is Phase 3 (which fallback brain answered, and when its reply arrived);
a Phase 2 line without it still parses and its brain columns read `-`.

and MAPRIV lines carrying the privacy counters (boot_s is seconds since boot):

  MAPRIV boot_s=<n> presses=<n> turns=<n> subscriber_opens=<n> frames_sent=<n>

Lines may sit inside other log text (an ESP-IDF prefix such as `I (1234) ma_voice: `, colour
escape codes, a trailing CR). Keys must appear in the order above with unsigned decimal
numbers, or `-` where allowed; anything else is an error. A line repeated in full is counted
once.

Latency (VOX-04): for each turn the end-of-speech to first-audio time and the four stage
deltas (eos to stt_end, stt_end to conv_end, conv_end to tts_url, tts_url to first_audio).
The median and maximum are taken over turns with outcome ok and every stage present; other
turns are listed and left out of the summary. A stage that is earlier than the one before it
is an error.

Privacy (VOX-02 leg b, D-21, --check-privacy): passes only when a MAPRIV line with
presses=0 and boot_s >= 300 exists and every MAPRIV line with presses=0 shows
subscriber_opens=0 and frames_sent=0, that is no capture subscriber was ever opened and no
audio frame was sent without a press.

Exit codes: 0 ok (privacy: passed), 1 a line is malformed or out of order, or the privacy
check found a violation (or the file cannot be read), 2 the log has no line of the kind
needed (MALAT; with --check-privacy, MAPRIV), 3 the privacy window was not reached (no
presses=0 MAPRIV line with boot_s >= 300), 64 bad command line.

  parse_malat.py [--format table|json] [--json-out FILE] [--check-privacy] LOG
                                                             (LOG may be - for stdin)

Standard library only.
"""
import argparse
import json
import re
import statistics
import sys

EXIT_OK, EXIT_BAD, EXIT_EMPTY, EXIT_WINDOW, EXIT_USAGE = 0, 1, 2, 3, 64

PRIVACY_WINDOW_S = 300

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
MALAT_START = re.compile(r"(?:^|\s)(MALAT [a-z_]+=.*)$")
MAPRIV_START = re.compile(r"(?:^|\s)(MAPRIV [a-z_]+=.*)$")

_N = r"([0-9]+)"
_MS = r"([0-9]+|-)"
MALAT_RE = re.compile(
    r"MALAT turn=" + _N + r" outcome=(ok|cancel|error_[a-z0-9_]+) press=" + _N +
    r" capture_open=" + _MS + r" eos=" + _MS + r" stt_end=" + _MS + r" conv_end=" + _MS +
    r" tts_url=" + _MS + r" first_audio=" + _MS + r" idle=" + _MS +
    r"(?: brain=(none|ha_ai|agent) brain_end=" + _MS + r")?\s*")
MAPRIV_RE = re.compile(
    r"MAPRIV boot_s=" + _N + r" presses=" + _N + r" turns=" + _N +
    r" subscriber_opens=" + _N + r" frames_sent=" + _N + r"\s*")

MALAT_FIELDS = ("turn", "outcome", "press", "capture_open", "eos", "stt_end", "conv_end",
                "tts_url", "first_audio", "idle", "brain", "brain_end")
MAPRIV_FIELDS = ("boot_s", "presses", "turns", "subscriber_opens", "frames_sent")
STAGES = ("eos", "stt_end", "conv_end", "tts_url", "first_audio")
DELTAS = (("eos_to_stt_end", "eos", "stt_end"),
          ("stt_end_to_conv_end", "stt_end", "conv_end"),
          ("conv_end_to_tts_url", "conv_end", "tts_url"),
          ("tts_url_to_first_audio", "tts_url", "first_audio"))
METRICS = ("eos_to_first_audio",) + tuple(name for name, _, _ in DELTAS)

MAX_VALUE = 0xFFFFFFFF


class ParseError(ValueError):
    """A MALAT or MAPRIV line is malformed. `line` is the 1-based log line."""

    def __init__(self, line, message):
        super().__init__("line %d: %s" % (line, message))
        self.line = line
        self.message = message


def _number(text, name, lineno):
    value = int(text)
    if value > MAX_VALUE:
        raise ParseError(lineno, "%s=%s is out of range (largest %d)" % (name, text, MAX_VALUE))
    return value


def parse_malat_line(text, lineno):
    found = MALAT_RE.fullmatch(text)
    if not found:
        raise ParseError(lineno, "malformed MALAT line (keys %s, in this order, unsigned "
                         "decimals or - for a stage): %r" % (" ".join(MALAT_FIELDS), text))
    row = {}
    for name, raw in zip(MALAT_FIELDS, found.groups()):
        if name in ("outcome", "brain"):
            row[name] = raw  # brain is None for a Phase 2 line
        elif raw is None or raw == "-":
            if name in ("turn", "press"):
                raise ParseError(lineno, "%s cannot be -" % name)
            row[name] = None
        else:
            row[name] = _number(raw, name, lineno)
    for name, first, second in DELTAS:
        if row[first] is not None and row[second] is not None and row[second] < row[first]:
            raise ParseError(lineno, "%s is %d ms but %s is %d ms: the stages are out of order"
                             % (second, row[second], first, row[first]))
    return row


def parse_mapriv_line(text, lineno):
    found = MAPRIV_RE.fullmatch(text)
    if not found:
        raise ParseError(lineno, "malformed MAPRIV line (keys %s, in this order, unsigned "
                         "decimals): %r" % (" ".join(MAPRIV_FIELDS), text))
    return {name: _number(raw, name, lineno) for name, raw in zip(MAPRIV_FIELDS, found.groups())}


def _diff(row, first, second):
    if row[first] is None or row[second] is None:
        return None
    return row[second] - row[first]


def add_latency(row):
    row["eos_to_first_audio"] = _diff(row, "eos", "first_audio")
    for name, first, second in DELTAS:
        row[name] = _diff(row, first, second)
    row["in_summary"] = row["outcome"] == "ok" and all(row[s] is not None for s in STAGES)


def _plain(value):
    return int(value) if float(value).is_integer() else value


def summarise(turns):
    counted = [t for t in turns if t["in_summary"]]
    if not counted:
        return None
    out = {"turns": len(counted)}
    for name in METRICS:
        values = [t[name] for t in counted]
        out[name] = {"median": _plain(statistics.median(values)), "max": max(values)}
    return out


def parse(text):
    """Parse a whole log. Returns {"turns", "privacy_lines", "duplicates"}."""
    turns, privacy, seen = [], [], set()
    duplicates = 0
    for lineno, raw in enumerate(text.splitlines(), start=1):
        clean = ANSI_RE.sub("", raw)
        malat = MALAT_START.search(clean)
        mapriv = None if malat else MAPRIV_START.search(clean)
        if not malat and not mapriv:
            continue
        body = (malat or mapriv).group(1).strip()
        if body in seen:
            duplicates += 1
            continue
        seen.add(body)
        if malat:
            row = parse_malat_line(body, lineno)
            add_latency(row)
            row["line"] = lineno
            turns.append(row)
        else:
            row = parse_mapriv_line(body, lineno)
            row["line"] = lineno
            privacy.append(row)
    return {"turns": turns, "privacy_lines": privacy, "duplicates": duplicates}


def check_privacy(privacy_lines):
    """Judge the MAPRIV lines. Returns the report dict; `exit` is the exit code."""
    idle = [p for p in privacy_lines if p["presses"] == 0]
    violations = [{"line": p["line"], "boot_s": p["boot_s"],
                   "subscriber_opens": p["subscriber_opens"], "frames_sent": p["frames_sent"]}
                  for p in idle if p["subscriber_opens"] > 0 or p["frames_sent"] > 0]
    window = [p for p in idle if p["boot_s"] >= PRIVACY_WINDOW_S]
    if not privacy_lines:
        verdict, code = "NO-DATA", EXIT_EMPTY
    elif violations:
        verdict, code = "FAIL", EXIT_BAD
    elif not window:
        verdict, code = "INCOMPLETE", EXIT_WINDOW
    else:
        verdict, code = "PASS", EXIT_OK
    return {"verdict": verdict, "exit": code, "idle_lines": len(idle),
            "window_lines": len(window), "window_s": PRIVACY_WINDOW_S, "violations": violations}


def _cell(value):
    return "-" if value is None else str(value)


def format_table(result):
    columns = ("turn", "outcome") + METRICS + ("brain", "brain_end", "in_summary")
    table = [list(columns)]
    for row in result["turns"]:
        table.append([("yes" if row[c] else "no") if c == "in_summary" else _cell(row[c])
                      for c in columns])
    widths = [max(len(line[i]) for line in table) for i in range(len(columns))]
    out = []
    for n, line in enumerate(table):
        cells = [cell.ljust(widths[i]) if columns[i] == "outcome" else cell.rjust(widths[i])
                 for i, cell in enumerate(line)]
        out.append("  ".join(cells).rstrip())
        if n == 0:
            out.append("  ".join("-" * w for w in widths))
    summary = result["summary"]
    out.append("")
    if summary is None:
        out.append("no turn has outcome ok with every stage present: nothing to summarise")
    else:
        out.append("summary over %d ok turn%s with every stage present (ms)"
                   % (summary["turns"], "" if summary["turns"] == 1 else "s"))
        for name in METRICS:
            out.append("  %-24s median %s  max %s" % (name, summary[name]["median"],
                                                      summary[name]["max"]))
    left_out = sum(1 for t in result["turns"] if not t["in_summary"])
    if left_out:
        out.append("%d turn%s listed but left out of the summary (not ok, or a stage missing)"
                   % (left_out, "" if left_out == 1 else "s"))
    if result["duplicates"]:
        out.append("%d repeated lines dropped" % result["duplicates"])
    return "\n".join(out) + "\n"


def format_privacy(report):
    out = ["privacy: %s" % report["verdict"],
           "  MAPRIV lines with presses=0: %d, of which boot_s >= %d: %d"
           % (report["idle_lines"], report["window_s"], report["window_lines"])]
    for v in report["violations"]:
        out.append("  violation on log line %d (boot_s=%d): subscriber_opens=%d frames_sent=%d"
                   % (v["line"], v["boot_s"], v["subscriber_opens"], v["frames_sent"]))
    if report["verdict"] == "INCOMPLETE":
        out.append("  no MAPRIV line with presses=0 reached boot_s=%d; keep the device idle "
                   "that long and log again" % report["window_s"])
    return "\n".join(out) + "\n"


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse exits 2 by default, which here means "no line"
        self.print_usage(sys.stderr)
        sys.stderr.write("parse_malat: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    ap = _Parser(prog="parse_malat.py",
                 description="Parse MALAT latency and MAPRIV privacy lines from a device log.")
    ap.add_argument("log", help="log file, or - for stdin")
    ap.add_argument("--format", choices=("table", "json"), default="table",
                    help="what to print on stdout (default table)")
    ap.add_argument("--json-out", metavar="FILE", help="also write the JSON result to FILE")
    ap.add_argument("--check-privacy", action="store_true",
                    help="judge the MAPRIV counters (VOX-02 leg b)")
    args = ap.parse_args(argv)

    try:
        if args.log == "-":
            text = sys.stdin.read()
        else:
            with open(args.log, "r", encoding="utf-8", errors="replace", newline=None) as handle:
                text = handle.read()
    except OSError as exc:
        sys.stderr.write("parse_malat: cannot read %s: %s\n" % (args.log, exc))
        return EXIT_BAD
    try:
        parsed = parse(text)
    except ParseError as exc:
        sys.stderr.write("parse_malat: %s: %s\n" % (args.log, exc))
        return EXIT_BAD

    result = {"turns": parsed["turns"], "summary": summarise(parsed["turns"]),
              "duplicates": parsed["duplicates"]}
    code = EXIT_OK
    privacy = None
    if args.check_privacy:
        privacy = check_privacy(parsed["privacy_lines"])
        code = privacy["exit"]
        result["privacy"] = {k: v for k, v in privacy.items() if k != "exit"}
        if code == EXIT_EMPTY:
            sys.stderr.write("parse_malat: no MAPRIV line in %s\n" % args.log)
            return EXIT_EMPTY
    elif not parsed["turns"]:
        sys.stderr.write("parse_malat: no MALAT line in %s\n" % args.log)
        return EXIT_EMPTY

    as_json = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.json_out:
        try:
            with open(args.json_out, "w", encoding="utf-8") as handle:
                handle.write(as_json)
        except OSError as exc:
            sys.stderr.write("parse_malat: cannot write %s: %s\n" % (args.json_out, exc))
            return EXIT_BAD
    if args.format == "json":
        sys.stdout.write(as_json)
    else:
        if parsed["turns"]:
            sys.stdout.write(format_table(result))
        if privacy is not None:
            sys.stdout.write(format_privacy(privacy))
    return code


if __name__ == "__main__":
    sys.exit(main())
