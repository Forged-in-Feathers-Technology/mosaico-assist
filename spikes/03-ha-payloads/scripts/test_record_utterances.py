#!/usr/bin/env python3
"""Tests for record_utterances.py (plan 01-22, D-08).

    python3 -m unittest discover -s spikes/03-ha-payloads/scripts -p 'test_record_utterances.py'

Standard library only. The microphone is never opened: recordings come from a function that
writes synthetic silence, or from a stand-in `arecord` script in a temporary directory.
"""
import io
import os
import re
import shutil
import stat
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import record_utterances as ru  # noqa: E402


def write_wav(path, rate=16000, channels=1, width=2, frames=1600):
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        handle.writeframes(b"\0" * frames * channels * width)


def wav_name(ident):
    return ident + os.extsep + "wav"


def silent_recorder(path, seconds, device):
    write_wav(path)


class Case(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ru-test-")
        os.chmod(self.root, 0o700)
        patcher = mock.patch.dict(os.environ, {"MA_LOCAL_DIR": self.root})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.wav = Path(self.root) / "wav"

    def run_main(self, argv, answers, recorder=silent_recorder, which=lambda name: "/nonexistent/" + name):
        out = io.StringIO()
        replies = iter(answers)
        code = ru.main(argv, recorder=recorder, input_fn=lambda prompt: next(replies), out=out, which=which)
        return code, out.getvalue()

    def files(self):
        return sorted(p.name for p in self.wav.iterdir()) if self.wav.exists() else []


class RecordingCases(Case):
    def test_six_sentences_with_fixed_ids(self):
        self.assertEqual([i for i, _ in ru.PROMPTS],
                         ["helper-on", "helper-off", "unknown", "nonexistent", "timer", "open"])
        self.assertEqual(len({t for _, t in ru.PROMPTS}), 6)
        for ident, text in ru.PROMPTS:
            self.assertRegex(ident, r"^[a-z][a-z-]*$")
            self.assertRegex(text, r"^[a-z ]+$")

    def test_records_all_into_the_local_wav_directory_only(self):
        code, out = self.run_main([], [""] * 6)
        self.assertEqual(code, 0)
        self.assertEqual(self.files(), sorted("%s.wav" % i for i, _ in ru.PROMPTS))
        self.assertEqual(stat.S_IMODE(self.wav.stat().st_mode), 0o700)
        for name in self.files():
            self.assertEqual(stat.S_IMODE((self.wav / name).stat().st_mode), 0o600)
            ru.check_wav(self.wav / name)
        self.assertEqual(sorted(p.name for p in Path(self.root).iterdir()), ["wav"])
        self.assertIn("nothing is uploaded or played", out)

    def test_skip_quit_and_only(self):
        self.run_main([], ["s", "", "q"])
        self.assertEqual(self.files(), ["helper-off.wav"])
        self.run_main(["--only", "timer"], [""])
        self.assertEqual(self.files(), ["helper-off.wav", wav_name("timer")])

    def test_list_shows_what_exists_without_recording(self):
        self.run_main(["--only", "open"], [""])
        calls = []
        code, out = self.run_main(["--list"], [], recorder=lambda *a: calls.append(a))
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])
        self.assertRegex(out, r"open\s+recorded")
        self.assertRegex(out, r"timer\s+missing")

    def test_an_interrupted_recording_leaves_no_partial_file(self):
        def interrupted(path, seconds, device):
            Path(path).write_bytes(b"RIFF half a file")
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_main(["--only", "timer"], [""], recorder=interrupted)
        self.assertEqual(self.files(), [])

    def test_a_wrong_format_is_refused_and_removed(self):
        for kwargs in ({"rate": 44100}, {"channels": 2}, {"width": 1}, {"frames": 0}):
            def bad(path, seconds, device, kwargs=kwargs):
                write_wav(path, **kwargs)
            code, _ = self.run_main(["--only", "timer"], [""], recorder=bad)
            self.assertEqual(code, 3, kwargs)
            self.assertEqual(self.files(), [], kwargs)

        def garbage(path, seconds, device):
            Path(path).write_bytes(b"not a wav file at all")
        self.assertEqual(self.run_main(["--only", "timer"], [""], recorder=garbage)[0], 3)
        self.assertEqual(self.files(), [])

    def test_a_failed_second_recording_keeps_the_first_intact(self):
        self.run_main(["--only", "timer"], [""])
        before = (self.wav / wav_name("timer")).read_bytes()

        def failing(path, seconds, device):
            raise ru.RecordError("arecord failed")
        self.assertEqual(self.run_main(["--only", "timer"], [""], recorder=failing)[0], 3)
        self.assertEqual((self.wav / wav_name("timer")).read_bytes(), before)
        self.assertEqual(self.files(), [wav_name("timer")])

    def test_options_are_checked(self):
        for argv in (["--seconds", "0"], ["--seconds", "16"], ["--device", "x; rm -rf /"],
                     ["--device", "a b"], ["--only", "../etc"]):
            with self.assertRaises(SystemExit) as caught, mock.patch("sys.stderr", io.StringIO()):
                self.run_main(argv, [])
            self.assertEqual(caught.exception.code, 2, argv)

    def test_without_arecord_it_says_so(self):
        out = io.StringIO()
        with mock.patch("sys.stderr", out):
            code = ru.main([], input_fn=lambda p: "", out=io.StringIO(), which=lambda name: None)
        self.assertEqual(code, 3)
        self.assertIn("arecord", out.getvalue())
        self.assertEqual(self.files(), [])


