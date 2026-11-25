#!/usr/bin/env python3
"""Prompt script for the wake-word bench (spike S6, D-01, D-02, D-04).

You run this on a laptop next to the board. It shows what to say and when, and writes a
prompt log (JSON lines, one record each, epoch milliseconds) that score.py later matches
against the device log. The device log is captured separately, through `score.py stamp`.

    python3 spikes/06-wakeword/scripts/bench_prompts.py --out PROMPTS.jsonl
    python3 spikes/06-wakeword/scripts/bench_prompts.py --dry-run --out PROMPTS.jsonl

The session, in fixed order:

  1. for each model (wn10_mosaico first, then wn10_hiesp): 10 prompts at 1 m, then 10 at 3 m;
     you press Enter when you stand at the distance, then say the phrase at each cue;
  2. one window of at least 60 minutes of TV or podcast audio for false accepts, started and
     ended by you with Enter; you say nothing during it. Both models listen during that one
     window (the dual-model bench build).

Both models get the same prompts: the pauses between cues come from one seeded random
sequence per distance (so you cannot answer a rhythm), and the same sequence is reused for
the second model. The seed and the pauses are written into the log header.

What this script never does: it opens no audio device, records nothing, makes no network
connection and starts no other program. It only prints text, reads Enter from the keyboard
and writes the prompt log. `--dry-run` prints and writes the same log without waiting and
marks it as a dry run; score.py refuses a dry-run log, so it can never be scored as a result.

Standard library only.
"""
import argparse
import json
import os
import random
import sys
import time

MODELS = ("wn10_mosaico", "wn10_hiesp")
# The id is what the logs carry; the text is what you are asked to say. The spoken text of
# wn10_mosaico is not verified yet: check it against the esp-sr model notes before the
# session and pass --phrase-text wn10_mosaico="..." if it differs from the default.
PHRASE_ID = {"wn10_mosaico": "mosaico", "wn10_hiesp": "hi_esp"}
PHRASE_TEXT = {"wn10_mosaico": "Mosaico", "wn10_hiesp": "Hi, ESP"}
DISTANCES_M = (1, 3)
PER_CELL = 10
GAP_RANGE_MS = (6000, 9000)     # pause after each cue; must stay above score.MIN_PROMPT_GAP_MS
TV_WINDOW_MIN = 60
TV_WINDOW_MS = TV_WINDOW_MIN * 60 * 1000
DEFAULT_SEED = 20261125
MAX_EARLY_PRESSES = 50
LOG_VERSION = 1


