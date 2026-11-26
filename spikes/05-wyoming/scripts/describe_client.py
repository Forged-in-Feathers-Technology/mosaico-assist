#!/usr/bin/env python3
"""Host client for spike S5, stage 2 (plan 01-14): talks to the device's Wyoming server the way
Home Assistant would, but is not Home Assistant. Run it with the Home Assistant venv (wyoming 1.10.2):

  .local/venv-ha/bin/python spikes/05-wyoming/scripts/describe_client.py --host HOST [--port 10700]

HOST is given on the command line by the user (the router's client list or the neighbour table
shows it); no address is stored in the repository and none is printed. The client sends `describe`
and checks the `info` answer: a satellite section with `installed: true` and the expected name. It
then sends `ping` with a short text and checks that `pong` echoes it. It prints the round-trip times
in milliseconds and `PASS` or the first failed check, and exits 0 only on PASS.
"""
import argparse
import asyncio
import sys
import time

from wyoming.event import async_read_event, async_write_event
from wyoming.info import Describe, Info
from wyoming.ping import Ping, Pong

NAME = "mosaico-spike-device"
PING_TEXT = "spike-s5"
TIMEOUT_S = 10.0


async def run(host, port, name, count):
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), TIMEOUT_S)
    try:
        times = []
        for _ in range(count):
            started = time.monotonic()
            await async_write_event(Describe().event(), writer)
            event = await asyncio.wait_for(async_read_event(reader), TIMEOUT_S)
            times.append((time.monotonic() - started) * 1000)
            if event is None or not Info.is_type(event.type):
                return "describe was not answered with info"
            satellite = Info.from_event(event).satellite
            if satellite is None:
                return "info has no satellite section"
            if satellite.installed is not True:
                return "satellite.installed is not true"
            if satellite.name != name:
                return "satellite name does not match"
        started = time.monotonic()
        await async_write_event(Ping(text=PING_TEXT).event(), writer)
        event = await asyncio.wait_for(async_read_event(reader), TIMEOUT_S)
        ping_ms = (time.monotonic() - started) * 1000
        if event is None or not Pong.is_type(event.type) or Pong.from_event(event).text != PING_TEXT:
            return "ping was not answered with a matching pong"
        print("describe_round_trip_ms=%s ping_round_trip_ms=%.1f" % (
            ",".join("%.1f" % t for t in times), ping_ms))
        return None
    finally:
        writer.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Describe/ping check of the device Wyoming server.")
    parser.add_argument("--host", required=True, help="device address (not stored, not printed)")
    parser.add_argument("--port", type=int, default=10700)
    parser.add_argument("--name", default=NAME, help="expected satellite name")
    parser.add_argument("--count", type=int, default=3, help="describe repetitions on one connection")
    args = parser.parse_args(argv)
    try:
        failure = asyncio.run(run(args.host, args.port, args.name, args.count))
    except (OSError, asyncio.TimeoutError) as err:
        failure = "no answer (%s)" % type(err).__name__
    if failure:
        print("FAIL: %s" % failure)
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
