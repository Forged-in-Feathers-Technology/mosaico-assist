#!/usr/bin/env python3
"""Host test for components/ma_wyoming (HA-03, HA-04, HA-05, D-23): the Wyoming parser, the
connection core, the announcement pool and the peer rules.

The real C sources are compiled with the host compiler against the locked cJSON copy
(tools/ci/ma_host/cjson) and driven through tools/ci/ma_wyoming_host/harness.c with a script of
verbs. No socket is opened and no Home Assistant is contacted. Wire bytes are built the way
wyoming 1.10.2 writes them: a header JSON line carrying data_length and payload_length, then the
data bytes, then the payload.
"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
COMP = ROOT / "components" / "ma_wyoming"
CJSON = HERE / "ma_host" / "cjson"
HARNESS = HERE / "ma_wyoming_host" / "harness.c"
SOURCES = sorted(COMP.glob("ma_wyo_*.c"))
VERSION = "1.10.2"


def wire(type_, data=None, payload=b"", **extra):
    """One Wyoming message as wyoming 1.10.2 writes it."""
    header = {"type": type_, "version": VERSION}
    body = b""
    if data is not None:
        body = json.dumps(data).encode()
        header["data_length"] = len(body)
    if payload:
        header["payload_length"] = len(payload)
    header.update(extra)
    return json.dumps(header).encode() + b"\n" + body + payload


def compile_harness(out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    tmp = Path(out).parent
    cjson_obj = tmp / "cJSON.o"
    # cJSON is third-party code kept byte for byte: it is built without the strict flags.
    done = subprocess.run([cc, "-std=gnu11", "-O1", "-w", "-I", str(CJSON), "-c", str(CJSON / "cJSON.c"),
                           "-o", str(cjson_obj)], capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("cJSON compile failed:\n%s%s" % (done.stdout, done.stderr))
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
           "-I", str(CJSON), "-I", str(COMP / "include"), *map(str, SOURCES), str(HARNESS),
           str(cjson_obj), "-lm", "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_wyoming_host"
        compile_harness(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def script(self, *lines):
        """Run a harness script; returns the output lines."""
        path = Path(self.tmp.name) / "script.txt"
        path.write_text("\n".join(lines) + "\n")
        done = subprocess.run([str(self.binary), str(path)], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def feed_bytes(self, raw, *before, chunk=None, after=("stats",)):
        """Feed raw bytes through a fresh connection; returns the output lines."""
        path = Path(self.tmp.name) / ("wire-%d.bin" % len(raw))
        path.write_bytes(raw)
        feed = "feed %s%s" % (path, (" %d" % chunk) if chunk else "")
        return self.script(*before, feed, *after)


def writes(lines):
    """The (header, data) pairs of the WRITE lines."""
    out = []
    pending = [l[len("WRITE "):] for l in lines if l.startswith("WRITE ")]
    k = 0
    while k < len(pending):
        header = json.loads(pending[k])
        k += 1
        data = None
        if header.get("data_length"):
            raw = pending[k]
            k += 1
            assert len(raw.encode()) == header["data_length"], (raw, header)
            data = json.loads(raw)
        out.append((header, data))
    return out


def no_audio(lines):
    return [l for l in lines if not l.startswith("AUDIO ")]


class Session(HostCase):
    def test_a_replayed_ha_session_is_answered(self):
        raw = (wire("describe") + wire("run-satellite") + wire("ping", {"text": "abc"})
               + wire("pause-satellite"))
        lines = self.feed_bytes(raw, "init Mosaico Assist 9DA4")
        pairs = writes(lines)
        self.assertEqual([h["type"] for h, _ in pairs], ["info", "pong"])
        info = pairs[0][1]
        self.assertIs(info["satellite"]["installed"], True)
        self.assertEqual(info["satellite"]["name"], "Mosaico Assist 9DA4")
        self.assertEqual(info["satellite"]["description"], "Mosaico Assist voice satellite")
        # the spike 05 shape that Home Assistant adopted, apart from name and description
        for key in ("asr", "tts", "handle", "intent", "wake", "mic", "snd"):
            self.assertEqual(info[key], [])
        self.assertEqual(sorted(info["satellite"]), sorted(
            ["name", "attribution", "installed", "description", "version", "area", "has_vad",
             "active_wake_words", "max_active_wake_words", "supports_trigger"]))
        self.assertEqual(pairs[1][1], {"text": "abc"})
        evts = [l for l in lines if l.startswith("EVT ")]
        self.assertEqual(evts, ["EVT DESCRIBE", "EVT RUN_SATELLITE", "EVT PING", "EVT PAUSE_SATELLITE"])
        self.assertIn("FEED OK", lines)

    def test_run_and_pause_write_nothing(self):
        lines = self.feed_bytes(wire("run-satellite") + wire("pause-satellite"))
        self.assertEqual(writes(lines), [])
        self.assertEqual([l for l in lines if l.startswith("EVT ")], ["EVT RUN_SATELLITE", "EVT PAUSE_SATELLITE"])

    def test_ping_text_is_echoed_or_null(self):
        for data, want in (({"text": "a\"b\\c"}, {"text": "a\"b\\c"}), ({"text": None}, {"text": None}),
                           ({"text": "x" * 80}, {"text": None}), ({"text": 5}, {"text": None}), ({}, {"text": None}),
                           (None, {"text": None})):
            pairs = writes(self.feed_bytes(wire("ping", data)))
            self.assertEqual(pairs[0][1], want, data)

    def test_timer_events_are_typed(self):
        raw = (wire("timer-started", {"id": "t1", "total_seconds": 300, "name": "pasta"})
               + wire("timer-updated", {"id": "t1", "is_active": False, "total_seconds": 120})
               + wire("timer-cancelled", {"id": "t1"}) + wire("timer-finished", {"id": "t2"}))
        evts = [l for l in self.feed_bytes(raw) if l.startswith("EVT ")]
        self.assertEqual(evts, [
            "EVT TIMER_STARTED id=t1 total=300 active=1 name=pasta",
            "EVT TIMER_UPDATED id=t1 total=120 active=0 name=",
            "EVT TIMER_CANCELLED id=t1 total=0 active=0 name=",
            "EVT TIMER_FINISHED id=t2 total=0 active=0 name="])

    def test_timer_started_without_a_positive_total_is_delivered_as_zero(self):
        for data in ({"id": "t1", "name": "x"}, {"id": "t1", "total_seconds": 0}, {"id": "t1", "total_seconds": -5},
                     {"id": "t1", "total_seconds": "9"}):
            evts = [l for l in self.feed_bytes(wire("timer-started", data)) if l.startswith("EVT ")]
            self.assertIn(" total=0 ", evts[0], data)

    def test_a_long_timer_name_is_cut_on_a_utf8_boundary(self):
        name = "a" * 46 + "é" + "tail"  # the two bytes of e-acute would end at byte 48
        evt = [l for l in self.feed_bytes(wire("timer-started", {"id": "t", "total_seconds": 5, "name": name}))
               if l.startswith("EVT ")][0]
        got = evt.split(" name=", 1)[1]
        self.assertEqual(got, "a" * 46)
        name = "a" * 40 + "é" * 10
        got = [l for l in self.feed_bytes(wire("timer-started", {"id": "t", "total_seconds": 5, "name": name}))
               if l.startswith("EVT ")][0].split(" name=", 1)[1]
        self.assertEqual(got.encode(), ("a" * 40 + "é" * 3).encode())
        self.assertLessEqual(len(got.encode()), 47)

    def test_one_byte_feeds_give_the_same_output(self):
        raw = (wire("describe") + wire("run-satellite") + wire("ping", {"text": "abc"})
               + wire("timer-started", {"id": "t1", "total_seconds": 300, "name": "pasta"})
               + wire("audio-start", {"rate": 22050, "width": 2, "channels": 1})
               + wire("audio-chunk", {"rate": 22050, "width": 2, "channels": 1}, payload=bytes(range(200)))
               + wire("audio-stop") + wire("pause-satellite"))
        whole = self.feed_bytes(raw)
        byte = self.feed_bytes(raw, chunk=1)
        self.assertEqual(no_audio(whole), no_audio(byte))
        self.assertEqual([l for l in whole if l.startswith("AUDIO")], ["AUDIO 200"])
        self.assertEqual([l for l in byte if l.startswith("AUDIO")], ["AUDIO 200"])

    def test_played_is_framed_like_any_message(self):
        lines = self.script("played")
        header, data = writes(lines)[0]
        self.assertEqual(header, {"type": "played", "version": VERSION})
        self.assertIsNone(data)

    def test_unknown_types_are_ignored_and_counted(self):
        raw = wire("run-pipeline", {"start_stage": "asr"}) + wire("some-new-thing") + wire("ping", {"text": "z"})
        lines = self.feed_bytes(raw)
        self.assertIn("STATS unknown=2 oversize=0 chunks=0 audio_bytes=0 bad=0", lines)
        self.assertEqual(writes(lines)[0][1], {"text": "z"})

    def test_oversize_closes_without_allocating(self):
        cases = {
            "header": b'{"type": "ping", "pad": "' + b"x" * 1100 + b'"}\n',
            "data": b'{"type": "ping", "data_length": 65537}\n',
            "payload": b'{"type": "audio-chunk", "payload_length": 65537}\n',
        }
        for name, raw in cases.items():
            lines = self.feed_bytes(raw)
            self.assertIn("FEED CLOSE", lines, name)
            self.assertIn("STATS unknown=0 oversize=1 chunks=0 audio_bytes=0 bad=0", lines, name)
        # exactly at the bounds is accepted
        ok = wire("audio-chunk", {"rate": 22050}, payload=b"\0" * 65536)
        self.assertIn("FEED OK", self.feed_bytes(wire("audio-start", {"rate": 22050, "width": 2, "channels": 1}) + ok))

    def test_a_malformed_header_closes(self):
        lines = self.feed_bytes(b"not json at all\n")
        self.assertIn("FEED CLOSE", lines)
        self.assertIn("STATS unknown=0 oversize=0 chunks=0 audio_bytes=0 bad=1", lines)

    def test_a_long_data_block_is_skipped_not_kept(self):
        blob = {"id": "t1", "total_seconds": 60, "name": "n", "pad": "p" * 2000}
        lines = self.feed_bytes(wire("timer-started", blob) + wire("ping", {"text": "after"}))
        self.assertEqual(writes(lines)[0][1], {"text": "after"})
        self.assertIn("EVT TIMER_STARTED id= total=0 active=1 name=", lines)

    def test_the_device_only_ever_writes_info_pong_and_played(self):
        # every reply builder goes through put_header; the types it is called with are the vocabulary
        src = (COMP / "ma_wyo_conn.c").read_text()
        types = set(re.findall(r'put_header\([^,]+,[^,]+,\s*"([a-z-]+)"', src))
        self.assertEqual(types, {"info", "pong", "played"})
        # and a session that sends every message type at it never provokes anything else
        raw = b"".join(wire(t, {"text": "x", "id": "i", "total_seconds": 5, "rate": 22050, "width": 2, "channels": 1})
                       for t in ("describe", "ping", "run-satellite", "pause-satellite", "run-pipeline",
                                 "audio-start", "audio-stop", "transcript", "detection", "timer-started",
                                 "timer-finished", "error", "synthesize"))
        raw += wire("audio-chunk", {"rate": 22050}, payload=b"\0\0")
        got = {h["type"] for h, _ in writes(self.feed_bytes(raw, after=("played", "stats")))}
        self.assertEqual(got, {"info", "pong", "played"})


if __name__ == "__main__":
    unittest.main()
