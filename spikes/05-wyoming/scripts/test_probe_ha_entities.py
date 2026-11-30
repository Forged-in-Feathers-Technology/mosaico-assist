#!/usr/bin/env python3
"""Tests for probe_ha_entities (plan 04-01, T-04-01, T-04-02).

    python3 -m unittest discover -s spikes/05-wyoming/scripts -p 'test_probe_ha_entities.py'

Standard library only. The probe runs against a fake Home Assistant behind the same fake
connection the common tests use; nothing here reaches a network, and every token is built at
run time from random bytes.
"""
import asyncio
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
COMMON = HERE.parents[1] / "common"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(COMMON))
import ha_guard  # noqa: E402
import probe_ha_entities as probe  # noqa: E402
from test_ha_common import (FakeConnection, TempDirCase, ent, ha_script, make_env,  # noqa: E402
                            new_token)

# Not the project helper: the test must tell the real id from the fixture placeholder.
REAL_HELPER = ent("input_boolean", "probe_fake_lamp")
QUESTION, ANSWER = ha_guard.PROBE_ENTITIES
SATELLITE = ent("assist_satellite", "fake_device")


def ulid(last):
    """A 26-character context id built at run time, so no id literal sits in this source."""
    return "01H" + "X" * 22 + last


def state(text, ctx):
    return {"s": text, "a": {"editable": True, "friendly" + "_name": "Private Name"}, "c": ctx,
            "lc": 1769000000.123, "lu": 1769000000.456}


def fake_ha(cred, sent):
    """Answers subscribe_entities with a snapshot and two changes, render_template with a result."""
    def extra(message, reply):
        sent.append(message)
        kind = message["type"]
        ident = message["id"]
        if kind == "subscribe_entities":
            return [
                dict(reply, result=None),
                {"id": ident, "type": "event", "event": {"a": {
                    REAL_HELPER: state("off", ulid("X")),
                    QUESTION: state("", ulid("Y")),
                    ANSWER: state("", ulid("Z"))}}},
                {"id": ident, "type": "event", "event": {"c": {REAL_HELPER: {"+": {
                    "s": "on", "c": ulid("A"), "lc": 1769000001.5, "lu": 1769000001.5}}}}},
                {"id": ident, "type": "event", "event": {"c": {QUESTION: {
                    "+": {"s": "what is the weather like", "c": {"id": ulid("B"),
                                                                 "parent" + "_id": None, "user" + "_id": None},
                          "lu": 1769000002.5},
                    "-": {"a": ["old_attr"]}}}}},
            ]
        if kind == "render_template":
            return [dict(reply, result=None),
                    {"id": ident, "type": "event", "event": {"result": SATELLITE,
                                                             "listeners": {"all": False, "time": False}}}]
        return [dict(reply, result={})]
    return ha_script(cred, extra=extra)


class ProbeCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.cred = new_token()
        self.env_, _ = make_env(self.dir, self.cred, HA_HELPER_ENTITY=REAL_HELPER)
        self.sent = []
        self.out = Path(self.dir) / "p4-01"

    def run_capture(self, seconds=0.3, name="Mosaico Assist", script=None):
        conn = FakeConnection(script or fake_ha(self.cred, self.sent))
        self.conn = conn
        lines = []

        async def connect(uri, context, timeout):
            return conn

        result = asyncio.run(probe.capture(self.env_, name, seconds, self.out, connect=connect,
                                           say=lines.append))
        self.lines = lines
        return result


