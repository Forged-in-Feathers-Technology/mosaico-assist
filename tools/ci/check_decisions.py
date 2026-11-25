#!/usr/bin/env python3
"""Decision record and index checker (D-12, D-16, FND-04, FND-06).

Every spike ends in spikes/<id>/DECISION.md with a machine-checked front matter,
and spikes/DECISIONS.md indexes them. This script fails (exit 1, one
`file: [rule] message` line per problem) when a record cannot back a go/no-go
decision:

  required       a required key is missing or empty, or an unknown key is present
  placeholder    a value is still a template placeholder such as <GO | NO-GO>
  status         status is not GO, NO-GO or GO-WITH-FALLBACK
  fallback       status is not GO and no fallback is named (D-16: a NO-GO needs a
                 named fallback unless blocking names a boot failure or lost Vibe Mode)
  blocking       blocking is not none, boot-failure or vibe-mode-lost, or is set on a
                 record whose status is not NO-GO
  phase-stop     reported for every NO-GO record with blocking other than none (D-16)
  numbers        the numbers map is empty, a value is not a number, a key lacks a unit
                 suffix (_ms, _pct, _bytes, _count, _kb ...), or a key looks like a
                 vendor-published or estimated figure (those belong in reference_only)
  evidence       the list is empty, or a path is missing, not a file, outside the
                 repository, untracked by git, or fails `scrub.py --check`
  index          DECISIONS.md rows are missing, duplicated, unsorted, or disagree
                 with the records; a spike directory is not indexed
  pending        a row is still pending (strict mode only; --allow-pending permits it)

Exit codes: 0 clean, 1 problems, 2 the spikes directory is missing.

  check_decisions.py [--spikes DIR] [--allow-pending] [--write-index]

--write-index rewrites every row of spikes/DECISIONS.md from the records, sorted by
spike id, then checks as usual. Standard library only (plus scrub.py next to it).
"""
import argparse
import datetime
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scrub  # noqa: E402

STATUSES = ("GO", "NO-GO", "GO-WITH-FALLBACK")
BLOCKING = ("none", "boot-failure", "vibe-mode-lost")
REQUIRED_KEYS = ("spike", "requirement", "status", "decided", "reason", "fallback", "blocking",
                 "affects_phases", "versions", "numbers", "evidence", "what_would_change_this")
OPTIONAL_KEYS = ("reference_only",)
UNITS = ("ms", "us", "ns", "s", "min", "h", "pct", "bytes", "kb", "mb", "count", "hz", "khz", "mhz",
         "db", "mv", "ma", "mw", "mah", "c", "lines", "runs", "mbps", "kbps", "per_hour", "per_min")
NOT_MEASURED_PREFIXES = ("vendor", "datasheet", "published", "spec", "reference", "estimated", "est",
                         "expected", "claimed", "docs", "advertised", "nominal", "typical")
PLANNED = ("01-resolver", "02-ui-stack", "03-ha-payloads", "04-mcp", "05-wyoming", "06-wakeword",
           "07-web-flasher", "baseline")
SPIKE_DIR_RE = re.compile(r"^(?:\d\d-[a-z0-9][a-z0-9-]*|baseline)$")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
NO_FALLBACK = ("", "none", "n/a", "na", "-", "tbd", "todo")
MAX_BODY_LINES = 100
MAX_REASON = 160
INDEX_HEADER = ("spike", "status", "fallback", "reason")
PENDING_REASON = "not yet decided"

DEFAULT_PREFACE = """# Spike decisions

One decision record per spike, and this index. Phase 1 uses it to decide what Phase 2
builds on (D-12, D-16). `python3 tools/ci/check_decisions.py` checks it.

## Layout rules

- Each spike lives in `spikes/<id>/` (`01-resolver` ... `07-web-flasher`, `baseline`) as a
  standalone app or host script. Spikes are kept after they conclude, and the product build
  never includes them (D-12).
- One record per spike: `spikes/<id>/DECISION.md`, front matter in the form of
  `spikes/_decision_template.md`. `status` is GO, NO-GO or GO-WITH-FALLBACK; anything but GO
  names a fallback. A NO-GO whose `blocking` is `boot-failure` or `vibe-mode-lost` stops the
  phase (D-16).
- `numbers` holds measured values from this board and this Home Assistant, with the unit in
  the key (`boot_time_ms`, `int_free_bytes`). Vendor-published or estimated figures go under
  `reference_only` and never inside `numbers`.
- Evidence is tracked and scrubbed: run every capture through `tools/ci/scrub.py` before it
  is written, then `scrub.py --check FILE`. `.planning/` and `.local/` are not evidence.
- The index rows below are sorted by spike id. A spike plan never edits this file: a row says
  `pending` until `python3 tools/ci/check_decisions.py --write-index` regenerates every row
  from the records at the end of the phase. Do not put a pipe character in a reason.
- `--allow-pending` accepts pending rows while spikes are still running; the strict check
  (no flag) is the phase gate and fails while any row is pending.

## Index

"""