def _is_dry_run_log(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            first = json.loads(handle.readline())
    except (OSError, ValueError):
        return False
    return isinstance(first, dict) and first.get("kind") == "header" and first.get("dry_run") is True


class Log:
    """Append-only JSON lines. Each record is flushed and synced, so an interrupted session
    leaves a log that is shorter, never one with a half-written line."""

    def __init__(self, path, dry_run=False):
        # "x": a real session never overwrites or appends to an earlier log. A dry run may
        # replace an earlier dry-run log (so the plan's check can be repeated) and nothing else.
        if dry_run and os.path.exists(path):
            if not _is_dry_run_log(path):
                raise FileExistsError(17, "exists and is not a dry-run log")
            os.unlink(path)
        self.handle = open(path, "x", encoding="utf-8")

    def write(self, record):
        self.handle.write(json.dumps(record) + "\n")
        self.handle.flush()
        os.fsync(self.handle.fileno())

    def close(self):
        self.handle.close()


def make_gaps(seed):
    """{distance: [PER_CELL pauses in ms]}: one sequence per distance, identical for every model."""
    rng = random.Random(seed)
    return {d: [rng.randint(*GAP_RANGE_MS) for _ in range(PER_CELL)] for d in DISTANCES_M}


def header_record(models, seed, gaps, dry_run, texts):
    return {
        "kind": "header",
        "version": LOG_VERSION,
        "dry_run": bool(dry_run),
        "seed": seed,
        "models": list(models),
        "phrases": {m: PHRASE_ID[m] for m in models},
        "phrase_text": {m: texts[m] for m in models},
        "distances_m": list(DISTANCES_M),
        "per_cell": PER_CELL,
        "tv_window_min": TV_WINDOW_MIN,
        "gaps_ms": {str(d): gaps[d] for d in DISTANCES_M},
    }


def run_session(log, models, seed, dry_run, texts, clock, sleep, ask, say):
    """Drive the whole session. `clock()` returns epoch milliseconds, `sleep(ms)` waits,
    `ask(text)` returns the line typed (raises EOFError when the input is closed), `say(text)`
    prints. Injected so the dry run and the tests use a simulated clock."""
    gaps = make_gaps(seed)
    log.write(header_record(models, seed, gaps, dry_run, texts))
    say("Wake-word bench. Models in this order: %s." % ", ".join(models))
    say("Nothing is recorded: no microphone is read here, nothing leaves this laptop.")
    say("Each cue below is the moment to speak. Stay at the stated distance, speak normally.")
    say("")
    for model in models:
        for distance in DISTANCES_M:
            say("--- %s, %d m: say \"%s\" at every cue ---" % (model, distance, texts[model]))
            ask("Stand %d m from the board (measure it), then press Enter to start the cues: " % distance)
            log.write({"kind": "cell", "t_ms": clock(), "model": model, "distance_m": distance})
            for n in range(1, PER_CELL + 1):
                at = clock()
                log.write({"kind": "prompt", "t_ms": at, "model": model,
                           "phrase_id": PHRASE_ID[model], "distance_m": distance, "n": n})
                say("%s  %d m  %2d/%d   SAY NOW: %s" % (model, distance, n, PER_CELL, texts[model]))
                sleep(gaps[distance][n - 1])
            say("")
    say("--- false-accept window: %d minutes of TV or podcast audio, you say nothing ---" % TV_WINDOW_MIN)
    ask("Start the TV or podcast audio at normal listening volume near the board, then press Enter: ")
    start = clock()
    log.write({"kind": "tv_window", "edge": "start", "t_ms": start})
    until = start + TV_WINDOW_MS
    say("Window started. It ends no earlier than %s UTC (in %d minutes)."
        % (time.strftime("%H:%M:%S", time.gmtime(until / 1000)), TV_WINDOW_MIN))
    if dry_run:
        sleep(TV_WINDOW_MS)
    for _ in range(MAX_EARLY_PRESSES):          # bounded: an input that never lets time pass must still end
        answer = ask("Press Enter when the window is over (type 'end' to stop early): ").strip().lower()
        left = until - clock()
        if left <= 0:
            break
        if answer == "end":
            say("Ending %d minutes early. score.py will report the window as INCOMPLETE." % (left // 60000 + 1))
            break
        say("Only %d minutes are left of the %d. Wait, then press Enter." % (left // 60000 + 1, TV_WINDOW_MIN))
    else:
        say("Ending the window after %d early key presses; score.py will report it as INCOMPLETE." % MAX_EARLY_PRESSES)
    log.write({"kind": "tv_window", "edge": "end", "t_ms": clock()})
    say("Done. Note anything that could change the result: other voices, music instead of "
        "speech, the board moved, a cue you missed.")


def parse_models(text):
    wanted = [m.strip() for m in text.split(",") if m.strip()]
    if not wanted or len(set(wanted)) != len(wanted) or any(m not in MODELS for m in wanted):
        raise ValueError("--models must be a comma list from: %s" % ", ".join(MODELS))
    return tuple(m for m in MODELS if m in wanted)   # always the fixed order


def parse_texts(overrides):
    texts = dict(PHRASE_TEXT)
    for item in overrides or ():
        name, sep, value = item.partition("=")
        if not sep or name not in MODELS or not value.strip() or len(value) > 40 or not value.isprintable():
            raise ValueError("--phrase-text wants MODEL=TEXT with a known model, got %r" % item)
        texts[name] = value.strip()
    return texts


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("bench_prompts: %s\n" % message)
        raise SystemExit(64)


def main(argv=None, *, clock=None, sleep=None, ask=None, say=None):
    ap = _Parser(prog="bench_prompts.py", description="Prompt script and prompt log for the wake-word bench.")
    ap.add_argument("--out", required=True, metavar="FILE",
                    help="prompt log to create (refused if it exists; a dry run may replace a dry-run log)")
    ap.add_argument("--dry-run", action="store_true",
                    help="do not wait for anyone: simulated clock, log marked as a dry run")
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED, help="seed of the pauses (default %d)" % DEFAULT_SEED)
    ap.add_argument("--models", default=",".join(MODELS),
                    help="subset for a single-model session (fixed order is kept); default both")
    ap.add_argument("--phrase-text", action="append", metavar="MODEL=TEXT",
                    help="what to say for a model, if the default text is wrong")
    args = ap.parse_args(argv)
    try:
        models = parse_models(args.models)
        texts = parse_texts(args.phrase_text)
    except ValueError as exc:
        sys.stderr.write("bench_prompts: %s\n" % exc)
        return 64

    say = say or (lambda text: print(text, flush=True))
    if args.dry_run:
        state = {"now": int(time.time() * 1000)}
        clock = clock or (lambda: state["now"])

        def sleep(ms, _s=state):
            _s["now"] += int(ms)

        def ask(text):
            say(text.rstrip() + " [dry run]")
            return ""
    else:
        clock = clock or (lambda: int(time.time() * 1000))
        sleep = sleep or (lambda ms: time.sleep(ms / 1000.0))
        ask = ask or input

    try:
        log = Log(args.out, dry_run=args.dry_run)
    except OSError as exc:
        sys.stderr.write("bench_prompts: cannot create %s (an existing file is never overwritten): %s\n"
                         % (args.out, exc.strerror or exc))
        return 2
    try:
        run_session(log, models, args.seed, args.dry_run, texts, clock, sleep, ask, say)
    except (KeyboardInterrupt, EOFError):
        log.write({"kind": "aborted", "t_ms": clock()})
        sys.stderr.write("\nbench_prompts: stopped before the end; the log is partial and will score INCOMPLETE\n")
        return 130
    finally:
        log.close()
    say("Prompt log written: %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