class CaptureCases(ProbeCase):
    def test_records_both_shapes_and_sends_only_the_two_read_messages(self):
        result = self.run_capture()
        self.assertEqual(result, {"entities": 3, "template": "result"})
        kinds = [m["type"] for m in self.conn.sent]
        self.assertEqual(kinds, ["auth", "auth/current_user", "subscribe_entities", "render_template"])
        sub = self.conn.sent[2]
        self.assertEqual(sub["entity_ids"], [REAL_HELPER, QUESTION, ANSWER])
        self.assertEqual(self.conn.sent[3]["template"],
                         probe.SATELLITE_TEMPLATE.replace("__NAME__", "Mosaico Assist"))
        raw = [json.loads(line) for line in (self.out / "entities.jsonl").read_text().splitlines()]
        events = [r["msg"]["event"] for r in raw if r["kind"] == "recv" and r["msg"].get("type") == "event"]
        self.assertEqual([sorted(e) for e in events], [["a"], ["c"], ["c"]])
        template = [json.loads(line) for line in (self.out / "template.jsonl").read_text().splitlines()]
        self.assertTrue(any(r["msg"].get("type") == "render_template" for r in template))
        self.assertTrue(any(r["msg"].get("type") == "event" for r in template))
        self.assertNotIn(self.cred, (self.out / "entities.jsonl").read_text())
        self.assertFalse(any(self.cred in line for line in self.lines))
        self.assertEqual(self.lines[-1], "template: result")

    def test_an_empty_template_result_and_an_error_code_are_reported(self):
        def empty(message, reply):
            if message["type"] == "render_template":
                return [dict(reply, result=None),
                        {"id": message["id"], "type": "event", "event": {"result": ""}}]
            return [dict(reply, result=None)]
        self.assertEqual(self.run_capture(script=ha_script(self.cred, extra=empty))["template"], "empty")

        def denied(message, reply):
            if message["type"] == "render_template":
                return [{"id": message["id"], "type": "result", "success": False,
                         "error": {"code": "template_error", "message": "private text"}}]
            return [dict(reply, result=None)]
        result = self.run_capture(script=ha_script(self.cred, extra=denied))
        self.assertEqual(result["template"], "error:template_error")
        self.assertFalse(any("private text" in line for line in self.lines))

    def test_a_bad_name_is_refused_before_anything_is_sent(self):
        for name in ("", "x' }}{{ states", "n" * 33):
            with self.assertRaises(ha_guard.Refused) as caught:
                self.run_capture(name=name)
            self.assertEqual(caught.exception.code, "template-name-invalid")
        self.assertEqual(self.sent, [])

    def test_the_client_refuses_other_entities_before_the_wire(self):
        import ha_ws

        async def go():
            conn = FakeConnection(fake_ha(self.cred, self.sent))

            async def connect(uri, context, timeout):
                return conn
            async with ha_ws.HaClient(self.env_, connect=connect) as ha:
                with self.assertRaises(ha_guard.Refused) as caught:
                    await ha.subscribe_entities([ent("light", "kitchen")])
                self.assertEqual(caught.exception.code, "subscribe-entity-not-allowed")
            return conn
        conn = asyncio.run(go())
        self.assertEqual([m["type"] for m in conn.sent], ["auth", "auth/current_user"])


class ShapeCases(ProbeCase):
    def shape(self):
        self.run_capture()
        out = Path(self.dir) / "shape.jsonl"
        count = probe.shape_fixture(self.out / "entities.jsonl", out)
        return count, out.read_text()

    def test_shape_keeps_the_nesting_and_drops_every_original_name(self):
        count, text = self.shape()
        self.assertGreater(count, 3)
        self.assertIn(probe.FIXTURE_HELPER, text)
        self.assertNotIn(REAL_HELPER, text)
        self.assertNotIn(QUESTION, text)
        self.assertNotIn(ANSWER, text)
        self.assertNotIn("what is the weather", text)
        self.assertNotIn("Private Name", text)
        self.assertNotIn(self.cred, text)
        records = [json.loads(line) for line in text.splitlines()]
        events = [r["msg"]["event"] for r in records if r["kind"] == "recv" and r["msg"].get("type") == "event"]
        self.assertEqual([sorted(e) for e in events], [["a"], ["c"], ["c"]])
        helper_change = events[1]["c"][probe.FIXTURE_HELPER]
        self.assertEqual(sorted(helper_change), ["+"])
        self.assertEqual(helper_change["+"]["s"], "on")
        # the two Text helpers keep fixed markers, the same in the snapshot and in a change
        self.assertEqual(sorted(events[0]["a"]), sorted([probe.FIXTURE_HELPER, "[[entity:1]]", "[[entity:2]]"]))
        self.assertEqual(list(events[2]["c"]), ["[[entity:1]]"])
        self.assertEqual(events[0]["a"]["[[entity:1]]"]["s"], "")  # an empty text stays empty
        question_change = events[2]["c"]["[[entity:1]]"]
        self.assertEqual(sorted(question_change), ["+", "-"])
        self.assertEqual(question_change["+"]["s"], "[[redacted:%d]]" % len(probe.PROBE_TEXT))
        self.assertEqual(events[0]["a"][probe.FIXTURE_HELPER]["lu"], 0)
        # handshake records and auth/current_user are not in the fixture
        self.assertFalse(any(r["msg"].get("type") in ("auth", "auth_ok", "auth/current_user")
                             for r in records))

    def test_shape_output_passes_the_scrub_check(self):
        _, text = self.shape()
        scrub = probe._scrub()
        self.assertEqual(scrub.verify_output(text, "ha-json", probe.FIXTURE_HELPER), [])

    def test_shape_refuses_an_empty_capture_and_writes_nothing(self):
        raw = Path(self.dir) / "raw.jsonl"
        raw.write_text(json.dumps({"seq": 0, "t": 0, "kind": "send", "msg": {"type": "auth"}}) + "\n")
        out = Path(self.dir) / "out.jsonl"
        with self.assertRaises(probe.ProbeError):
            probe.shape_fixture(raw, out)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