GIT_ENV = dict(os.environ, GIT_OPTIONAL_LOCKS="0")


def problem(label, rule, message):
    return "%s: [%s] %s" % (label, rule, message)


# --------------------------------------------------------------- front matter

def _strip_comment(line):
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
    return line.rstrip()


def _scalar(token):
    token = token.strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
        return token[1:-1]
    if re.fullmatch(r"-?\d+", token):
        return int(token)
    if re.fullmatch(r"-?\d+\.\d+(?:[eE][+-]?\d+)?|-?\d+[eE][+-]?\d+", token):
        return float(token)
    if token in ("true", "false"):
        return token == "true"
    return token


def _split_top(text):
    parts, depth, quote, current = [], 0, None, ""
    for ch in text:
        if quote:
            current += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            current += ch
        elif ch in "[{":
            depth += 1
            current += ch
        elif ch in "]}":
            depth -= 1
            current += ch
        elif ch == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        parts.append(current)
    return parts


def _flow(text):
    text = text.strip()
    if text.startswith("["):
        if not text.endswith("]"):
            raise ValueError("unterminated list")
        return [_flow(p) for p in _split_top(text[1:-1])]
    if text.startswith("{"):
        if not text.endswith("}"):
            raise ValueError("unterminated map")
        out = {}
        for part in _split_top(text[1:-1]):
            key, sep, value = part.partition(":")
            if not sep:
                raise ValueError("map entry without a colon: %r" % part.strip())
            key = key.strip().strip("\"'")
            if key in out:
                raise ValueError("duplicate key %r" % key)
            out[key] = _flow(value)
        return out
    return _scalar(text)


def _block(lines):
    """Indented block under a key: a list of `- item`, a map of `k: v`, or text."""
    items = [l.strip() for l in lines if l.strip()]
    if not items:
        return None
    if all(i.startswith("- ") or i == "-" for i in items):
        return [_flow(i[1:].strip()) for i in items]
    if all(re.match(r"^[^\s:][^:]*:(\s|$)", i) for i in items):
        out = {}
        for item in items:
            key, _, value = item.partition(":")
            key = key.strip().strip("\"'")
            if key in out:
                raise ValueError("duplicate key %r" % key)
            out[key] = _flow(value) if value.strip() else ""
        return out
    raise ValueError("indented lines are neither a list nor a map")


def parse_record(text):
    """Return (meta, body, errors). meta maps key to a str, int, float, list or dict."""
    errors = []
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text, ["front matter must start with a --- line"]
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return {}, text, ["front matter has no closing --- line"]
    front, body = lines[1:end], "\n".join(lines[end + 1:]).strip("\n")
    meta, key, buffer, folded = {}, None, [], None

    def flush():
        nonlocal key, buffer, folded
        if key is None:
            return
        try:
            if folded:
                meta[key] = " ".join(l.strip() for l in buffer if l.strip())
            else:
                meta[key] = _block(buffer)
        except ValueError as err:
            errors.append("%s: %s" % (key, err))
            meta[key] = None
        key, buffer, folded = None, [], None

    for number, raw in enumerate(front, 2):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in " \t":
            if key is None:
                errors.append("line %d: indented text outside a key" % number)
            else:
                buffer.append(_strip_comment(raw) if not folded else raw)
            continue
        flush()
        match = re.match(r"^([A-Za-z_][\w-]*):(?:\s+(.*)|\s*)$", raw)
        if not match:
            errors.append("line %d: not a `key: value` line" % number)
            continue
        name, value = match.group(1), _strip_comment(match.group(2) or "")
        if name in meta:
            errors.append("line %d: duplicate key %s" % (number, name))
            continue
        if value in ("|", ">"):
            key, buffer, folded = name, [], True
        elif value == "":
            key, buffer, folded = name, [], False
            meta[name] = None
        else:
            try:
                meta[name] = _flow(value)
            except ValueError as err:
                errors.append("line %d: %s: %s" % (number, name, err))
                meta[name] = None
    flush()
    return meta, body, errors


