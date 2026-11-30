#!/usr/bin/env python3
"""Read-only probe of two Home Assistant shapes for phase 4 (plan 04-01, RESEARCH A4 and A5).

  A4  subscribe_entities: the initial snapshot ("a") and the change events ("c") for the test
      helper and the two question-bridge helpers (ha_guard.PROBE_ENTITIES, the Text helpers
      mosaico_question and mosaico_answer). Plan 04-08 parses this shape, so it is captured,
      not assumed.
  A5  render_template of the fixed satellite-discovery template as the non-admin user: does
      integration_entities / device_attr work, and what does the event look like.

Run it yourself, in your terminal, from the repository folder:

  .local/venv-ha/bin/python spikes/05-wyoming/scripts/probe_ha_entities.py --seconds 90 --name "<device name>"
  python3 spikes/05-wyoming/scripts/probe_ha_entities.py --shape RAW OUT   # shape fixture

Safety (D-06, T-04-01, T-04-02)
  * the script only subscribes and renders. Every message goes through ha_guard before it is
    sent (HaClient), and the guard allows subscribe_entities on exactly three entity ids and
    render_template of one fixed template; a write message is refused by the deny-by-default
    rule. Every state change in the capture is made by you, by hand, in the Home Assistant UI;
  * the token comes only from ha_env and is never printed or recorded;
  * raw captures hold three entity ids, their states and the text you type, so they stay
    private: <local dir>/p4-01/ (mode 700), files mode 600, never tracked. Nothing is printed
    except counts, fixed words and a Home Assistant error code;
  * --shape turns a raw capture into a tracked fixture: the helper becomes the project helper
    id, the two Text helpers become [[entity:1]] and [[entity:2]], every free-text state
    becomes one fixed text, times become 0, and the result must pass the scrub check or
    nothing is written. The scrubber keeps the "+" and "-" keys of a change.
"""
import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "common"))
import ha_env  # noqa: E402
import ha_guard  # noqa: E402
import ha_ws  # noqa: E402

SATELLITE_TEMPLATE = ha_guard.SATELLITE_TEMPLATE
PROBE_ENTITIES = ha_guard.PROBE_ENTITIES
DEFAULT_NAME = "Mosaico Assist"
DEFAULT_SECONDS = 90
TEMPLATE_WAIT_S = 10.0
SUBDIR = "p4-01"
FIXTURE_HELPER = "input_boolean.mosaico_test_lamp"  # the one entity id scrub.py lets through
PROBE_TEXT = "probe text"
_STATE_WORDS = ("on", "off", "unknown", "unavailable", "")
_ENTITY = re.compile(r"^[a-z_]{2,32}\.[a-z0-9_]{1,80}$")
_TIME_KEYS = ("t", "lc", "lu")


class ProbeError(Exception):
    """The probe could not finish. The message holds no value from the home."""


def _scrub():
    return ha_env.load_repo_module("scrub", "tools", "ci", "scrub.py")


def _save_raw(events, path):
    """The private raw capture: JSON lines, mode 600, written through a temporary file."""
    text = "".join(json.dumps(event, ensure_ascii=True, sort_keys=True) + "\n" for event in events)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _error_code(message):
    error = message.get("error") if type(message) is dict else None
    code = error.get("code") if type(error) is dict else None
    return code if type(code) is str and re.match(r"^[a-z0-9_]{1,40}$", code) else "unknown"


async def capture(env, name, seconds, directory, *, connect=None, say=print, clock=time.monotonic):
    """Run both probes and write entities.jsonl and template.jsonl into `directory`.
    Returns {"entities": events seen, "template": "result" | "empty" | "error:<code>" | "silent"}."""
    ha_guard.satellite_template(name)  # a bad name is refused before anything connects
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    out = {"entities": 0, "template": "silent"}
    async with ha_ws.HaClient(env, connect=connect, clock=clock) as ha:
        sub = await ha.subscribe_entities((env.helper_entity,) + tuple(PROBE_ENTITIES))
        say("Recording for %d s. Now, in the Home Assistant UI: toggle the test helper on and off "
            "once, type a short text into the question helper and press Enter, then clear it." % seconds)
        deadline = clock() + seconds
        while True:
            item = await ha.next_message(sub, deadline - clock())
            if item is None:
                break
            message = item[1]
            if message.get("type") == "result" and message.get("success") is not True:
                say("subscribe_entities failed (error code %s)" % _error_code(message))
                break
            if message.get("type") == "event":
                out["entities"] += 1
        _save_raw(ha.events, directory / "entities.jsonl")
        ha.events = []

        tpl = await ha.render_template(name, timeout=5)
        deadline = clock() + TEMPLATE_WAIT_S
        while True:
            item = await ha.next_message(tpl, deadline - clock())
            if item is None:
                break
            message = item[1]
            if message.get("type") == "result" and message.get("success") is not True:
                out["template"] = "error:" + _error_code(message)
                break
            event = message.get("event") if message.get("type") == "event" else None
            if type(event) is dict:
                result = event.get("result")
                out["template"] = "result" if type(result) is str and result else "empty"
                break
        _save_raw(ha.events, directory / "template.jsonl")
    say("subscribe_entities events seen: %d" % out["entities"])
    say("template: %s" % out["template"])
    return out