class ArecordCases(Case):
    def stand_in(self, body):
        directory = Path(self.root) / "bin"
        directory.mkdir()
        stub = directory / "arecord"
        stub.write_text("#!/bin/sh\n" + body)
        os.chmod(stub, 0o755)
        return str(stub)

    def test_the_command_line_is_exactly_the_expected_one_and_has_no_shell(self):
        log = Path(self.root) / "argv.txt"
        exe = self.stand_in('printf "%%s\\n" "$@" > "%s"\n' % log)
        target = Path(self.root) / "out.wav"
        ru.arecord_recorder(target, 4, "plughw:1,0", which=lambda name: exe)
        self.assertEqual(log.read_text().split("\n")[:-1],
                         ["-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav", "-d", "4",
                          "-D", "plughw:1,0", str(target)])
        ru.arecord_recorder(target, 2, None, which=lambda name: exe)
        self.assertNotIn("-D", log.read_text().split("\n"))
        # an argument with a space and a metacharacter stays one argument: no shell parses it
        odd = Path(self.root) / "odd dir; x"
        odd.mkdir()
        ru.arecord_recorder(odd / "o.wav", 1, None, which=lambda name: exe)
        self.assertEqual(log.read_text().split("\n")[-2], str(odd / "o.wav"))

    def test_a_failing_arecord_is_a_clean_error(self):
        exe = self.stand_in("exit 1\n")
        with self.assertRaises(ru.RecordError):
            ru.arecord_recorder(Path(self.root) / "o.wav", 1, None, which=lambda name: exe)
        with self.assertRaises(ru.RecordError):
            ru.arecord_recorder(Path(self.root) / "o.wav", 1, None, which=lambda name: None)

    def test_end_to_end_with_a_stand_in_arecord(self):
        source = Path(self.root) / "silence.wav"
        write_wav(source)
        exe = self.stand_in('for last; do :; done\ncp "%s" "$last"\n' % source)
        code, _ = self.run_main(["--only", "unknown"], [""], recorder=None, which=lambda name: exe)
        self.assertEqual(code, 0)
        self.assertEqual(self.files(), ["unknown.wav"])


class SourceCases(unittest.TestCase):
    def test_no_network_and_no_playback(self):
        text = Path(ru.__file__).read_text()
        for word in ("socket", "urllib", "http.client", "requests", "ftplib", "smtplib", "aplay",
                     "paplay", "ffplay", "sox", "play ", "webbrowser"):
            self.assertNotIn(word, text, word)
        self.assertEqual(re.findall(r"subprocess\.\w+", text), ["subprocess.run", "subprocess.DEVNULL",
                                                                "subprocess.DEVNULL", "subprocess.DEVNULL",
                                                                "subprocess.CalledProcessError",
                                                                "subprocess.TimeoutExpired"])


if __name__ == "__main__":
    unittest.main()