# --------------------------------------------------------------- one record

class Context:
    """Where a record lives and how evidence is resolved."""

    def __init__(self, repo_root, record_dir, tracked, scrub_check=None):
        self.repo_root = Path(repo_root)
        self.record_dir = Path(record_dir)
        self.tracked = tracked          # set of repo-relative posix paths, or None if git failed
        self.scrub_check = scrub_check  # callable(path) -> list of (line, rule, detail)


def _placeholder(value):
    return isinstance(value, str) and (
        re.fullmatch(r"<[^<>]*>", value.strip()) is not None or value.strip().upper() in ("TODO", "TBD", "FIXME"))


def _walk_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from _walk_strings(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _walk_strings(v)


def _empty(value):
    return value is None or value == "" or value == [] or value == {}


def _named(value):
    return isinstance(value, str) and value.strip().lower() not in NO_FALLBACK


def _evidence_problem(entry, ctx):
    """Return an error string for one evidence entry, or None when it is acceptable."""
    if not isinstance(entry, str) or not entry.strip():
        return "entry is not a path"
    rel = entry.strip()
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel) or "\\" in rel:
        return "%s: must be a relative path with forward slashes" % rel
    if ".." in rel.split("/"):
        return "%s: must not contain .." % rel
    cleaned = rel[2:] if rel.startswith("./") else rel
    if cleaned.startswith((".planning/", ".local/")):
        return "%s: .planning/ and .local/ are not tracked evidence (D-11, D-12)" % rel
    chosen = None
    for base in (ctx.record_dir, ctx.repo_root):
        candidate = base / cleaned
        if candidate.exists():
            chosen = candidate
            break
    if chosen is None:
        return "%s: does not exist (looked beside the record and at the repository root)" % rel
    root = ctx.repo_root.resolve()
    real = chosen.resolve()
    try:
        repo_rel = real.relative_to(root).as_posix()
    except ValueError:
        return "%s: resolves outside the repository" % rel
    if not real.is_file():
        return "%s: is not a file" % rel
    if ctx.tracked is None:
        return "%s: cannot tell whether it is tracked (git failed)" % rel
    if repo_rel not in ctx.tracked:
        return "%s: not tracked by git (git add it, evidence must be committed)" % rel
    if real.suffix.lower() in IMAGE_SUFFIXES or ctx.scrub_check is None:
        return None
    try:
        findings = ctx.scrub_check(real)
    except OSError as err:
        return "%s: cannot read for scrub check: %s" % (rel, err)
    if findings:
        line, rule, _ = findings[0]
        return "%s: fails scrub.py --check (%d finding%s, first at line %d, rule %s)" % (
            rel, len(findings), "" if len(findings) == 1 else "s", line, rule)
    return None


def status_of(meta):
    return meta.get("status") if isinstance(meta.get("status"), str) else None


