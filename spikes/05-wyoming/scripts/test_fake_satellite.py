#!/usr/bin/env python3
"""Tests for the fake Wyoming satellite (plan 01-22, T-01-65).

    .local/venv-ha/bin/python -m unittest discover -s spikes/05-wyoming/scripts -p 'test_fake_satellite.py'

Needs wyoming 1.10.2 (the Home Assistant venv). Everything runs on 127.0.0.1; the mDNS
advertiser is a stub, so nothing is announced on any network, and the real zeroconf package
is never imported.
"""
import ast
import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fake_satellite as fs  # noqa: E402
from wyoming.event import Event, async_read_event, async_write_event  # noqa: E402
from wyoming.info import Info  # noqa: E402

LOOP = "127.0.0.1"


class StubAdvertiser:
    def __init__(self):
        self.started = []
        self.stopped = 0

    async def start(self, name, ip, port):
        self.started.append((name, ip, port))

    async def stop(self):
        self.stopped += 1


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 20))


@contextlib.asynccontextmanager
async def satellite(**kwargs):
    sat = fs.FakeSatellite(bind=LOOP, port=0, **kwargs)
    await sat.start()
    try:
        yield sat
    finally:
        await sat.stop()


async def connect(sat):
    return await asyncio.open_connection(LOOP, sat.port)


async def send(writer, event_type, data=None, payload=None):
    await async_write_event(Event(type=event_type, data=data or {}, payload=payload), writer)


async def read(reader, timeout=5):
    return await asyncio.wait_for(async_read_event(reader), timeout)


async def sync(reader, writer, text="sync"):
    """A ping/pong round trip: everything sent before it has been handled."""
    await send(writer, "ping", {"text": text})
    event = await read(reader)
    assert event is not None and event.type == "pong" and event.data.get("text") == text, event


async def closed_by_peer(reader, timeout=5):
    """True when the satellite closed the connection."""
    try:
        return await asyncio.wait_for(reader.read(1), timeout) == b""
    except ConnectionError:
        return True


class DescribeCases(unittest.TestCase):
    def test_describe_is_answered_with_an_installed_satellite(self):
        async def go():
            async with satellite() as sat:
                reader, writer = await connect(sat)
                await send(writer, "describe")
                event = await read(reader)
                writer.close()
                return event, sat
        event, sat = run(go())
        self.assertEqual(event.type, "info")
        info = Info.from_event(event)  # the parser Home Assistant uses
        self.assertIsNotNone(info.satellite)
        self.assertEqual(info.satellite.name, fs.NAME)
        self.assertIs(info.satellite.installed, True)
        self.assertTrue(info.satellite.version)
        self.assertTrue(info.satellite.description)
        self.assertEqual((info.asr, info.tts, info.wake, info.snd, info.mic), ([], [], [], [], []))
        self.assertEqual(sat.counts, {"describe": 1})

    def test_the_name_can_be_chosen(self):
        async def go():
            async with satellite(name="other-name") as sat:
                reader, writer = await connect(sat)
                await send(writer, "describe")
                event = await read(reader)
                writer.close()
                return event
        self.assertEqual(Info.from_event(run(go())).satellite.name, "other-name")

    def test_ping_and_played(self):
        async def go():
            async with satellite() as sat:
                reader, writer = await connect(sat)
                await send(writer, "ping", {"text": "hello"})
                pong = await read(reader)
                await send(writer, "run-satellite")
                await send(writer, "audio-start", {"rate": 22050, "width": 2, "channels": 1})
                await send(writer, "audio-chunk", {"rate": 22050, "width": 2, "channels": 1}, b"\0" * 64)
                await send(writer, "audio-stop")
                played = await read(reader)
                await sync(reader, writer)
                writer.close()
                return pong, played, sat
        pong, played, sat = run(go())
        self.assertEqual((pong.type, pong.data["text"]), ("pong", "hello"))
        self.assertEqual(played.type, "played")
        self.assertEqual([r["type"] for r in sat.records],
                         ["ping", "run-satellite", "audio-start", "audio-chunk", "audio-stop", "ping"])

    def test_records_carry_a_relative_time_in_order(self):
        async def go():
            async with satellite() as sat:
                reader, writer = await connect(sat)
                for kind in ("describe", "run-satellite", "pause-satellite", "timer-started"):
                    await send(writer, kind)
                self.assertEqual((await read(reader)).type, "info")
                await sync(reader, writer)
                writer.close()
                return sat.records
        records = run(go())
        times = [r["t"] for r in records]
        self.assertEqual(times, sorted(times))
        self.assertGreaterEqual(times[0], 0)
        self.assertLess(times[-1], 10)
        self.assertEqual([r["type"] for r in records][:4],
                         ["describe", "run-satellite", "pause-satellite", "timer-started"])

    def test_two_connections_at_once(self):
        async def go():
            async with satellite() as sat:
                first, second = await connect(sat), await connect(sat)
                await send(first[1], "describe")
                await send(second[1], "describe")
                answers = [await read(first[0]), await read(second[0])]
                first[1].close(), second[1].close()
                return answers
        self.assertEqual([a.type for a in run(go())], ["info", "info"])


