#!/usr/bin/env python3
"""Scorer for the wake-word bench (spike S6, D-02, D-04): no human tallying, no benefit of the doubt.

    score.py [--cpu MODEL=LOG ...] [--model-size MODEL=BYTES ...] [--json-out FILE] WAKE_LOG PROMPT_LOG
    score.py stamp < raw-device-log > WAKE_LOG        # adds the host receive time to each line

Inputs
  WAKE_LOG    device log, every line stamped by `score.py stamp` as `[<epoch ms>] <line>`. The lines
              that count are `WAKE t_ms=.. model=.. idx=.. frame_ms=..` (one per wake event) and
              `SPIKE_CPU window_ms=.. detect_us_avg=.. frames=..` (every 10 s while the app runs).
  PROMPT_LOG  the JSON lines of bench_prompts.py (one or more sessions, concatenated).
  --cpu       a device log of a single-model run; repeatable, the highest average of a model's logs
              is its CPU figure (quiet and steady-audio runs). Percent of one core =
              average detect time per frame / 32 ms.

A wake is matched to a prompt when the model is the prompt's model and the wake falls 200 ms to
4000 ms after the cue. A wake outside every cue window is a false accept for its model; the ones
inside the TV window decide D-02, the others are reported. A wake of the other model inside a cue
window is reported apart and is not a false accept.

The bar (D-02), per model: at least 8 of 10 at 1 m, at least 6 of 10 at 3 m, at most 2 false
accepts in a TV window of at least 60 minutes with the device alive throughout, CPU strictly under
35 percent. Result per model: GO, NO-GO or INCOMPLETE. A criterion that cannot be judged (missing
prompts, a short or unobserved window, no CPU table, a gap in the device log) makes the model
INCOMPLETE, never GO; a criterion that fails with the evidence there, or that no further data
could rescue, makes it NO-GO. Overall: both NO-GO is NO-GO; any INCOMPLETE is INCOMPLETE; else GO.

Input that cannot be a measurement is refused with exit 2 and a reason, never scored: an empty log,
a prompt log without prompts, a device log without WAKE lines, lines that do not parse, a dry-run
prompt log, a device clock that does not match the stamps, duplicated or reordered lines, cues
closer together than their windows, a cue inside the TV window, unknown models or phrases.

Exit codes: 0 overall GO, 1 NO-GO, 2 input refused, 3 INCOMPLETE, 64 usage.
Standard library only; it reads two logs and writes nothing unless --json-out is given.
"""
import argparse
import bisect
import json
import os
import re
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench_prompts as bp  # noqa: E402

MODELS = bp.MODELS
DISTANCES_M = bp.DISTANCES_M
PER_CELL = bp.PER_CELL

WINDOW_MIN_MS = 200            # a wake sooner than this after the cue is not an answer to it
WINDOW_MAX_MS = 4000
MIN_PROMPT_GAP_MS = 4000       # cues closer than this would share one wake window
NEED_HITS = {1: 8, 3: 6}
MAX_FALSE_ACCEPTS = 2
TV_MIN_MS = 60 * 60 * 1000
CPU_LIMIT_PCT = 35             # strictly under
FRAME_PERIOD_US = 32000
MAX_LIVE_GAP_MS = 30000        # the app prints SPIKE_CPU every 10 s; a longer silence is a gap
MAX_OFFSET_SPREAD_MS = 1000    # stamp minus device clock must stay put within one boot
MIN_CPU_MS = 60000             # less than a minute of windows is not a CPU figure
SANE_EPOCH_MS = (1_600_000_000_000, 4_100_000_000_000)
# Model file sizes read at planning time (plan 01-15, p2 files); 01-16 passes measured ones.
MODEL_SIZE_BYTES = {"wn10_mosaico": 803280, "wn10_hiesp": 523104}
TIE_ORDER = ("3 m hits", "false accepts in the TV window", "CPU", "model size", "wn10_hiesp")

EXIT_GO, EXIT_NOGO, EXIT_REFUSED, EXIT_INCOMPLETE, EXIT_USAGE = 0, 1, 2, 3, 64

