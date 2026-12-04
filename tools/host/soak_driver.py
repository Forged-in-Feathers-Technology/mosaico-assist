#!/usr/bin/env python3
"""Drive the one-hour presence soak (Phase 4 SC5, PRES-04). Run by the user, never by CI.

The soak needs a mix of load while the camera and presence run. The device marks its own
memory (CONFIG_MA_SOAK_MARKS, one MAMEM line a minute; soak marks exist only in bench builds:
`tools/host/docker_build.sh LABEL --profile tools/cmake/profiles/bench.cmake`); this script supplies the schedule:

  - every --screen-every minutes (default 6) it posts one web-chat message to the device that
    asks the agent for a list screen (POST /api/webim/sessions once, then POST /api/webim/send
    with {session, client_message_id, text}, the shape the web page itself uses)
  - it prints a timed checklist of what the user does by hand: a spoken turn every 5 minutes,
    a Home Assistant announcement every 8 minutes, a spoken timer at minute 10 and 35, and a
    face to the camera shown or hidden every 3 minutes

Each action is printed with a monotonic timestamp (mm:ss since the start). The script contacts
only the device URL it is given and nothing else. Capture the board log in another terminal
(`idf.py monitor` or `cat /dev/ttyACM0`) and judge it with tools/ci/check_soak.py.

  soak_driver.py --device http://<device-address> [--minutes 60] [--screen-every 6]

--time-scale N runs the schedule N times faster than real time; it exists for the unit test.

Exit codes: 0 every screen request was accepted, 1 at least one failed, 64 bad command line.
Standard library only.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

EXIT_OK, EXIT_SEND_FAILED, EXIT_USAGE = 0, 1, 64

TIMEOUT_S = 15.0
SCREEN_TEXT = "Show me a list screen with three items: milk, bread and eggs."

SPOKEN_EVERY_MIN = 5
ANNOUNCE_EVERY_MIN = 8
TIMER_AT_MIN = (10, 35)
FACE_EVERY_MIN = 3


def build_schedule(minutes, screen_every):
    """[(minute, kind, text)] sorted by time. kind is `screen` (the script posts it) or
    `todo` (the user does it)."""
    events = []
    t = screen_every
    while t <= minutes + 1e-9:
        events.append((t, "screen", SCREEN_TEXT))
        t += screen_every
    for m in range(SPOKEN_EVERY_MIN, int(minutes) + 1, SPOKEN_EVERY_MIN):
        events.append((m, "todo", "SAY a turn to the satellite (wake word, then a question)"))
    for m in range(ANNOUNCE_EVERY_MIN, int(minutes) + 1, ANNOUNCE_EVERY_MIN):
        events.append((m, "todo", "TRIGGER a Home Assistant announcement to the satellite"))
    for m in TIMER_AT_MIN:
        if m <= minutes:
            events.append((m, "todo", "SAY: set a timer for one minute"))
    for k, m in enumerate(range(FACE_EVERY_MIN, int(minutes) + 1, FACE_EVERY_MIN)):
        verb = "SHOW your face to the camera" if k % 2 == 0 else "HIDE your face from the camera"
        events.append((m, "todo", verb))
    return sorted(events, key=lambda e: (e[0], e[1] != "screen"))


def post_json(url, body):
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        raw = response.read()
        return response.status, (json.loads(raw) if raw else {})


def stamp(start):
    elapsed = int(time.monotonic() - start)
    return "[%02d:%02d]" % (elapsed // 60, elapsed % 60)


def run(device, minutes, screen_every, scale=1.0, out=sys.stdout):
    base = device.rstrip("/")
    events = build_schedule(minutes, screen_every)
    out.write("soak schedule: %g minutes, %d steps, screen request every %g min\n"
              % (minutes, len(events), screen_every))
    for minute, kind, text in events:
        out.write("  minute %5.1f  %s  %s\n" % (minute, "AUTO" if kind == "screen" else "YOU ", text))
    out.flush()
    start = time.monotonic()
    session, failures, sent = None, 0, 0
    for minute, kind, text in events:
        wait = start + minute * 60.0 / scale - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        if kind != "screen":
            out.write("%s YOU: %s\n" % (stamp(start), text))
            out.flush()
            continue
        try:
            if session is None:
                _, created = post_json(base + "/api/webim/sessions", {})
                session = created["session"]
            status, _ = post_json(base + "/api/webim/send", {
                "session": session, "client_message_id": uuid.uuid4().hex, "text": text,
                "files": []})
            sent += 1
            out.write("%s AUTO: screen request sent (HTTP %d)\n" % (stamp(start), status))
        except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
            failures += 1
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
            out.write("%s AUTO: screen request FAILED: %s\n" % (stamp(start), exc))
        out.flush()
    out.write("done: %d screen requests sent, %d failed\n" % (sent, failures))
    return EXIT_SEND_FAILED if failures else EXIT_OK


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("soak_driver: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    ap = _Parser(prog="soak_driver.py", description="Drive the one-hour presence soak.")
    ap.add_argument("--device", required=True, metavar="URL",
                    help="the device's web address, e.g. http://192.0.2.10")
    ap.add_argument("--minutes", type=float, default=60.0, help="soak length (60)")
    ap.add_argument("--screen-every", type=float, default=6.0, metavar="MIN",
                    help="minutes between screen requests (6)")
    ap.add_argument("--time-scale", type=float, default=1.0, help="run N times faster (tests only)")
    args = ap.parse_args(argv)
    parts = urllib.parse.urlsplit(args.device)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        ap.error("--device must be an http or https URL with a host")
    if args.minutes <= 0 or args.screen_every <= 0 or args.time_scale <= 0:
        ap.error("--minutes, --screen-every and --time-scale must be positive")
    return run(args.device, args.minutes, args.screen_every, args.time_scale)


if __name__ == "__main__":
    sys.exit(main())
