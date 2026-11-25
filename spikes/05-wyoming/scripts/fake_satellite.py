#!/usr/bin/env python3
"""Host fake Wyoming satellite for spike S5, stage 1 (D-05, T-01-65).

Run it with the Home Assistant venv (wyoming 1.10.2, zeroconf):

  .local/venv-ha/bin/python spikes/05-wyoming/scripts/fake_satellite.py

It listens on TCP, answers `describe` with an `info` message whose satellite section has a
fixed name and `installed: true` (what Home Assistant's Wyoming integration needs before it
offers the device), answers `ping` with `pong`, answers `audio-stop` with `played`, and
records which message types Home Assistant sends and when. It advertises
`_wyoming._tcp.local.` through mDNS under a fixed instance name so Home Assistant can
discover it.

What it never does
  * record audio: `audio-chunk` payloads are read in small pieces, counted and thrown away,
    never held, never written; the module opens no file at all;
  * keep or print message contents: only the message type (checked against a safe shape),
    a relative time and counts are kept; peers and addresses are not logged;
  * trust the peer: header lines, data and payloads are size-bounded, a bad frame closes
    the connection;
  * advertise unless asked to: tests pass a stub advertiser, so nothing is announced on a
    network when they run.

The wyoming 1.10.2 `Satellite` info has no `model` field, so the description says what
this is. There is no volume message in that library; any type the satellite does not know
is only recorded.
"""
import argparse
import asyncio
import json
import re
import socket
import sys
import time

from wyoming.event import Event, async_write_event
from wyoming.info import Attribution, Info, Satellite
from wyoming.ping import Pong
from wyoming.snd import Played

NAME = "mosaico-spike"
SERVICE_TYPE = "_wyoming._tcp.local."
DEFAULT_PORT = 10700
VERSION = "0.0.1"
DESCRIPTION = "mosaico-assist protocol spike: no audio is recorded, played or kept"

MAX_HEADER = 64 * 1024
MAX_DATA = 64 * 1024
MAX_PAYLOAD = 4 * 1024 * 1024
DISCARD_STEP = 16 * 1024
READ_TIMEOUT_S = 10.0
MAX_RECORDS = 10000
MDNS_GROUP = socket.inet_ntoa(bytes((224, 0, 0, 251)))  # the mDNS multicast group
_TYPE_SHAPE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")


def build_info(name=NAME):
    """The `info` event: a satellite section and nothing else."""
    satellite = Satellite(
        name=name, attribution=Attribution(name="mosaico-assist", url=""), installed=True,
        description=DESCRIPTION, version=VERSION, area=None, has_vad=False,
        active_wake_words=[], max_active_wake_words=1, supports_trigger=False)
    return Info(satellite=satellite).event()


class ZeroconfAdvertiser:
    """mDNS registration of `_wyoming._tcp.local.` (imports zeroconf only when used)."""

    def __init__(self):
        self._zc = None
        self._info = None

    async def start(self, name, ip, port):
        from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf
        self._info = AsyncServiceInfo(
            SERVICE_TYPE, "%s.%s" % (name, SERVICE_TYPE),
            addresses=[socket.inet_aton(ip)], port=port)
        self._zc = AsyncZeroconf()
        await self._zc.async_register_service(self._info)

    async def stop(self):
        if self._zc is not None:
            await self._zc.async_unregister_service(self._info)
            await self._zc.async_close()
            self._zc = None


