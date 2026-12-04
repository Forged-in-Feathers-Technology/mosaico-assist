#!/usr/bin/env python3
"""Licence inventory check (FND-06).

Compares LICENSES.md with dependencies.lock and fails (exit 1, one
`VIOLATION file:line: [rule] message` line each) when the inventory cannot be trusted:

  lock-missing    dependencies.lock is missing, unreadable, or has no `dependencies:`
                  mapping, or the mapping is empty (an empty lock would pass everything)
  lock-entry      a lock entry has no version, or the same name appears twice
  table-missing   LICENSES.md is missing or has no table with the required header
  row-shape       a row does not have exactly five cells
  blank-cell      a cell is empty
  missing-row     a locked component has no row with the same name AND version
  duplicate-row   two rows have the same component and version
  unused-row      a row matches nothing in the lock and is not marked not-in-lock
  not-in-lock     the marker has no reason, or the row is marked not-in-lock although
                  the lock contains that exact name and version
  unknown-licence the licence cell says unknown, TBD, n/a, NOASSERTION or similar
                  without starting with UNKNOWN
  unknown-status  a row whose licence starts with UNKNOWN does not say so in the
                  redistribution status (it must start with UNKNOWN too, so an
                  unknown licence is never presented as cleared)
  question        the line recording whether the Espressif question was asked (and
                  answered: `asked D, replied D`) is missing or malformed

Matching is by exact component name and exact version, case sensitive, so
espressif/esp-sr never satisfies espressif/esp-sr-models and a version bump in the lock
makes the old row unused and the new one missing. Row order does not matter.

The table header is
  | component | version | licence | source of the statement | redistribution status |
Names and versions may be wrapped in backticks. A row for something that is not in
dependencies.lock (a submodule, a model, a bundled asset, a build tool) carries
`VERSION [not-in-lock: REASON]` in the version cell.

Standard library only. Usage: check_licenses.py [--lock FILE] [--licenses FILE]
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HEADER = ("component", "version", "licence", "source of the statement", "redistribution status")
_DATE = r"\d{4}-\d{2}-\d{2}"
# Three forms: `not asked as of D`, `asked D`, `asked D, replied D`. A reply date never
# stands without the asked date it answers.
QUESTION_RE = re.compile(
    r"^Espressif question status: (?:not asked as of %s|asked %s(?:, replied %s)?)\s*$"
    % (_DATE, _DATE, _DATE), re.MULTILINE)
REPLIED_RE = re.compile(
    r"^Espressif question status: asked %s, replied %s\s*$" % (_DATE, _DATE), re.MULTILINE)
NOT_IN_LOCK_RE = re.compile(r"^(?P<version>.*?)\s*\[not-in-lock:\s*(?P<reason>.*?)\s*\]\s*$")
# Words that stand for "we do not know" and must therefore be written UNKNOWN.
PLACEHOLDER_RE = re.compile(
    r"(?<![A-Za-z])(?:unknown|tbd|todo|n/a|noassertion|unconfirmed|unclear|none)(?![A-Za-z])|\?",
    re.IGNORECASE)


def violation(file, line, rule, message):
    return "%s:%s: [%s] %s" % (file, line, rule, message)


# --------------------------------------------------------------------- lock

def parse_lock(path):
    """Return ({name: version}, errors). Reads only the top-level `dependencies:`
    mapping: names at two spaces of indentation, `version:` at four."""
    errors = []
    try:
        text = Path(path).read_text()
    except OSError as err:
        return {}, [violation(path, 0, "lock-missing", "cannot read the lock: %s" % err.strerror)]
    lines = text.splitlines()
    try:
        start = lines.index("dependencies:")
    except ValueError:
        return {}, [violation(path, 0, "lock-missing", "no top-level `dependencies:` mapping")]
    entries = {}
    versions = {}
    current = None
    for offset, line in enumerate(lines[start + 1:], start + 2):
        if line and not line.startswith(" "):
            break  # next top-level key
        name = re.match(r"^  (\S.*?):\s*$", line)
        if name:
            current = name.group(1).strip("'\"")
            if current in entries:
                errors.append(violation(path, offset, "lock-entry", "duplicate lock entry %s" % current))
            entries[current] = offset
            continue
        version = re.match(r"^    version:\s*(.+?)\s*$", line)
        if version and current is not None and current not in versions:
            versions[current] = version.group(1).strip("'\"")
    if not entries:
        errors.append(violation(path, 0, "lock-missing", "the `dependencies:` mapping is empty"))
    for name, offset in entries.items():
        if not versions.get(name):
            errors.append(violation(path, offset, "lock-entry", "%s has no version" % name))
    return versions, errors


# ------------------------------------------------------------------- table

def split_row(line):
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    return cells


def unwrap(cell):
    return cell.strip().strip("`").strip()


def parse_licenses(path):
    """Return (rows, text, errors); a row is a dict with its line number."""
    errors = []
    try:
        text = Path(path).read_text()
    except OSError as err:
        return [], "", [violation(path, 0, "table-missing", "cannot read: %s" % err.strerror)]
    rows = []
    in_table = False
    seen_header = False
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped.startswith("|"):
            in_table = False
            continue
        cells = split_row(stripped)
        if tuple(cell.lower() for cell in cells) == HEADER:
            in_table = True
            seen_header = True
            continue
        if not in_table:
            continue
        if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue  # the |---|---| separator
        if len(cells) != len(HEADER):
            errors.append(violation(path, number, "row-shape",
                                    "%d cells, expected %d" % (len(cells), len(HEADER))))
            continue
        rows.append(dict(zip(("component", "version", "licence", "source", "status"), cells), line=number))
    if not seen_header:
        errors.append(violation(path, 0, "table-missing",
                                "no table with the header | %s |" % " | ".join(HEADER)))
    return rows, text, errors


def check(lock_path, licenses_path):
    versions, errors = parse_lock(lock_path)
    if any("[lock-missing]" in error for error in errors):
        return errors, 0, 0  # without a lock every row would also be reported as unused
    rows, text, row_errors = parse_licenses(licenses_path)
    errors += row_errors
    name = str(licenses_path)

    if text and not QUESTION_RE.search(text):
        errors.append(violation(
            name, 0, "question",
            "missing line `Espressif question status: not asked as of YYYY-MM-DD` "
            "(or `asked YYYY-MM-DD`, or `asked YYYY-MM-DD, replied YYYY-MM-DD`)"))

    seen = {}
    matched = set()
    for row in rows:
        line = row["line"]
        blanks = [key for key in ("component", "version", "licence", "source", "status") if not row[key]]
        if blanks:
            errors.append(violation(name, line, "blank-cell", "empty: %s" % ", ".join(blanks)))
            continue
        component = unwrap(row["component"])
        version_cell = unwrap(row["version"])
        marker = NOT_IN_LOCK_RE.match(version_cell)
        not_in_lock = marker is not None
        if marker:
            version = unwrap(marker.group("version"))
            if not marker.group("reason") or not version:
                errors.append(violation(
                    name, line, "not-in-lock",
                    "%s: the marker needs a version (or -) and a reason" % component))
                continue
        else:
            version = version_cell

        key = (component, version)
        if key in seen:
            errors.append(violation(
                name, line, "duplicate-row",
                "%s %s already has a row on line %d" % (component, version, seen[key])))
        else:
            seen[key] = line

        licence = row["licence"]
        if not licence.startswith("UNKNOWN") and PLACEHOLDER_RE.search(licence):
            errors.append(violation(
                name, line, "unknown-licence",
                "%s: the licence cell is a placeholder; write UNKNOWN and say why" % component))
        if licence.startswith("UNKNOWN") and not row["status"].startswith("UNKNOWN"):
            errors.append(violation(
                name, line, "unknown-status",
                "%s: licence is UNKNOWN, so the redistribution status must start with UNKNOWN" % component))

        in_lock = versions.get(component) == version
        if not_in_lock:
            if in_lock:
                errors.append(violation(
                    name, line, "not-in-lock",
                    "%s %s is in dependencies.lock; remove the marker" % (component, version)))
            continue
        if in_lock:
            matched.add(component)
        else:
            errors.append(violation(
                name, line, "unused-row",
                "%s %s matches nothing in dependencies.lock (mark it [not-in-lock: reason] "
                "if it is meant to stay)" % (component, version)))

    for component, version in sorted(versions.items()):
        if component not in matched:
            errors.append(violation(
                name, 0, "missing-row", "%s %s is in dependencies.lock but has no row" % (component, version)))
    return errors, len(versions), len(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="check_licenses.py", description=__doc__.split("\n")[0])
    parser.add_argument("--lock", default=str(ROOT / "dependencies.lock"))
    parser.add_argument("--licenses", default=str(ROOT / "LICENSES.md"))
    args = parser.parse_args(argv)
    errors, locked, rows = check(args.lock, args.licenses)
    for error in errors:
        print("VIOLATION " + error)
    if errors:
        print("check_licenses: FAILED (%d violation%s)" % (len(errors), "" if len(errors) == 1 else "s"),
              file=sys.stderr)
        return 1
    print("check_licenses: OK (%d locked components, %d rows)" % (locked, rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
