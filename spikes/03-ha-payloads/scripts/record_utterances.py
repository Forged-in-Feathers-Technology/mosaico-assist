#!/usr/bin/env python3
"""Record the six spike sentences once, at your desk (spike S3, D-08).

  python3 spikes/03-ha-payloads/scripts/record_utterances.py

For each sentence it shows the words, waits for Enter, records a few seconds with `arecord`
(16 kHz, mono, signed 16 bit) and stores the file under `.local/wav/<id>.wav`. Nothing else:

  * files are written only under the gitignored `.local/wav/` (directory mode 700, files 600);
    names come from the fixed list below, never from input;
  * a recording is written to a temporary file and renamed only when it is complete and has
    the right format, so an interrupted or failed run leaves no partial file;
  * no upload, no network, no playback. Only the microphone you name is read, only while a
    sentence is being recorded; the tool never starts by itself.

Needs `arecord` (package alsa-utils). Standard library only.

The ids and sentences are the rows of the utterance table of plan 01-11
(spikes/03-ha-payloads/scripts/capture.py): that file must use the same ids and texts, so
the recording of a row is `.local/wav/<id>.wav`.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "common"))
import ha_env  # noqa: E402

RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # bytes: signed 16 bit
DEFAULT_SECONDS = 5
MAX_SECONDS = 15
_DEVICE = re.compile(r"^[A-Za-z0-9_:,.=-]{1,64}$")

# (id, sentence). The sentences that name the helper use its fixed test name.
PROMPTS = (
    ("helper-on", "turn on the mosaico test lamp"),
    ("helper-off", "turn off the mosaico test lamp"),
    ("unknown", "the parrot sat on the wooden fence"),
    ("nonexistent", "turn on the flibbertigibbet"),
    ("timer", "set a timer for one minute"),
    ("open", "why is the sky blue"),
)


class RecordError(Exception):
    pass


def wav_dir():
    """`.local/wav`, created with mode 700."""
    path = ha_env.local_dir() / "wav"
    path.mkdir(mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def check_wav(path):
    """Raise RecordError unless `path` is 16 kHz mono s16le with at least one frame."""
    try:
        with wave.open(str(path), "rb") as handle:
            ok = (handle.getnchannels() == CHANNELS and handle.getsampwidth() == SAMPLE_WIDTH
                  and handle.getframerate() == RATE and handle.getnframes() > 0)
    except (wave.Error, EOFError, OSError):
        ok = False
    if not ok:
        raise RecordError("the recording is not 16 kHz mono signed 16 bit audio")


def arecord_recorder(path, seconds, device=None, which=shutil.which):
    """Record `seconds` seconds into `path` with arecord (no shell, no other program)."""
    exe = which("arecord")
    if not exe:
        raise RecordError("arecord was not found; install alsa-utils")
    command = [exe, "-q", "-f", "S16_LE", "-r", str(RATE), "-c", str(CHANNELS),
               "-t", "wav", "-d", str(seconds)]
    if device:
        command += ["-D", device]
    command.append(str(path))
    try:
        subprocess.run(command, check=True, timeout=seconds + 15, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        raise RecordError("arecord failed; check the device with: arecord -l") from None


def record_one(directory, ident, seconds, recorder, device=None):
    """Record one prompt atomically. Returns the final path."""
    final = Path(directory) / ("%s.wav" % ident)
    part = Path(directory) / (".%s.wav.part" % ident)
    try:
        part.unlink()
    except FileNotFoundError:
        pass
    try:
        recorder(part, seconds, device)
        check_wav(part)
        os.chmod(part, 0o600)
        os.replace(part, final)
    except BaseException:
        try:
            part.unlink()
        except FileNotFoundError:
            pass
        raise
    return final


def main(argv=None, recorder=None, input_fn=input, out=sys.stdout, which=shutil.which):
    parser = argparse.ArgumentParser(description="Record the six spike sentences.")
    parser.add_argument("--seconds", type=int, default=DEFAULT_SECONDS,
                        help="length of each recording (default %d, at most %d)" % (DEFAULT_SECONDS, MAX_SECONDS))
    parser.add_argument("--device", help="arecord device (see arecord -L), default: the system default")
    parser.add_argument("--only", choices=[ident for ident, _ in PROMPTS],
                        help="record just this sentence")
    parser.add_argument("--list", action="store_true", help="show the sentences and which files exist")
    args = parser.parse_args(argv)
    if not 1 <= args.seconds <= MAX_SECONDS:
        parser.error("--seconds must be 1 to %d" % MAX_SECONDS)
    if args.device is not None and not _DEVICE.match(args.device):
        parser.error("--device has an unusual shape")

    directory = wav_dir()
    prompts = [p for p in PROMPTS if args.only in (None, p[0])]
    if args.list:
        for ident, text in prompts:
            state = "recorded" if (directory / ("%s.wav" % ident)).is_file() else "missing"
            print("%-12s %-9s %s" % (ident, state, text), file=out)
        return 0

    if recorder is None:
        if which("arecord") is None:
            print("arecord was not found; install alsa-utils", file=sys.stderr)
            return 3
        recorder = lambda path, seconds, device: arecord_recorder(path, seconds, device, which)  # noqa: E731
    print("Recording %d sentences of %d seconds each into the local-only folder; "
          "nothing is uploaded or played." % (len(prompts), args.seconds), file=out)
    for number, (ident, text) in enumerate(prompts, 1):
        print("\n[%d/%d] Say: \"%s\"" % (number, len(prompts), text), file=out)
        answer = input_fn("Enter to record %d seconds, s to skip, q to quit: " % args.seconds)
        answer = answer.strip().lower()
        if answer == "q":
            break
        if answer == "s":
            continue
        try:
            record_one(directory, ident, args.seconds, recorder, args.device)
        except RecordError as error:
            print("not recorded: %s" % error, file=sys.stderr)
            return 3
        print("saved %s.wav" % ident, file=out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrupted; no partial file was kept", file=sys.stderr)
        sys.exit(130)
