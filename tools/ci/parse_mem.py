#!/usr/bin/env python3
"""Host parser for the MAMEM lines printed by components/ma_memprobe (FND-05).

The firmware prints one line per memory mark:

  MAMEM seq=<n> t_us=<n> label=<name> int_free=<n> int_largest=<n> dma_free=<n> dma_largest=<n> psram_free=<n>

The line may sit inside other log text (an ESP-IDF prefix such as `I (1234) ma_memprobe: `,
colour escape codes, a trailing CR). All eight fields must be present, in this order, with
unsigned decimal numbers and a label made of letters, digits, dots and underscores (the
label is never empty: the firmware records a missing label as `unnamed`).

What the parser does with a log:

  - keeps every MAMEM line as its own row; two marks with the same label stay two rows
  - drops a line that repeats an earlier one in full (the firmware replays its last 48
    records once, for hosts that attached late); a second line with the same `seq` but
    other contents is an error, because the log then spans two boots
  - orders rows by t_us; rows with the same t_us keep log order; every row carries the
    device sequence number and the number of the log line it came from
  - reports the change from the previous row for every number (`delta`), and the sequence
    numbers that never appeared (marks lost before the host attached)

Exit codes: 0 rows printed, 1 a MAMEM line is malformed or two lines disagree about one
seq (or the file cannot be read), 2 the log has no MAMEM line, 64 bad command line.

  parse_mem.py [--format table|json] [--json-out FILE] LOG    (LOG may be - for stdin)

Standard library only.
"""
import argparse
import json
import re
import sys

FIELDS = ("seq", "t_us", "label", "int_free", "int_largest", "dma_free", "dma_largest",
          "psram_free")
NUMBERS = tuple(f for f in FIELDS if f != "label")
DELTA_FIELDS = ("t_us", "int_free", "int_largest", "dma_free", "dma_largest", "psram_free")

MAX_SIZE = 0xFFFFFFFF          # seq and byte counts are 32-bit on the device
MAX_T_US = 2 ** 63 - 1         # esp_timer_get_time() is int64_t

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
START_RE = re.compile(r"(?:^|\s)(MAMEM seq=.*)$")
NUMBER_RE = re.compile(r"^[0-9]+$")
LABEL_RE = re.compile(r"^[A-Za-z0-9._]+$")

EXIT_OK, EXIT_BAD, EXIT_EMPTY, EXIT_USAGE = 0, 1, 2, 64


class ParseError(ValueError):
    """A MAMEM line is malformed, or two lines disagree. `line` is the 1-based log line."""

    def __init__(self, line, message):
        super().__init__("line %d: %s" % (line, message))
        self.line = line
        self.message = message


def parse_line(text, lineno):
    """Parse the part of a log line that starts at `MAMEM seq=`. Returns a field dict."""
    tokens = text.split()
    if not tokens or tokens[0] != "MAMEM":
        raise ParseError(lineno, "not a MAMEM line")
    pairs = []
    for token in tokens[1:]:
        key, eq, value = token.partition("=")
        if not eq or not key:
            raise ParseError(lineno, "token %r is not key=value (a label cannot contain spaces)"
                             % token)
        pairs.append((key, value))
    keys = [k for k, _ in pairs]
    for key in keys:
        if keys.count(key) > 1:
            raise ParseError(lineno, "field %s appears more than once" % key)
        if key not in FIELDS:
            raise ParseError(lineno, "unknown field %s" % key)
    missing = [f for f in FIELDS if f not in keys]
    if missing:
        raise ParseError(lineno, "missing field%s: %s" % ("s" if len(missing) > 1 else "",
                                                           ", ".join(missing)))
    if keys != list(FIELDS):
        raise ParseError(lineno, "fields are out of order: %s (expected %s)"
                         % (" ".join(keys), " ".join(FIELDS)))
    row = dict(pairs)
    label = row["label"]
    if label == "":
        raise ParseError(lineno, "label is empty")
    if not LABEL_RE.match(label):
        raise ParseError(lineno, "label %r has characters other than letters, digits, dots "
                         "and underscores" % label)
    for name in NUMBERS:
        value = row[name]
        if not NUMBER_RE.match(value):
            raise ParseError(lineno, "%s=%r is not an unsigned decimal number" % (name, value))
        row[name] = int(value)
        limit = MAX_T_US if name == "t_us" else MAX_SIZE
        if row[name] > limit:
            raise ParseError(lineno, "%s=%s is out of range (largest %d)" % (name, value, limit))
    return row


def _missing_ranges(seqs):
    """Sequence numbers from 0 to the largest seen that never appeared, as [lo, hi] pairs."""
    ranges = []
    expected = 0
    for seq in sorted(seqs):
        if seq > expected:
            ranges.append([expected, seq - 1])
        expected = seq + 1
    return ranges