class AudioCases(unittest.TestCase):
    def test_audio_chunks_are_counted_and_never_written(self):
        canary = b"CANARY-AUDIO-SAMPLE-" * 4
        chunks, size = 200, 4096
        before = None

        async def go():
            nonlocal before
            async with satellite() as sat:
                reader, writer = await connect(sat)
                await sync(reader, writer, "first")
                with tempfile.TemporaryDirectory() as cwd:
                    old = os.getcwd()
                    os.chdir(cwd)
                    try:
                        before = sorted(os.listdir(cwd))
                        with mock.patch("builtins.open", side_effect=AssertionError("a file was opened")), \
                                mock.patch("os.open", side_effect=AssertionError("a file was opened")):
                            for _ in range(chunks):
                                await send(writer, "audio-chunk", {"rate": 16000, "width": 2, "channels": 1},
                                           (canary * (size // len(canary) + 1))[:size])
                            await sync(reader, writer)
                        after = sorted(os.listdir(cwd))
                    finally:
                        os.chdir(old)
                writer.close()
                return sat, after
        sat, after = run(go())
        self.assertEqual(sat.audio_chunks, chunks)
        self.assertEqual(sat.audio_bytes, chunks * size)
        self.assertEqual(sat.counts["audio-chunk"], chunks)
        self.assertEqual(after, before)

        def holds_bytes(value, depth=0):
            if isinstance(value, (bytes, bytearray, memoryview)):
                return True
            if depth > 4:
                return False
            if isinstance(value, dict):
                return any(holds_bytes(v, depth + 1) for v in list(value.keys()) + list(value.values()))
            if isinstance(value, (list, tuple, set)):
                return any(holds_bytes(v, depth + 1) for v in value)
            return False
        public = {k: v for k, v in vars(sat).items() if k not in ("_server", "_writers", "_clock", "_advertiser", "_on_record")}
        self.assertFalse(holds_bytes(public), "the satellite must hold no audio bytes")
        self.assertNotIn("CANARY", json.dumps(public, default=repr))

    def test_the_module_has_no_way_to_write_a_file(self):
        tree = ast.parse(Path(fs.__file__).read_text())
        imported = set()
        calls = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
            elif isinstance(node, ast.Call):
                func = node.func
                calls.add(func.id if isinstance(func, ast.Name) else getattr(func, "attr", ""))
        for module in ("tempfile", "shutil", "pathlib", "pickle", "sqlite3", "wave", "subprocess", "glob"):
            self.assertNotIn(module, imported)
        for call in ("open", "write_bytes", "write_text", "mkstemp", "NamedTemporaryFile", "fdopen",
                     "makedirs", "mkdir", "rename", "replace", "dump"):
            self.assertNotIn(call, calls)

    def test_zeroconf_is_not_imported_by_the_module_or_these_tests(self):
        self.assertNotIn("zeroconf", sys.modules)
        fs.ZeroconfAdvertiser()  # constructing it imports nothing
        self.assertNotIn("zeroconf", sys.modules)
        self.assertEqual(fs.SERVICE_TYPE, "_wyoming._tcp.local.")


class HostileInputCases(unittest.TestCase):
    async def hostile(self, raw, eof=False):
        async with satellite() as sat:
            reader, writer = await connect(sat)
            writer.write(raw)
            await writer.drain()
            if eof:
                writer.write_eof()  # a frame cut short: the peer ends instead of waiting for the read timeout
            closed = await closed_by_peer(reader)
            writer.close()
            # and the satellite still serves the next peer
            reader, writer = await connect(sat)
            await sync(reader, writer, "still-alive")
            writer.close()
            return closed, sat.refused

    def test_bad_frames_close_the_connection(self):
        frames = {
            "not json": b"this is not json\n",
            "not an object": b"[1, 2, 3]\n",
            "string": b'"describe"\n',
            "huge payload": b'{"type": "audio-chunk", "payload_length": %d}\n' % (1 << 30),
            "huge data": b'{"type": "x", "data_length": %d}\n' % (1 << 30),
            "negative length": b'{"type": "x", "payload_length": -5}\n',
            "float length": b'{"type": "x", "payload_length": 1.5}\n',
            "string length": b'{"type": "x", "payload_length": "10"}\n',
            "bool length": b'{"type": "x", "payload_length": true}\n',
            "header over the limit": b'{"type": "x", "pad": "' + b"a" * (fs.MAX_HEADER + 100) + b'"}\n',
            "deep nesting": b"[" * 200000 + b"\n",
            "truncated payload": b'{"type": "audio-chunk", "payload_length": 100}\nshort',
        }
        for label, raw in frames.items():
            closed, refused = run(self.hostile(raw, eof=label == "truncated payload"))
            self.assertTrue(closed, label)
            self.assertGreaterEqual(refused, 1, label)

    def test_message_contents_are_never_kept(self):
        phrase = "private words about the " + "Kitchen"

        async def go():
            seen = []
            async with satellite(on_record=seen.append) as sat:
                reader, writer = await connect(sat)
                await send(writer, "transcript", {"text": phrase})
                await send(writer, "synthesize", {"text": phrase, "voice": {"name": phrase}})
                await send(writer, "run-pipeline", {"name": phrase})
                await sync(reader, writer)
                writer.close()
                return sat, seen
        sat, seen = run(go())
        dump = json.dumps([vars(sat).get("records"), sat.counts, seen], default=repr)
        self.assertNotIn("private", dump)
        self.assertNotIn("Kitchen", dump)
        self.assertEqual(sorted(sat.counts), ["ping", "run-pipeline", "synthesize", "transcript"])

    def test_odd_type_names_are_recorded_as_unknown(self):
        async def go():
            async with satellite() as sat:
                reader, writer = await connect(sat)
                for odd in ("../../etc/passwd", "x" * 100, "UPPER", "", "with space", "ünï", "a\nb", None, 5, ["x"]):
                    line = json.dumps({"type": odd}).encode() + b"\n"
                    writer.write(line)
                await writer.drain()
                await sync(reader, writer)
                writer.close()
                return sat
        sat = run(go())
        self.assertEqual(sat.counts.get("unknown"), 10)
        self.assertNotIn("etc", json.dumps(sat.records))


class AdvertisingCases(unittest.TestCase):
    def test_the_advertiser_gets_the_fixed_name_and_the_real_port_and_is_stopped(self):
        stub = StubAdvertiser()

        async def go():
            async with satellite(advertiser=stub, advertise_ip="example-address") as sat:
                return sat.port, list(stub.started)
        port, started = run(go())
        self.assertEqual(started, [(fs.NAME, "example-address", port)])
        self.assertEqual(stub.stopped, 1)
        self.assertEqual(fs.NAME, "mosaico-spike")
        self.assertEqual(fs.SERVICE_TYPE, "_wyoming._tcp.local.")

    def test_nothing_is_advertised_without_an_advertiser(self):
        async def go():
            async with satellite() as sat:
                return sat._advertiser
        self.assertIsNone(run(go()))

    def test_main_with_no_advertise_never_touches_zeroconf(self):
        out = io.StringIO()
        args = mock.Mock(bind=LOOP, port=0, name=fs.NAME, advertise_ip=None, no_advertise=True)

        async def go():
            with contextlib.redirect_stdout(out):
                await asyncio.wait_for(fs._run(args), 0.5)
        with self.assertRaises(asyncio.TimeoutError):
            asyncio.run(go())
        self.assertIn("not advertising", out.getvalue())
        self.assertIn("message types seen", out.getvalue())
        self.assertNotIn("zeroconf", sys.modules)

    def test_the_advertise_address_is_detected_without_sending_anything(self):
        sockets = []

        class Probe:
            def __init__(self, *a, **k):
                sockets.append(self)
                self.sent = 0

            def connect(self, address):
                self.address = address

            def getsockname(self):
                return (".".join(("10", "0", "0", "5")), 1234)

            def close(self):
                pass

            def sendto(self, *a):
                self.sent += 1

            send = sendto
        with mock.patch.object(fs.socket, "socket", Probe):
            ip = fs.detect_ip()
        self.assertEqual(ip, ".".join(("10", "0", "0", "5")))
        self.assertEqual(sockets[0].sent, 0)
        self.assertEqual(sockets[0].address[0], fs.MDNS_GROUP)

    def test_help_exits_cleanly(self):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as caught:
            fs.main(["--help"])
        self.assertEqual(caught.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