def check_record(meta, body, dirname, ctx, label=None):
    """All problems with one parsed record. `dirname` is the spike directory name."""
    label = label or "spikes/%s/DECISION.md" % dirname
    out = []
    P = lambda rule, msg: out.append(problem(label, rule, msg))  # noqa: E731

    for key in REQUIRED_KEYS:
        if key == "fallback" and status_of(meta) == "GO":
            continue  # a GO record may leave the fallback out; the status rules below decide the rest
        if key not in meta:
            P("required", "missing key %s" % key)
        elif key != "fallback" and _empty(meta[key]):
            P("required", "%s is empty" % key)
    for key in meta:
        if key not in REQUIRED_KEYS and key not in OPTIONAL_KEYS:
            P("required", "unknown key %s (typo? allowed: %s)" % (key, ", ".join(REQUIRED_KEYS + OPTIONAL_KEYS)))
    for key, value in meta.items():
        for text in _walk_strings(value):
            if _placeholder(text):
                P("placeholder", "%s still holds a placeholder %s" % (key, text.strip()))
                break

    spike = meta.get("spike")
    if isinstance(spike, str) and spike != dirname:
        P("spike", "spike is %r but the directory is %r" % (spike, dirname))

    status = meta.get("status")
    if status is not None and status not in STATUSES and not _placeholder(status):
        P("status", "status %r is not one of %s" % (status, ", ".join(STATUSES)))

    decided = meta.get("decided")
    if isinstance(decided, str) and not _placeholder(decided):
        try:
            datetime.date.fromisoformat(decided)
        except ValueError:
            P("decided", "decided %r is not a YYYY-MM-DD date" % decided)
    elif decided is not None and not isinstance(decided, str):
        P("decided", "decided %r is not a YYYY-MM-DD date" % (decided,))

    blocking = meta.get("blocking")
    fallback = meta.get("fallback")
    if blocking is not None and blocking not in BLOCKING and not _placeholder(blocking):
        P("blocking", "blocking %r is not one of %s" % (blocking, ", ".join(BLOCKING)))
    stopping = blocking in BLOCKING[1:]
    if stopping and status != "NO-GO":
        P("blocking", "blocking %s needs status NO-GO, not %s (D-16)" % (blocking, status))
    if stopping and status == "NO-GO":
        P("phase-stop", "%s recorded: Phase 2 must not start until it is resolved (D-16)" % blocking)
    if status == "GO-WITH-FALLBACK" and not _named(fallback):
        P("fallback", "GO-WITH-FALLBACK needs a named fallback")
    elif status == "NO-GO" and not stopping and not _named(fallback):
        P("fallback", "NO-GO without a named fallback is rejected unless blocking is boot-failure or "
                      "vibe-mode-lost (D-16)")

    phases = meta.get("affects_phases")
    if phases is not None and phases != "":
        if not isinstance(phases, list) or not phases or not all(
                isinstance(p, int) and not isinstance(p, bool) for p in phases):
            if not any(_placeholder(t) for t in _walk_strings(phases)):
                P("affects_phases", "affects_phases must be a non-empty list of phase numbers")

    versions = meta.get("versions")
    if versions is not None and not _empty(versions):
        if not isinstance(versions, dict):
            P("versions", "versions must be a map such as {idf: <sha>, ha: <version>}")
        else:
            for name, value in versions.items():
                if _empty(value if value != 0 else "0"):
                    P("versions", "version %s is empty" % name)

    numbers = meta.get("numbers")
    if numbers is not None and not _empty(numbers):
        if not isinstance(numbers, dict):
            P("numbers", "numbers must be a map of measured values with units in the keys")
        else:
            for name, value in numbers.items():
                if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or not any(
                        name.endswith("_" + unit) for unit in UNITS):
                    P("numbers", "key %s has no unit suffix (%s)" % (name, ", ".join("_" + u for u in UNITS[:8]) + " ..."))
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    P("numbers", "%s must be a number, got %r (strings belong in versions)" % (name, value))
                first = name.split("_", 1)[0]
                if first in NOT_MEASURED_PREFIXES:
                    P("numbers", "%s looks like a published or estimated figure; put it under reference_only, "
                                 "numbers hold only what was measured here" % name)
            reference = meta.get("reference_only")
            if isinstance(reference, dict):
                for name in numbers:
                    if name in reference:
                        P("numbers", "%s appears in both numbers and reference_only" % name)
    reference = meta.get("reference_only")
    if reference is not None and reference != "" and not isinstance(reference, dict):
        P("reference_only", "reference_only must be a map of published figures")

    evidence = meta.get("evidence")
    if evidence is not None and not _empty(evidence):
        if not isinstance(evidence, list):
            P("evidence", "evidence must be a list of tracked, scrubbed paths")
        else:
            for entry in evidence:
                err = _evidence_problem(entry, ctx)
                if err:
                    P("evidence", err)

    reason = meta.get("reason")
    if isinstance(reason, str) and not _placeholder(reason):
        if "|" in reason or "\n" in reason:
            P("reason", "reason must be one line without a pipe character")
        if len(reason) > MAX_REASON:
            P("reason", "reason is %d characters, keep it under %d" % (len(reason), MAX_REASON))

    if not body.strip():
        P("body", "the body is empty: say what was measured, how, the result and the decision")
    elif len(body.splitlines()) > MAX_BODY_LINES:
        P("body", "the body is %d lines; one screen is at most %d" % (len(body.splitlines()), MAX_BODY_LINES))
    return out


# --------------------------------------------------------------------- index