def parse(text):
    """Parse a whole log. Returns {"rows", "duplicates", "missing_seq"}; `rows` is empty
    when the log has no MAMEM line. Raises ParseError on a malformed line or a conflict."""
    kept = {}                   # seq -> row (first occurrence)
    order = []                  # rows in log order, duplicates left out
    duplicates = 0
    for lineno, raw in enumerate(text.splitlines(), start=1):
        found = START_RE.search(ANSI_RE.sub("", raw))
        if not found:
            continue
        row = parse_line(found.group(1), lineno)
        row["line"] = lineno
        earlier = kept.get(row["seq"])
        if earlier is not None:
            if all(earlier[f] == row[f] for f in FIELDS):
                duplicates += 1
                continue
            raise ParseError(lineno, "seq=%d already appeared on line %d with other contents; "
                             "the log spans two boots, split it" % (row["seq"], earlier["line"]))
        kept[row["seq"]] = row
        order.append(row)
    # sorted() is stable: equal t_us keeps log order.
    rows = sorted(order, key=lambda r: r["t_us"])
    previous = None
    for row in rows:
        if previous is None:
            row["delta"] = None
            row["gap_before"] = False
        else:
            row["delta"] = {f: row[f] - previous[f] for f in DELTA_FIELDS}
            row["gap_before"] = row["seq"] != previous["seq"] + 1
        previous = row
    return {"rows": rows, "duplicates": duplicates, "missing_seq": _missing_ranges(kept)}


def _signed(value):
    return "%+d" % value


def format_table(result):
    columns = [("seq", "seq"), ("t_us", "t_us"), ("label", "label")]
    for name in DELTA_FIELDS[1:]:
        columns.append((name, name))
        columns.append(("delta:" + name, "d_" + name))
    table = [[title for _, title in columns]]
    for row in result["rows"]:
        cells = []
        for key, _ in columns:
            if key.startswith("delta:"):
                delta = row["delta"]
                cells.append("-" if delta is None else _signed(delta[key[6:]]))
            elif key == "seq":
                cells.append(("~" if row["gap_before"] else "") + str(row["seq"]))
            else:
                cells.append(str(row[key]))
        table.append(cells)
    widths = [max(len(line[i]) for line in table) for i in range(len(columns))]
    out = []
    for n, line in enumerate(table):
        cells = []
        for i, cell in enumerate(line):
            numeric = columns[i][0] != "label"
            cells.append(cell.rjust(widths[i]) if numeric else cell.ljust(widths[i]))
        out.append("  ".join(cells).rstrip())
        if n == 0:
            out.append("  ".join("-" * w for w in widths))
    out.append("")
    out.append("%d rows, %d repeated lines dropped" % (len(result["rows"]), result["duplicates"]))
    if result["missing_seq"]:
        out.append("seq never seen: " + ", ".join(
            "%d" % lo if lo == hi else "%d-%d" % (lo, hi) for lo, hi in result["missing_seq"]))
    if any(r["gap_before"] for r in result["rows"]):
        out.append("~ marks a row whose delta spans missing marks")
    return "\n".join(out) + "\n"


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse exits 2 by default, which here means "no MAMEM line"
        self.print_usage(sys.stderr)
        sys.stderr.write("parse_mem: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    ap = _Parser(prog="parse_mem.py", description="Parse MAMEM lines from a device log.")
    ap.add_argument("log", help="log file, or - for stdin")
    ap.add_argument("--format", choices=("table", "json"), default="table",
                    help="what to print on stdout (default table)")
    ap.add_argument("--json-out", metavar="FILE", help="also write the JSON result to FILE")
    args = ap.parse_args(argv)

    try:
        if args.log == "-":
            text = sys.stdin.read()
        else:
            with open(args.log, "r", encoding="utf-8", errors="replace", newline=None) as handle:
                text = handle.read()
    except OSError as exc:
        sys.stderr.write("parse_mem: cannot read %s: %s\n" % (args.log, exc))
        return EXIT_BAD
    try:
        result = parse(text)
    except ParseError as exc:
        sys.stderr.write("parse_mem: %s: %s\n" % (args.log, exc))
        return EXIT_BAD
    if not result["rows"]:
        sys.stderr.write("parse_mem: no MAMEM line in %s\n" % args.log)
        return EXIT_EMPTY
    as_json = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.json_out:
        try:
            with open(args.json_out, "w", encoding="utf-8") as handle:
                handle.write(as_json)
        except OSError as exc:
            sys.stderr.write("parse_mem: cannot write %s: %s\n" % (args.json_out, exc))
            return EXIT_BAD
    sys.stdout.write(as_json if args.format == "json" else format_table(result))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