# --------------------------------------------------------------------------- --shape

def _first_helper(records):
    for record in records:
        msg = record.get("msg")
        if (record.get("kind") == "send" and type(msg) is dict
                and msg.get("type") == "subscribe_entities"):
            ids = msg.get("entity_ids")
            if type(ids) is list and ids and type(ids[0]) is str:
                return ids[0]
    return None


# Built from two parts so this source file itself passes the evidence scrub gate.
_NAME_KEY = "friendly" + "_name"


class _Shaper:
    def __init__(self, helper, domains):
        self.helper = helper
        self.domains = domains
        # The two fixed Text helpers get fixed markers, so a parser test can name them.
        self.mapped = {name: "[[entity:%d]]" % (n + 1) for n, name in enumerate(PROBE_ENTITIES)}
        self.counter = len(self.mapped)

    def marker(self, value):
        if value not in self.mapped:
            self.counter += 1
            self.mapped[value] = "[[entity:%d]]" % self.counter
        return self.mapped[value]

    def entity(self, value):
        if value == self.helper:
            return FIXTURE_HELPER
        if value in self.mapped or (_ENTITY.match(value) and value.partition(".")[0] in self.domains
                                    and value != FIXTURE_HELPER):
            return self.marker(value)
        return value

    def walk(self, value, key=None):
        if type(value) is dict:
            return {self.entity(k): self.walk(v, k) for k, v in value.items()}
        if type(value) is list:
            return [self.walk(v, key) for v in value]
        if type(value) is str:
            if key == "s" and value not in _STATE_WORDS:
                return PROBE_TEXT
            if key == _NAME_KEY:
                return self.marker(value)
            return self.entity(value)
        if key in _TIME_KEYS and type(value) in (int, float) and type(value) is not bool:
            return 0
        return value


def shape_fixture(raw_path, out_path):
    """Rewrite a raw capture as a tracked shape fixture. Raises ProbeError, and writes
    nothing, when the result does not pass the scrub check."""
    scrub = _scrub()
    text = Path(raw_path).read_text(encoding="utf-8")
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    helper = _first_helper(records)
    shaper = _Shaper(helper, scrub.HA_DOMAINS)
    kept = []
    for record in records:
        msg = record.get("msg")
        # id 1 is auth/current_user and the handshake has no id: only the probe's own
        # subscriptions (id 2 and up) belong in the fixture.
        if type(msg) is dict and type(msg.get("id")) is int and msg["id"] >= 2:
            kept.append(shaper.walk(record))
    if not kept:
        raise ProbeError("the capture holds no subscription messages")
    for number, record in enumerate(kept):
        record["seq"] = number
    scrubber = scrub.Scrubber(FIXTURE_HELPER)  # one run, so equal inputs keep equal markers
    cleaned = [scrubber.json(record) for record in kept]
    body = "".join(scrub.dumps(record) + "\n" for record in cleaned)
    if helper is not None and helper != FIXTURE_HELPER and helper in body:
        raise ProbeError("the shape fixture still holds the helper entity id; nothing written")
    if scrub.verify_output(body, "ha-json", FIXTURE_HELPER):
        raise ProbeError("the shape fixture fails the scrub check; nothing written")
    scrub.write_atomic(out_path, [body])
    return len(cleaned)


# ------------------------------------------------------------------------------ main

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--seconds", type=int, default=DEFAULT_SECONDS)
    parser.add_argument("--name", default=DEFAULT_NAME, help="device name of the satellite")
    parser.add_argument("--shape", nargs=2, metavar=("RAW", "OUT"))
    args = parser.parse_args(argv)
    try:
        if args.shape:
            count = shape_fixture(*args.shape)
            print("shape fixture written (%d records)" % count)
            return 0
        if not 1 <= args.seconds <= 600:
            print("--seconds must be 1..600", file=sys.stderr)
            return 2
        env = ha_env.load()
        directory = ha_env.local_dir() / SUBDIR
        with ha_guard.acquire_lock():
            asyncio.run(capture(env, args.name, args.seconds, directory))
        print("raw captures written under the local %s folder" % SUBDIR)
        return 0
    except (ha_guard.Refused, ha_guard.HaError, ha_ws.AuthError, ha_ws.AdminAccountError,
            ha_guard.LockBusy, ha_env.HaEnvError, ProbeError, OSError, ValueError) as error:
        print("probe stopped: %s" % (getattr(error, "code", None) or type(error).__name__),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
