#!/usr/bin/env python3
"""Host test for spikes/05-wyoming/app/main/wyoming_proto.c (plan 01-14, T-01-46): the bounded
header parser and the replies. The real C source is compiled with the host compiler; the replies
are decoded the way wyoming 1.10.2 reads them (header line, then data_length bytes)."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAIN = HERE.parent / "main"
OK, BAD, LENGTH = 0, 1, 2
OTHER, DESCRIBE, PING, RUN_SATELLITE, AUDIO_START, AUDIO_CHUNK, AUDIO_STOP = range(7)


class WyomingProto(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "wyoming_proto_host"
        cc = shutil.which("gcc") or shutil.which("cc")
        if cc is None:
            raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
        done = subprocess.run([cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-I", str(MAIN),
                               str(MAIN / "wyoming_proto.c"), str(HERE / "harness.c"), "-o", str(cls.binary)],
                              capture_output=True, text=True)
        if done.returncode != 0:
            raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_bin(self, *args):
        done = subprocess.run([str(self.binary), *args], capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def header(self, line):
        status, kind, type_, data_length, payload_length = self.run_bin("header", line).decode().split()
        return int(status), int(kind), type_, int(data_length), int(payload_length)

    def reply(self, line, data=None):
        raw = self.run_bin(*(("reply", line) + ((data,) if data is not None else ())))
        if not raw:
            return None, None
        head, _, rest = raw.partition(b"\n")
        header = json.loads(head)
        data_length = header.get("data_length", 0)
        self.assertEqual(len(rest), data_length)
        return header, (json.loads(rest) if data_length else None)

    def test_the_messages_home_assistant_sends_are_classified(self):
        for line, kind in (('{"type": "describe", "version": "1.10.2"}', DESCRIBE),
                           ('{"type": "ping", "version": "1.10.2", "data_length": 14}', PING),
                           ('{"type": "run-satellite", "version": "1.10.2"}', RUN_SATELLITE),
                           ('{"type": "audio-start", "version": "1.10.2", "data_length": 50}', AUDIO_START),
                           ('{"type": "audio-chunk", "data_length": 50, "payload_length": 1024}', AUDIO_CHUNK),
                           ('{"type": "audio-stop"}', AUDIO_STOP),
                           ('{"type": "timer-started", "data": {"a": [1, {"b": null}]}}', OTHER)):
            status, got, _, _, _ = self.header(line)
            self.assertEqual((status, got), (OK, kind), line)
        self.assertEqual(self.header('{"type": "audio-chunk", "data_length": 50, "payload_length": 1024}')[3:],
                         (50, 1024))

    def test_describe_is_answered_with_an_installed_satellite(self):
        header, info = self.reply('{"type": "describe"}')
        self.assertEqual(header["type"], "info")
        self.assertIs(info["satellite"]["installed"], True)
        self.assertEqual(info["satellite"]["name"], "mosaico-spike-device")

    def test_ping_echoes_a_plain_text_and_nothing_else(self):
        self.assertEqual(self.reply('{"type": "ping", "data_length": 16}', '{"text": "abc 1"}')[1], {"text": "abc 1"})
        for data in ('{"text": null}', '{"text": "a\\"b"}', '{"text": "' + "x" * 80 + '"}', '{"text": 5}', "not json", None):
            self.assertEqual(self.reply('{"type": "ping"}', data)[1], {"text": None}, data)
        self.assertEqual(self.reply('{"type": "audio-stop"}')[0]["type"], "played")
        self.assertEqual(self.reply('{"type": "run-satellite"}'), (None, None))

    def test_oversized_and_malformed_headers_are_refused(self):
        # positive control: the bound is not simply closed
        self.assertEqual(self.header('{"type": "audio-chunk", "payload_length": 65536}')[0], OK)
        for line in ('{"type": "audio-chunk", "payload_length": 65537}',
                     '{"type": "x", "data_length": 65537}',
                     '{"type": "x", "data_length": 99999999999999999999}',
                     '{"type": "x", "payload_length": 4294967296}'):
            self.assertEqual(self.header(line)[0], LENGTH, line)
        self.assertEqual(self.header('{"type": "' + "a" * 1100 + '"}')[0], LENGTH)
        for line in ("", "[]", "{", '{"type": "x"', '{"type": "x"} junk', '{"data_length": 5}', '{"type": 5}',
                     '{"type": "x", "type": "y"}', '{"type": "x", "data_length": -1}',
                     '{"type": "x", "data_length": 1.5}', '{"type": "x", "data_length": "5"}',
                     '{"type": "x", "data_length": 007}', '{"type": "x", "a": [[[[[1]]]]]}'):
            self.assertEqual(self.header(line)[0], BAD, line)

    def test_an_odd_type_is_logged_as_unknown(self):
        status, kind, type_, _, _ = self.header('{"type": "Bad Type"}')
        self.assertEqual((status, kind, type_), (OK, OTHER, "unknown"))
        self.assertEqual(self.header('{"type": "bad\\ntype"}')[0], BAD)  # an escape in the type is refused


if __name__ == "__main__":
    unittest.main()