def parse_index(text):
    """Return (preface_end_line, rows, errors, table_end_line).

    rows are (line number, [spike, status, fallback, reason]). Lines are 0-based for the
    two positions and 1-based inside rows."""
    lines = text.split("\n")
    header = next((i for i, l in enumerate(lines)
                   if re.match(r"^\|\s*spike\s*\|\s*status\s*\|\s*fallback\s*\|\s*reason\s*\|\s*$", l, re.I)), None)
    if header is None:
        return None, [], ["no index table: expected a header row | spike | status | fallback | reason |"], None
    errors = []
    if header + 1 >= len(lines) or not re.match(r"^\|[\s:|-]+\|\s*$", lines[header + 1]):
        errors.append("line %d: the header must be followed by a separator row" % (header + 1))
    rows, i = [], header + 2
    while i < len(lines) and lines[i].startswith("|"):
        cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
        if len(cells) != 4:
            errors.append("line %d: row has %d cells, expected 4 (a reason must not contain |)" % (i + 1, len(cells)))
        else:
            rows.append((i + 1, cells))
        i += 1
    return header, rows, errors, i


def _norm_fallback(value):
    value = (value or "").strip() if isinstance(value, str) else ""
    return "none" if value.lower() in NO_FALLBACK else value


def check_index(rows, records, spike_dirs, allow_pending, label="spikes/DECISIONS.md"):
    """Problems between index rows, parsed records and the spike directories.

    rows: (line, [spike, status, fallback, reason]); records: spike dir -> parsed meta
    (only for dirs that have a DECISION.md); spike_dirs: all spike directory names."""
    out = []
    P = lambda line, rule, msg: out.append("%s:%d: [%s] %s" % (label, line, rule, msg))  # noqa: E731
    seen = {}
    for line, (spike, status, fallback, reason) in rows:
        if spike in seen:
            P(line, "index", "duplicate row for %s (first at line %d)" % (spike, seen[spike]))
        seen.setdefault(spike, line)
        if status != "pending" and status not in STATUSES:
            P(line, "index", "%s: status %r is not GO, NO-GO, GO-WITH-FALLBACK or pending" % (spike, status))
        if not SPIKE_DIR_RE.match(spike):
            P(line, "index", "%r is not a spike id (NN-slug or baseline)" % spike)
        if status == "pending":
            if not allow_pending:
                P(line, "pending", "%s is still pending (strict mode)" % spike)
            continue
        meta = records.get(spike)
        if meta is None:
            P(line, "index", "%s is %s but spikes/%s/DECISION.md does not exist" % (spike, status, spike))
            continue
        if meta.get("status") != status:
            P(line, "index", "%s: row status %s but the record says %s" % (spike, status, meta.get("status")))
        if _norm_fallback(meta.get("fallback")) != _norm_fallback(fallback):
            P(line, "index", "%s: row fallback %r but the record says %r" % (
                spike, fallback, _norm_fallback(meta.get("fallback"))))
        if (meta.get("reason") or "").strip() != reason:
            P(line, "index", "%s: row reason differs from the record's reason" % spike)
    ids = [cells[0] for _, cells in rows]
    if ids != sorted(ids):
        first = next(i for i, (a, b) in enumerate(zip(ids, sorted(ids))) if a != b)
        P(rows[first][0], "index", "rows are not sorted by spike id (expected %s here)" % sorted(ids)[first])
    for name in sorted(spike_dirs):
        if name not in seen:
            out.append("%s: [index] spike directory %s has no row" % (label, name))
    return out


def render_rows(spike_ids, records):
    """Index rows for `spike_ids`, from valid records, pending otherwise."""
    rows = []
    for spike in sorted(spike_ids):
        meta = records.get(spike)
        ok = (meta and meta.get("status") in STATUSES and isinstance(meta.get("reason"), str)
              and meta["reason"].strip())
        if ok:
            reason = re.sub(r"\s+", " ", meta["reason"].replace("|", "/")).strip()
            rows.append("| %s | %s | %s | %s |" % (spike, meta["status"], _norm_fallback(meta.get("fallback")), reason))
        else:
            rows.append("| %s | pending | none | %s |" % (spike, PENDING_REASON))
    return rows