def detect_ip():
    """The address of the interface that leads to the multicast group. A UDP socket
    connect sends nothing; it only makes the kernel pick the interface."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((MDNS_GROUP, 1))
        return sock.getsockname()[0]
    finally:
        sock.close()


class FakeSatellite:
    """The listener. `records` is a list of {"t", "type"}; `counts` maps type to number."""

    def __init__(self, bind="0.0.0.0", port=DEFAULT_PORT, name=NAME, advertiser=None,
                 advertise_ip=None, clock=time.monotonic, on_record=None):
        self.bind, self.port, self.name = bind, port, name
        self.records = []
        self.counts = {}
        self.audio_chunks = 0
        self.audio_bytes = 0
        self.refused = 0
        self._advertiser = advertiser
        self._advertise_ip = advertise_ip
        self._clock = clock
        self._on_record = on_record
        self._t0 = None
        self._server = None
        self._writers = set()

    async def start(self):
        self._t0 = self._clock()
        self._server = await asyncio.start_server(
            self._handle, self.bind, self.port, limit=MAX_HEADER)
        self.port = self._server.sockets[0].getsockname()[1]
        if self._advertiser is not None:
            await self._advertiser.start(self.name, self._advertise_ip or self.bind, self.port)

    async def stop(self):
        if self._advertiser is not None:
            await self._advertiser.stop()
        if self._server is not None:
            self._server.close()
            for writer in list(self._writers):
                writer.close()  # wait_closed() waits for open connections
            await self._server.wait_closed()
            self._server = None

    # ------------------------------------------------------------------- internals

    def _note(self, event_type):
        safe = event_type if type(event_type) is str and _TYPE_SHAPE.match(event_type) else "unknown"
        self.counts[safe] = self.counts.get(safe, 0) + 1
        if len(self.records) < MAX_RECORDS:
            record = {"t": round(self._clock() - self._t0, 3), "type": safe}
            self.records.append(record)
            if self._on_record is not None:
                self._on_record(record)
        return safe

    async def _discard(self, reader, length):
        """Read `length` payload bytes in small steps and keep nothing but the count."""
        left = length
        while left > 0:
            step = await asyncio.wait_for(reader.readexactly(min(left, DISCARD_STEP)), READ_TIMEOUT_S)
            left -= len(step)
        return length

    async def _read_event(self, reader):
        """(type, data dict) of the next event, or None at the end. Raises ValueError for a
        frame that is malformed or too large."""
        line = await reader.readline()  # raises ValueError beyond MAX_HEADER
        if not line:
            return None
        header = json.loads(line)
        if type(header) is not dict:
            raise ValueError("header is not an object")
        event_type = header.get("type")
        data = header.get("data") if type(header.get("data")) is dict else {}
        data_length, payload_length = header.get("data_length", 0), header.get("payload_length", 0)
        for value, limit in ((data_length, MAX_DATA), (payload_length, MAX_PAYLOAD)):
            if type(value) is not int or not 0 <= value <= limit:
                raise ValueError("length out of range")
        if data_length:
            raw = await asyncio.wait_for(reader.readexactly(data_length), READ_TIMEOUT_S)
            try:
                extra = json.loads(raw)
                if type(extra) is dict:
                    data = dict(data, **extra)
            except ValueError:
                pass
        if payload_length:
            if event_type == "audio-chunk":
                self.audio_chunks += 1
                self.audio_bytes += payload_length
            await self._discard(reader, payload_length)
        elif event_type == "audio-chunk":
            self.audio_chunks += 1
        return event_type, data

    async def _handle(self, reader, writer):
        self._writers.add(writer)
        try:
            while True:
                try:
                    item = await self._read_event(reader)
                except (ValueError, RecursionError, asyncio.IncompleteReadError,
                        asyncio.TimeoutError):
                    self.refused += 1
                    return
                if item is None:
                    return
                event_type, data = item
                safe = self._note(event_type)
                if safe == "describe":
                    await async_write_event(build_info(self.name), writer)
                elif safe == "ping":
                    text = data.get("text")
                    await async_write_event(
                        Pong(text=text if type(text) is str and len(text) <= 200 else None).event(),
                        writer)
                elif safe == "audio-stop":
                    await async_write_event(Played().event(), writer)
        except (ConnectionError, OSError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass


async def _run(args):
    advertiser, ip = None, None
    if not args.no_advertise:
        ip = args.advertise_ip or detect_ip()
        advertiser = ZeroconfAdvertiser()

    def show(record):
        print("t=%.3f %s" % (record["t"], record["type"]), flush=True)

    satellite = FakeSatellite(args.bind, args.port, args.name, advertiser, ip, on_record=show)
    await satellite.start()
    print("fake satellite %r listening on port %d; %s" % (
        satellite.name, satellite.port,
        "advertising %s" % SERVICE_TYPE if advertiser else "not advertising"), flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await satellite.stop()
        print("message types seen: %s; audio chunks discarded: %d; frames refused: %d" % (
            json.dumps(satellite.counts, sort_keys=True), satellite.audio_chunks,
            satellite.refused), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Fake Wyoming satellite (no audio is kept).")
    parser.add_argument("--bind", default="0.0.0.0", help="address to listen on")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--name", default=NAME, help="satellite name and mDNS instance name")
    parser.add_argument("--advertise-ip", help="address to put in the mDNS record (default: detected)")
    parser.add_argument("--no-advertise", action="store_true", help="do not announce on mDNS")
    args = parser.parse_args(argv)
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