STAMP_RE = re.compile(r"^\[(\d{13})\] ?(.*)$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
WAKE_CANDIDATE = re.compile(r"\bWAKE\b(?=\s+[A-Za-z_]+=|\s*$)")
CPU_CANDIDATE = re.compile(r"\bSPIKE_CPU\b")
WAKE_RE = re.compile(r"(?:^|\s)WAKE t_ms=(\d+) model=([A-Za-z0-9_]+) idx=(\d+) frame_ms=(\d+(?:\.\d+)?)\s*$")
CPU_RE = re.compile(r"(?:^|\s)SPIKE_CPU window_ms=(\d+) detect_us_avg=(\d+(?:\.\d+)?) frames=(\d+)\s*$")


class InputError(Exception):
    """The input cannot be a measurement. The message is the reason printed to the user."""


# ---------------------------------------------------------------- reading files

def _read_text(path, what):
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise InputError("cannot read the %s: %s" % (what, exc.strerror or exc))
    text = data.decode("utf-8", errors="replace")
    if not text.strip():
        raise InputError("the %s is empty: nothing was measured, so nothing is scored" % what)
    return text


def _clean(line):
    return ANSI_RE.sub("", line).rstrip("\r\n").rstrip()


def _split_stamp(line):
    match = STAMP_RE.match(line)
    if not match:
        return None, line
    return int(match.group(1)), match.group(2)


# ---------------------------------------------------------------- the device log

def load_wake_log(path):
    """Parse a stamped device log.

    Returns {"wakes": [...], "alive": [...], "segments": n, "cpu_lines": n}. Each wake carries
    model, idx, t_ms (device clock), stamp_ms (host receive time) and time_ms (the time used for
    matching: device clock plus the least-delayed offset of its boot). `alive` holds the host
    time of every line the app printed, which is the evidence that the device was running.
    """
    text = _read_text(path, "device log")
    raw = []          # (line number, stamp, t_ms, model, idx, frame_ms)
    alive = []
    cpu_lines = 0
    last_stamp = None
    for number, line in enumerate(text.splitlines(), 1):
        line = _clean(line)
        stamp, body = _split_stamp(line)
        if stamp is not None:
            if not SANE_EPOCH_MS[0] <= stamp < SANE_EPOCH_MS[1]:
                raise InputError("device log line %d: the time stamp is not a plausible epoch time" % number)
            if last_stamp is not None and stamp < last_stamp:
                raise InputError("device log line %d: stamps go backwards (logs joined out of order, or the "
                                 "host clock stepped); the session cannot be timed" % number)
            last_stamp = stamp
        is_wake = bool(WAKE_CANDIDATE.search(body))
        is_cpu = bool(CPU_CANDIDATE.search(body))
        if not (is_wake or is_cpu):
            continue
        if stamp is None:
            raise InputError("device log line %d: a WAKE or SPIKE_CPU line has no host time stamp; capture "
                             "the log through `score.py stamp`" % number)
        if is_cpu:
            if not CPU_RE.search(body):
                raise InputError("device log line %d: SPIKE_CPU line does not match "
                                 "`SPIKE_CPU window_ms=.. detect_us_avg=.. frames=..`" % number)
            cpu_lines += 1
            alive.append(stamp)
            continue
        match = WAKE_RE.search(body)
        if not match:
            raise InputError("device log line %d: WAKE line does not match "
                             "`WAKE t_ms=.. model=.. idx=.. frame_ms=..`" % number)
        model = match.group(2)
        if model not in MODELS:
            raise InputError("device log line %d: unknown model name in a WAKE line (known: %s)"
                             % (number, ", ".join(MODELS)))
        raw.append((number, stamp, int(match.group(1)), model, int(match.group(3)), Fraction(match.group(4))))
        alive.append(stamp)
    if not raw:
        raise InputError("the device log has no WAKE line although a session was started: a session in which "
                         "nothing woke is not scored as 0 of 10 (microphone, model or capture not working?)")

    by_model, by_idx = {}, {}
    for number, _, _, model, idx, _ in raw:
        if by_model.setdefault(model, idx) != idx or by_idx.setdefault(idx, model) != model:
            raise InputError("device log line %d: model and idx disagree with earlier WAKE lines "
                             "(mislabeled or mixed logs)" % number)

    segments, seen_full, seen_boot = [], set(), set()
    previous = None
    for entry in raw:
        number, stamp, t_ms, model, idx, frame = entry
        full = (stamp, t_ms, model, idx)
        if full in seen_full:
            raise InputError("device log line %d: the same WAKE line appears twice (log joined with itself?)" % number)
        seen_full.add(full)
        if previous is None or t_ms < previous:
            segments.append([])
            seen_boot = set()
        if (t_ms, model) in seen_boot:
            raise InputError("device log line %d: two WAKE lines of one model at one device time" % number)
        seen_boot.add((t_ms, model))
        previous = t_ms
        segments[-1].append(entry)

    wakes = []
    for index, segment in enumerate(segments):
        offsets = [stamp - t_ms for _, stamp, t_ms, _, _, _ in segment]
        if max(offsets) - min(offsets) > MAX_OFFSET_SPREAD_MS:
            raise InputError("device log boot %d: host stamps and the device clock disagree by %d ms across its "
                             "WAKE lines (buffered capture or a clock jump); the wake times cannot be trusted"
                             % (index + 1, max(offsets) - min(offsets)))
        base = min(offsets)
        for _, stamp, t_ms, model, idx, frame in segment:
            wakes.append({"model": model, "idx": idx, "t_ms": t_ms, "stamp_ms": stamp,
                          "time_ms": t_ms + base, "frame_ms": float(frame), "boot": index + 1})
    wakes.sort(key=lambda w: (w["time_ms"], w["model"]))
    alive.sort()
    return {"wakes": wakes, "alive": alive, "segments": len(segments), "cpu_lines": cpu_lines}


def load_cpu_log(path):
    """SPIKE_CPU windows of a single-model run: [(window_ms, detect_us_avg, frames)]."""
    text = _read_text(path, "CPU log")
    windows = []
    for number, line in enumerate(text.splitlines(), 1):
        _, body = _split_stamp(_clean(line))
        if not CPU_CANDIDATE.search(body):
            continue
        match = CPU_RE.search(body)
        if not match:
            raise InputError("CPU log line %d: SPIKE_CPU line does not match "
                             "`SPIKE_CPU window_ms=.. detect_us_avg=.. frames=..`" % number)
        window_ms, detect, frames = int(match.group(1)), Fraction(match.group(2)), int(match.group(3))
        if not 0 < window_ms <= 3_600_000 or frames < 1:
            raise InputError("CPU log line %d: window_ms or frames out of range" % number)
        if frames * FRAME_PERIOD_US > window_ms * 1000 * Fraction(5, 4):
            raise InputError("CPU log line %d: more frames than the window can hold at a 32 ms frame (not a "
                             "measurement of this pipeline)" % number)
        windows.append((window_ms, detect, frames))
    if not windows:
        raise InputError("the CPU log has no SPIKE_CPU line")
    return windows


def cpu_table(windows):
    """Percent of one core per window and overall, exact (Fractions)."""
    per = [Fraction(100) * detect / FRAME_PERIOD_US for _, detect, _ in windows]
    frames = sum(f for _, _, f in windows)
    average = Fraction(100) * sum(detect * f for _, detect, f in windows) / (frames * FRAME_PERIOD_US)
    return {"windows": len(windows), "window_s": sum(w for w, _, _ in windows) // 1000,
            "min_pct": min(per), "avg_pct": average, "max_pct": max(per),
            "enough": sum(w for w, _, _ in windows) >= MIN_CPU_MS}


# ---------------------------------------------------------------- the prompt log

def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _bad_constant(_):
    raise ValueError("not a JSON number")


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _epoch(value, number, what):
    if not _is_int(value) or not SANE_EPOCH_MS[0] <= value < SANE_EPOCH_MS[1]:
        raise InputError("prompt log line %d: %s is not an epoch time in milliseconds" % (number, what))
    return value


KEYS = {
    "header": {"kind", "version", "dry_run", "seed", "models", "phrases", "phrase_text", "distances_m",
               "per_cell", "tv_window_min", "gaps_ms"},
    "cell": {"kind", "t_ms", "model", "distance_m"},
    "prompt": {"kind", "t_ms", "model", "phrase_id", "distance_m", "n"},
    "tv_window": {"kind", "edge", "t_ms"},
    "aborted": {"kind", "t_ms"},
}


def load_prompts(path, allow_dry_run=False):
    """Parse and validate a prompt log. Returns {"sessions": [...], "prompts": [...], "models": [...]}."""
    text = _read_text(path, "prompt log")
    sessions, prompts = [], []
    current = None
    last_prompt = None
    cell_seen = set()
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line, object_pairs_hook=_pairs, parse_constant=_bad_constant)
        except ValueError:
            raise InputError("prompt log line %d: not valid JSON (or a duplicate key)" % number)
        if not isinstance(record, dict) or record.get("kind") not in KEYS:
            raise InputError("prompt log line %d: unknown record kind" % number)
        kind = record["kind"]
        if set(record) != KEYS[kind]:
            raise InputError("prompt log line %d: the %s record has missing or unknown keys" % (number, kind))
        if kind == "header":
            if record["version"] != bp.LOG_VERSION or not isinstance(record["dry_run"], bool):
                raise InputError("prompt log line %d: unsupported header" % number)
            if record["dry_run"] and not allow_dry_run:
                raise InputError("the prompt log is a dry run (--dry-run): it records no one speaking and is "
                                 "never scored")
            models = record["models"]
            if (not isinstance(models, list) or not models or len(set(models)) != len(models)
                    or any(m not in MODELS for m in models)):
                raise InputError("prompt log line %d: models must be a list of known models" % number)
            if record["phrases"] != {m: bp.PHRASE_ID[m] for m in models}:
                raise InputError("prompt log line %d: phrase ids do not match the models" % number)
            if (record["distances_m"] != list(DISTANCES_M) or record["per_cell"] != PER_CELL
                    or record["tv_window_min"] != TV_MIN_MS // 60000):
                raise InputError("prompt log line %d: the header asks for another bar than D-02 "
                                 "(distances, prompts per cell or window length differ)" % number)
            for earlier in sessions:
                if set(earlier["models"]) & set(models):
                    raise InputError("prompt log line %d: a model appears in two sessions" % number)
            current = {"models": list(models), "seed": record["seed"], "tv_start": None, "tv_end": None,
                       "aborted": False, "last_t": None}
            sessions.append(current)
            continue
        if current is None:
            raise InputError("prompt log line %d: a %s record comes before any header" % (number, kind))
        t_ms = _epoch(record["t_ms"], number, "t_ms")
        if current["last_t"] is not None and t_ms < current["last_t"]:
            raise InputError("prompt log line %d: records are not in time order" % number)
        current["last_t"] = t_ms
        if kind == "aborted":
            current["aborted"] = True
        elif kind == "tv_window":
            if record["edge"] not in ("start", "end"):
                raise InputError("prompt log line %d: window edge must be start or end" % number)
            edge = "tv_" + record["edge"]
            if current[edge] is not None:
                raise InputError("prompt log line %d: the TV window %s marker appears twice" % (number, record["edge"]))
            if record["edge"] == "end" and current["tv_start"] is None:
                raise InputError("prompt log line %d: TV window end without a start" % number)
            current[edge] = t_ms
        else:
            model, distance = record["model"], record["distance_m"]
            if model not in current["models"] or not _is_int(distance) or distance not in DISTANCES_M:
                raise InputError("prompt log line %d: model or distance not part of this session" % number)
            if kind == "cell":
                if (model, distance) in cell_seen:
                    raise InputError("prompt log line %d: cell announced twice" % number)
                cell_seen.add((model, distance))
                continue
            n = record["n"]
            if record["phrase_id"] != bp.PHRASE_ID[model]:
                raise InputError("prompt log line %d: the phrase does not belong to the model (mislabeled)" % number)
            if not _is_int(n) or not 1 <= n <= PER_CELL:
                raise InputError("prompt log line %d: prompt number out of range" % number)
            if any(p["model"] == model and p["distance_m"] == distance and p["n"] == n for p in prompts):
                raise InputError("prompt log line %d: prompt %d of the same cell appears twice" % (number, n))
            if last_prompt is not None and t_ms - last_prompt < MIN_PROMPT_GAP_MS:
                raise InputError("prompt log line %d: cues %d ms apart; their wake windows would overlap"
                                 % (number, t_ms - last_prompt))
            last_prompt = t_ms
            prompts.append({"t_ms": t_ms, "model": model, "distance_m": distance, "n": n,
                            "session": len(sessions) - 1})
    if not prompts:
        raise InputError("the prompt log has no prompts: nothing was asked, so nothing is scored")
    for index, session in enumerate(sessions):
        if session["tv_start"] is None:
            continue
        stop = session["tv_end"] if session["tv_end"] is not None else session["last_t"]
        for prompt in prompts:
            if session["tv_start"] <= prompt["t_ms"] <= stop:
                raise InputError("a cue lies inside the TV window of session %d (speaking during the false-accept "
                                 "window)" % (index + 1))
    models = [m for m in MODELS if any(m in s["models"] for s in sessions)]
    return {"sessions": sessions, "prompts": prompts, "models": models}


# ---------------------------------------------------------------- the verdict

def _hits_check(label, hits, seen, need, reliable):
    text = "%d of %d prompts answered, bar %d of %d" % (hits, seen, need, PER_CELL)
    if seen > PER_CELL or hits > seen:
        raise ValueError("impossible hit counts")
    if reliable and hits + (PER_CELL - seen) < need:
        return (label, "fail", text)
    if seen < PER_CELL:
        return (label, "incomplete", text + "; only %d of %d prompts were logged" % (seen, PER_CELL))
    if not reliable:
        return (label, "incomplete", text + "; the device log has a gap during this part")
    return (label, "pass" if hits >= need else "fail", text)


def verdict(*, hits_1m, seen_1m, hits_3m, seen_3m, false_accepts_tv, tv_ms, cpu_pct,
            reliable_1m=True, reliable_3m=True, tv_covered=True, cpu_enough=True, ran=True):
    """Apply D-02 to one model. Returns (state, [(criterion, pass|fail|incomplete, text)]).

    tv_ms is the length of the window (None when it never ended); cpu_pct is None without a table.
    A failure is final only when more data cannot undo it; anything unjudged is INCOMPLETE.
    """
    checks = [_hits_check("1 m", hits_1m, seen_1m, NEED_HITS[1], reliable_1m),
              _hits_check("3 m", hits_3m, seen_3m, NEED_HITS[3], reliable_3m)]
    text = "%d false accepts, bar at most %d" % (false_accepts_tv, MAX_FALSE_ACCEPTS)
    if false_accepts_tv > MAX_FALSE_ACCEPTS:
        checks.append(("TV window", "fail", text))          # more listening cannot remove one
    elif tv_ms is None:
        checks.append(("TV window", "incomplete", text + "; the window has no end marker"))
    elif tv_ms < TV_MIN_MS:
        checks.append(("TV window", "incomplete",
                       text + "; the window lasted %.1f minutes, at least 60 are required" % (tv_ms / 60000)))
    elif not tv_covered:
        checks.append(("TV window", "incomplete", text + "; the device log has a gap inside the window"))
    else:
        checks.append(("TV window", "pass", text))
    if cpu_pct is None:
        checks.append(("CPU", "incomplete", "no CPU table for this model"))
    elif not cpu_enough:
        checks.append(("CPU", "incomplete", "the CPU log covers less than a minute"))
    else:
        checks.append(("CPU", "pass" if cpu_pct < CPU_LIMIT_PCT else "fail",
                       "%.2f percent of one core, bar under %d" % (float(cpu_pct), CPU_LIMIT_PCT)))
    if not ran:
        checks.append(("model ran", "incomplete", "no WAKE line of this model anywhere in the log: not a "
                       "measurement (model not loaded, or not captured?); a person must confirm before NO-GO"))
    states = [status for _, status, _ in checks]
    if not ran:
        return "INCOMPLETE", checks
    if "fail" in states:
        return "NO-GO", checks
    if "incomplete" in states:
        return "INCOMPLETE", checks
    return "GO", checks


def overall(states):
    if all(s == "NO-GO" for s in states):
        return "NO-GO"
    if any(s == "INCOMPLETE" for s in states):
        return "INCOMPLETE"
    return "GO"


def tie_break(results):
    """Winner among models that all pass, in the fixed order. Returns (winner, reason)."""
    def key(name):
        r = results[name]
        return (-r["hits_3m"], r["false_accepts_tv"], round(float(r["cpu_pct"]), 1), r["model_size_bytes"])
    ranked = sorted(results, key=lambda name: key(name) + (0 if name == "wn10_hiesp" else 1,))
    first, second = ranked[0], ranked[1]
    a, b = key(first), key(second)
    for position, label in enumerate(TIE_ORDER[:-1]):
        if a[position] != b[position]:
            return first, "decided by %s (%s: %s, %s: %s)" % (label, first, _show(position, a), second, _show(position, b))
    return first, "all figures equal; wn10_hiesp wins by rule"


def _show(position, key):
    value = key[position]
    if position == 0:
        return "%d hits" % -value
    if position == 1:
        return "%d false accepts" % value
    if position == 2:
        return "%.1f percent" % value
    return "%d bytes" % value


# ---------------------------------------------------------------- scoring

def _max_gap(alive, lo, hi):
    points = [lo] + [a for a in alive if lo <= a <= hi] + [hi]
    return max(b - a for a, b in zip(points, points[1:]))


def score(wake_log, prompt_log, cpu=None, model_sizes=None):
    """Score both models. `cpu` is {model: [windows lists]}; `model_sizes` overrides MODEL_SIZE_BYTES."""
    wakes, alive = wake_log["wakes"], wake_log["alive"]
    prompts = sorted(prompt_log["prompts"], key=lambda p: p["t_ms"])
    sizes = dict(MODEL_SIZE_BYTES)
    sizes.update(model_sizes or {})
    starts = [p["t_ms"] + WINDOW_MIN_MS for p in prompts]

    def owner(wake):
        i = bisect.bisect_right(starts, wake["time_ms"]) - 1
        if i >= 0 and wake["time_ms"] <= prompts[i]["t_ms"] + WINDOW_MAX_MS:
            return prompts[i]
        return None

    placed = [(w, owner(w)) for w in wakes]
    results = {}
    for model in MODELS:
        mine = [p for p in prompts if p["model"] == model]
        out = {"model": model, "phrase_id": bp.PHRASE_ID[model], "model_size_bytes": sizes[model],
               "notes": [], "in_prompt_log": bool(mine)}
        results[model] = out
        if not mine:
            out.update(state="INCOMPLETE", checks=[("prompts", "incomplete", "no prompts for this model in the prompt log")],
                       hits_1m=0, seen_1m=0, hits_3m=0, seen_3m=0, false_accepts_tv=0, cpu_pct=None)
            continue
        session = prompt_log["sessions"][mine[0]["session"]]
        hit_ids = set()
        extra = 0
        for wake, prompt in placed:
            if wake["model"] == model and prompt is not None and prompt["model"] == model:
                key = id(prompt)
                extra += key in hit_ids
                hit_ids.add(key)
        counts, reliable = {}, {}
        for distance in DISTANCES_M:
            cell = [p for p in mine if p["distance_m"] == distance]
            counts[distance] = (sum(id(p) in hit_ids for p in cell), len(cell))
            if cell:
                lo, hi = cell[0]["t_ms"], cell[-1]["t_ms"] + WINDOW_MAX_MS
                reliable[distance] = _max_gap(alive, lo, hi) <= MAX_LIVE_GAP_MS
            else:
                reliable[distance] = True

        tv_start, tv_end = session["tv_start"], session["tv_end"]
        stop = tv_end if tv_end is not None else (max([tv_start] + alive) if tv_start is not None else None)
        fa_tv = fa_outside = 0
        for wake, prompt in placed:
            if wake["model"] != model or prompt is not None:
                continue
            if tv_start is not None and tv_start <= wake["time_ms"] <= stop:
                fa_tv += 1
            else:
                fa_outside += 1
        other_in_mine = sum(1 for wake, prompt in placed
                            if prompt is not None and prompt["model"] == model and wake["model"] != model)
        tv_ms = None if tv_start is None or tv_end is None else tv_end - tv_start
        tv_gap = None if tv_start is None or tv_end is None else _max_gap(alive, tv_start, tv_end)
        tv_covered = tv_gap is not None and tv_gap <= MAX_LIVE_GAP_MS

        tables = [cpu_table(w) for w in (cpu or {}).get(model, [])]
        cpu_pct = max((t["avg_pct"] for t in tables), default=None)
        cpu_enough = all(t["enough"] for t in tables) if tables else True
        ran = any(w["model"] == model for w in wakes)
        state, checks = verdict(
            hits_1m=counts[1][0], seen_1m=counts[1][1], hits_3m=counts[3][0], seen_3m=counts[3][1],
            false_accepts_tv=fa_tv, tv_ms=tv_ms, cpu_pct=cpu_pct,
            reliable_1m=reliable[1], reliable_3m=reliable[3], tv_covered=tv_covered,
            cpu_enough=cpu_enough, ran=ran)
        if tv_start is None:
            checks = [(c, s, t + "; the window has no start marker" if c == "TV window" else t) for c, s, t in checks]
        if session["aborted"]:
            out["notes"].append("the prompt session was stopped early")
        out.update(state=state, checks=checks, hits_1m=counts[1][0], seen_1m=counts[1][1],
                   hits_3m=counts[3][0], seen_3m=counts[3][1], false_accepts_tv=fa_tv,
                   false_accepts_outside=fa_outside, extra_wakes_in_own_prompts=extra,
                   other_model_wakes_in_own_prompts=other_in_mine, tv_window_ms=tv_ms,
                   tv_window_has_end_marker=tv_end is not None, tv_max_log_gap_ms=tv_gap,
                   cpu_pct=cpu_pct, cpu_tables=tables, model_wakes=sum(1 for w in wakes if w["model"] == model))
    states = [results[m]["state"] for m in MODELS]
    final = overall(states)
    winner = reason = None
    go = [m for m in MODELS if results[m]["state"] == "GO"]
    if final == "GO":
        if len(go) == 1:
            winner, reason = go[0], "the only model that passes"
        else:
            winner, reason = tie_break({m: results[m] for m in go})
    return {"overall": final, "winner": winner, "winner_reason": reason, "models": results,
            "wake_log": {"wakes": len(wakes), "boots": wake_log["segments"], "cpu_lines": wake_log["cpu_lines"]}}


# ---------------------------------------------------------------- output

def to_json(result):
    def plain(value):
        if isinstance(value, Fraction):
            return round(float(value), 4)
        if isinstance(value, dict):
            return {k: plain(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [plain(v) for v in value]
        return value
    out = plain(result)
    out["schema"] = 1
    out["bar"] = {"hits_1m_of_10": NEED_HITS[1], "hits_3m_of_10": NEED_HITS[3],
                  "false_accepts_tv_max": MAX_FALSE_ACCEPTS, "tv_window_min_minutes": TV_MIN_MS // 60000,
                  "cpu_pct_under": CPU_LIMIT_PCT, "frame_period_ms": FRAME_PERIOD_US // 1000,
                  "wake_window_ms": [WINDOW_MIN_MS, WINDOW_MAX_MS]}
    out["tie_break_order"] = list(TIE_ORDER)
    return out


def format_report(result):
    lines = ["wake-word bench score (D-02 bar: >= %d/10 at 1 m, >= %d/10 at 3 m, <= %d false accepts in >= %d min of "
             "TV audio, CPU under %d%%)" % (NEED_HITS[1], NEED_HITS[3], MAX_FALSE_ACCEPTS, TV_MIN_MS // 60000, CPU_LIMIT_PCT), ""]
    head = ["model", "1 m", "3 m", "FA(TV)", "FA(other)", "TV min", "CPU %", "size", "verdict"]
    rows = [head]
    for name in MODELS:
        r = result["models"][name]
        if not r["in_prompt_log"]:
            rows.append([name, "-", "-", "-", "-", "-", "-", str(r["model_size_bytes"]), r["state"]])
            continue
        rows.append([name, "%d/%d" % (r["hits_1m"], r["seen_1m"]), "%d/%d" % (r["hits_3m"], r["seen_3m"]),
                     str(r["false_accepts_tv"]), str(r["false_accepts_outside"]),
                     "-" if r["tv_window_ms"] is None else "%.1f" % (r["tv_window_ms"] / 60000),
                     "-" if r["cpu_pct"] is None else "%.2f" % float(r["cpu_pct"]),
                     str(r["model_size_bytes"]), r["state"]])
    widths = [max(len(row[i]) for row in rows) for i in range(len(head))]
    for n, row in enumerate(rows):
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
        if n == 0:
            lines.append("  ".join("-" * w for w in widths))
    lines.append("")
    for name in MODELS:
        r = result["models"][name]
        lines.append("%s: %s" % (name, r["state"]))
        for criterion, status, text in r["checks"]:
            lines.append("  %-10s %-10s %s" % (criterion, status.upper(), text))
        if r["in_prompt_log"]:
            lines.append("  other-model wakes inside its cues: %d; extra wakes of its own inside a cue window: %d"
                         % (r["other_model_wakes_in_own_prompts"], r["extra_wakes_in_own_prompts"]))
        for note in r["notes"]:
            lines.append("  note: " + note)
    lines.append("")
    final = result["overall"]
    states = {m: result["models"][m]["state"] for m in MODELS}
    if final == "GO":
        both = [m for m in MODELS if states[m] == "GO"]
        if len(both) == 2:
            lines.append("tie-break order: " + ", then ".join(TIE_ORDER))
        lines.append("overall: GO, winner %s (%s)" % (result["winner"], result["winner_reason"]))
    elif final == "NO-GO":
        lines.append("overall: NO-GO (both models fail; D-03 fallback applies)")
    else:
        lines.append("overall: INCOMPLETE (a result needs the missing part above; nothing is extrapolated)")
        if any(s == "GO" for s in states.values()):
            lines.append("note: a model passes, but the winner cannot be named while the other model is unjudged")
    return "\n".join(lines) + "\n"


EXIT_FOR = {"GO": EXIT_GO, "NO-GO": EXIT_NOGO, "INCOMPLETE": EXIT_INCOMPLETE}


def write_atomic(path, text):
    directory = os.path.dirname(os.path.abspath(path))
    fd, temp = tempfile.mkstemp(dir=directory, prefix=".score-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- stamp

def stamp_stream(source, sink, clock=time.time):
    """Copy lines from source to sink, each prefixed with the host receive time."""
    for raw in iter(source.readline, b""):
        if not raw.endswith(b"\n"):
            raw += b"\n"
        sink.write(b"[%d] " % int(clock() * 1000) + raw)
        sink.flush()


# ---------------------------------------------------------------- command line

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("score: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def _pair(text, what):
    name, sep, value = text.partition("=")
    if not sep or name not in MODELS or not value:
        raise ValueError("%s wants MODEL=VALUE with MODEL one of: %s" % (what, ", ".join(MODELS)))
    return name, value


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["stamp"]:
        if len(argv) != 1:
            sys.stderr.write("score: stamp takes no arguments (reads standard input)\n")
            return EXIT_USAGE
        try:
            stamp_stream(sys.stdin.buffer, sys.stdout.buffer)
        except KeyboardInterrupt:
            pass
        return 0
    ap = _Parser(prog="score.py", description="Score the wake-word bench (D-02). `score.py stamp` stamps a log.")
    ap.add_argument("wake_log", metavar="WAKE_LOG")
    ap.add_argument("prompt_log", metavar="PROMPT_LOG")
    ap.add_argument("--cpu", action="append", default=[], metavar="MODEL=LOG")
    ap.add_argument("--model-size", action="append", default=[], metavar="MODEL=BYTES")
    ap.add_argument("--json-out", metavar="FILE")
    args = ap.parse_args(argv)

    cpu_logs, sizes = {}, {}
    try:
        for item in args.cpu:
            name, path = _pair(item, "--cpu")
            cpu_logs.setdefault(name, []).append(path)
        for item in args.model_size:
            name, value = _pair(item, "--model-size")
            if not value.isdigit() or int(value) <= 0:
                raise ValueError("--model-size wants a positive number of bytes")
            sizes[name] = int(value)
    except ValueError as exc:
        sys.stderr.write("score: %s\n" % exc)
        return EXIT_USAGE
    if args.json_out and os.path.abspath(args.json_out) in {os.path.abspath(args.wake_log),
                                                            os.path.abspath(args.prompt_log)}:
        sys.stderr.write("score: --json-out would overwrite an input\n")
        return EXIT_USAGE

    try:
        prompts = load_prompts(args.prompt_log)
        wakes = load_wake_log(args.wake_log)
        cpu = {name: [load_cpu_log(p) for p in paths] for name, paths in cpu_logs.items()}
        result = score(wakes, prompts, cpu, sizes)
    except InputError as exc:
        sys.stderr.write("score: refused: %s\n" % exc)
        return EXIT_REFUSED
    sys.stdout.write(format_report(result))
    if args.json_out:
        try:
            write_atomic(args.json_out, json.dumps(to_json(result), indent=2, sort_keys=True) + "\n")
        except OSError as exc:
            sys.stderr.write("score: cannot write %s: %s\n" % (args.json_out, exc.strerror or exc))
            return EXIT_REFUSED
    return EXIT_FOR[result["overall"]]


if __name__ == "__main__":
    sys.exit(main())