def render_index(existing, spike_ids, records):
    """Whole DECISIONS.md text with every row regenerated; the preface is kept."""
    table = ["| spike | status | fallback | reason |", "| --- | --- | --- | --- |"] + render_rows(spike_ids, records)
    if existing:
        header, _, _, end = parse_index(existing)
        if header is not None:
            lines = existing.split("\n")
            return "\n".join(lines[:header] + table + lines[end:])
    return DEFAULT_PREFACE + "\n".join(table) + "\n"


# ----------------------------------------------------------------------- git

def git_lines(repo, *args):
    result = subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, env=GIT_ENV)
    if result.returncode != 0:
        return None
    return result.stdout


def repo_root_for(path):
    out = git_lines(path, "rev-parse", "--show-toplevel")
    return Path(out.decode().strip()) if out else None


def tracked_files(repo_root):
    out = git_lines(repo_root, "ls-files", "-z")
    if out is None:
        return None
    return {p for p in out.decode("utf-8", "replace").split("\0") if p}


def write_text_atomic(path, text):
    scrub.write_atomic(path, [text])


# ---------------------------------------------------------------------- main

def scan_spike_dirs(spikes):
    return sorted(c.name for c in Path(spikes).iterdir()
                  if c.is_dir() and not c.name.startswith("_") and SPIKE_DIR_RE.match(c.name))


def run(spikes, allow_pending=False, write_index=False, scrub_check=scrub.check_file):
    """Return (problems, summary). Raises FileNotFoundError when `spikes` is missing."""
    spikes = Path(spikes)
    if not spikes.is_dir():
        raise FileNotFoundError(str(spikes))
    root = repo_root_for(spikes) or spikes.parent
    tracked = tracked_files(root)
    try:
        prefix = spikes.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        prefix = spikes.name
    dirs = scan_spike_dirs(spikes)
    problems, records = [], {}
    if tracked is None:
        problems.append(problem(prefix, "git", "cannot list tracked files; evidence cannot be verified"))

    for name in dirs:
        path = spikes / name / "DECISION.md"
        if not path.is_file():
            continue
        label = "%s/%s/DECISION.md" % (prefix, name)
        meta, body, errors = parse_record(path.read_text(encoding="utf-8", errors="replace"))
        for err in errors:
            problems.append(problem(label, "format", err))
        records[name] = meta
        ctx = Context(root, path.parent, tracked, scrub_check)
        problems += check_record(meta, body, name, ctx, label)
        if scrub_check is not None:
            try:
                for line, rule, _ in scrub_check(path):
                    problems.append(problem(label, "scrub", "line %d matches the %s rule; run the text through "
                                                            "scrub.py" % (line, rule)))
            except OSError as err:
                problems.append(problem(label, "scrub", "cannot read: %s" % err))

    index_path = spikes / "DECISIONS.md"
    label = "%s/DECISIONS.md" % prefix
    existing = index_path.read_text(encoding="utf-8") if index_path.is_file() else None
    if write_index:
        ids = sorted(set(PLANNED) | set(dirs))
        write_text_atomic(index_path, render_index(existing, ids, records))
        existing = index_path.read_text(encoding="utf-8")
    if existing is None:
        problems.append(problem(label, "index", "missing; create it with --write-index"))
        rows = []
    else:
        header, rows, errors, _ = parse_index(existing)
        for err in errors:
            problems.append(problem(label, "index", err))
        if header is not None:
            problems += check_index(rows, records, dirs, allow_pending, label)
    pending = sum(1 for _, cells in rows if cells[1] == "pending")
    summary = "%d record%s, %d pending" % (len(records), "" if len(records) == 1 else "s", pending)
    return problems, summary


def default_spikes_dir():
    return HERE.parent.parent / "spikes"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="check_decisions.py", description="Check spike decision records and index.")
    parser.add_argument("--spikes", default=str(default_spikes_dir()), help="spikes directory (default: this repository's)")
    parser.add_argument("--allow-pending", action="store_true", help="accept index rows that are still pending")
    parser.add_argument("--write-index", action="store_true", help="regenerate every row of DECISIONS.md from the records")
    args = parser.parse_args(argv)
    try:
        problems, summary = run(args.spikes, args.allow_pending, args.write_index)
    except FileNotFoundError as err:
        print("check_decisions: spikes directory not found: %s" % err, file=sys.stderr)
        return 2
    for line in problems:
        print(line)
    if problems:
        return 1
    print("check_decisions: OK (%s)" % summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
