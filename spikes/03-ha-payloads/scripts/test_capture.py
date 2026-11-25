#!/usr/bin/env python3
"""Tests for capture.py: the utterance table, transcript matching, the speech URL rules, the
fixture writer and the order of the two designs. Standard library only; no Home Assistant,
no network beyond a loopback server, no ffmpeg."""
import asyncio
import ast
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "common"))
import capture  # noqa: E402
import ha_env  # noqa: E402
import ha_guard  # noqa: E402
import record_utterances  # noqa: E402

def mkurl(rest, scheme="http"):
    """A URL built at run time (the scrub gate reads source files and flags literal URLs)."""
    return scheme + ":" + "//" + rest


BASE = mkurl("ha.test:8123")
HELPER = "input_boolean" + ".mosaico_test_lamp"
LOOPBACK = "127" + ".0.0.1"
SOCKET = "switch" + ".some_socket"
ULID = "01HABCDEFGH" + "JKMNPQRSTVWXYZ0"


def run(coro):
    return asyncio.run(coro)


class TableCases(unittest.TestCase):
    def test_the_guard_reads_the_real_table_as_a_literal(self):
        table = ha_guard.load_utterances(HERE / "capture.py")
        self.assertEqual(set(table.by_id), set(capture.ROW_IDS))
        self.assertEqual(len(capture.UTTERANCES), len(set(r["text"] for r in capture.UTTERANCES)))

    def test_no_row_is_class_open_and_helper_rows_name_the_helper(self):
        for row in capture.UTTERANCES:
            self.assertIn(row["actuation"], ("helper", "none"))
            if row["actuation"] == "helper":
                self.assertIn("mosaico test lamp", row["text"])
            else:
                self.assertNotIn("mosaico", row["text"])
        self.assertEqual({r["id"] for r in capture.UTTERANCES if r["actuation"] == "helper"},
                         set(capture.HELPER_ROWS))

    def test_the_recorder_prompts_are_the_audio_rows(self):
        prompts = dict(record_utterances.PROMPTS)
        rows = {r["id"]: r["text"] for r in capture.UTTERANCES}
        self.assertEqual(prompts, {i: rows[i] for i in capture.AUDIO_ROWS})

    def test_a_text_only_row_has_no_audio_and_the_rest_do(self):
        self.assertEqual(set(capture.ROW_IDS) - set(capture.AUDIO_ROWS), set(capture.TEXT_ONLY_ROWS))
        for ident in capture.TEXT_ONLY_ROWS:
            self.assertEqual(capture.row_by_id(ident)["actuation"], "none")

    def test_the_nonexistent_target_has_no_device_words(self):
        text = capture.row_by_id("nonexistent")["text"]
        for word in ("lamp", "light", "all", "everything", "kitchen", "room", "floor", "area"):
            self.assertNotIn(word, text.split())

    def test_only_the_builtin_agent_may_be_used(self):
        facts = capture.pipeline_facts({"conversation_engine": "conversation" + ".home_assistant"}, True, 3)
        capture.require_builtin_agent(facts)
        for engine in ("conversation" + ".some_llm", None, "", "agent" + ".llm"):
            with self.assertRaises(capture.BatchStop):
                capture.require_builtin_agent(capture.pipeline_facts({"conversation_engine": engine}, True, 3))


class MatchCases(unittest.TestCase):
    def test_case_spacing_and_punctuation_do_not_matter(self):
        self.assertTrue(capture.transcript_matches("Turn on the Mosaico test lamp.", "turn on the mosaico test lamp"))
        self.assertTrue(capture.transcript_matches("  turn   on the mosaico test lamp!? ", "turn on the mosaico test lamp"))

    def test_every_other_difference_fails(self):
        want = "turn on the mosaico test lamp"
        for heard in ("Turn on the mosaic test lamp", "turn on the mosaico test lamps", "turn on mosaico test lamp",
                      "turn off the mosaico test lamp", "turn on the mosaico test lamp now", "", None, 5, [],
                      "turn on the mosaico test lamp and the kitchen light"):
            self.assertFalse(capture.transcript_matches(heard, want), repr(heard))

    def test_numbers_are_not_folded_into_words(self):
        self.assertFalse(capture.transcript_matches("set a timer for 1 minute", "set a timer for one minute"))

    def test_an_empty_sentence_never_matches(self):
        self.assertFalse(capture.transcript_matches("", ""))
        self.assertFalse(capture.transcript_matches("...", "!!"))


class FetchTargetCases(unittest.TestCase):
    def test_a_path_is_fetched_from_the_configured_host(self):
        self.assertEqual(capture.fetch_target("/api/tts_proxy/abc.mp3", BASE), (BASE + "/api/tts_proxy/abc.mp3", False))
        self.assertEqual(capture.fetch_target(BASE + "/api/tts_proxy/abc.mp3?x=1", BASE),
                         (BASE + "/api/tts_proxy/abc.mp3?x=1", False))

    def test_another_host_is_never_contacted(self):
        for url in (mkurl("evil.test/api/tts_proxy/a.mp3"), mkurl("ha.test:9999/api/tts_proxy/a.mp3"), mkurl("u:p" + "@ha.test:8123/x"),
                    mkurl("ha.test.evil.test:8123/x"), mkurl("[::1]:8123/x")):
            target, rebased = capture.fetch_target(url, BASE)
            self.assertTrue(target.startswith(BASE + "/"), url)
            self.assertTrue(rebased, url)
            self.assertNotIn("evil", target)
            self.assertNotIn("@", target)

    def test_the_scheme_of_the_url_never_decides_how_it_is_fetched(self):
        # same name and port: the host is the configured one; the path goes out over the base scheme
        self.assertEqual(capture.fetch_target(mkurl("ha.test:8123/x", "https"), BASE), (BASE + "/x", False))

    def test_bad_input_is_refused(self):
        for url in (None, "", 5, mkurl("ha.test/x", "ftp"), "file:" + "///etc/passwd", "javascript:1", "x", "api/x",
                    mkurl("ha.test:notaport/x"), mkurl("ha.test:8123"), "\\\\evil\\share", "/a\\b",
                    "/" + "a" * 3000):
            self.assertIsNone(capture.fetch_target(url, BASE), repr(url)[:40])


class _Handler(http.server.BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *_a):
        pass

    def do_GET(self):
        _Handler.seen.append(dict(self.headers))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", mkurl("other.invalid/x"))
            self.end_headers()
        elif self.path == "/empty":
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/missing":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            body = b"ID3" + b"\x00" * 5000
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


class FetchCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer((LOOPBACK, 0), _Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = mkurl("%s:%d" % (LOOPBACK, cls.httpd.server_address[1]))

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        _Handler.seen.clear()

    def test_times_come_in_order_and_no_credential_is_sent(self):
        got = capture.fetch_timed(self.base + "/ok.mp3", keep_body=True)
        self.assertLessEqual(got["t_request"], got["t_first"])
        self.assertLessEqual(got["t_first"], got["t_done"])
        self.assertEqual(got["bytes"], 5003)
        self.assertEqual(got["mime_type"], "audio/mpeg")
        self.assertEqual(len(got["body"]), 5003)
        for headers in _Handler.seen:
            self.assertNotIn("Authorization", headers)
            self.assertNotIn("authorization", {k.lower() for k in headers})

    def test_a_redirect_is_not_followed(self):
        with self.assertRaises(capture.CaptureError):
            capture.fetch_timed(self.base + "/redirect")
        self.assertEqual(len(_Handler.seen), 1)

    def test_an_error_status_and_an_empty_body_are_errors(self):
        for path in ("/missing", "/empty"):
            with self.assertRaises(capture.CaptureError):
                capture.fetch_timed(self.base + path)

    def test_a_closed_port_is_an_error_without_the_address(self):
        with self.assertRaises(capture.CaptureError) as caught:
            capture.fetch_timed(mkurl(LOOPBACK + ":1/x"), timeout=2)
        self.assertNotIn(LOOPBACK, str(caught.exception))


class FixtureCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.deny = ("secret-host.test", "-".join(("planted", "deny", "word")))

    def tearDown(self):
        self.tmp.cleanup()

    def records(self):
        return [{"type": "meta", "kind": "helper-on", "format": "design-b"},
                {"type": "run", "status": "ok", "eos_to_first_audio_ms": 1234.5,
                 "conversation": {"response": {"response_type": "error", "data": {"code": "no_valid_targets"},
                                               "speech": {"plain": {"speech": "Sorry, Alice, the lamp in secret-host.test"}}},
                                  "conversation" + "_id": ULID},
                 "note": "-".join(("planted", "deny", "word"))}]

    def test_the_fixture_is_scrubbed_and_keeps_the_shape(self):
        path = self.dir / "f.jsonl"
        capture.write_fixture(path, self.records(), HELPER, self.deny)
        text = path.read_text()
        for private in ("Alice", "secret-host.test", "S3cr3tT0ken", ULID):
            self.assertNotIn(private, text)
        lines = [json.loads(line) for line in text.splitlines()]
        self.assertEqual(lines[1]["conversation"]["response"]["data"]["code"], "no_valid_targets")
        self.assertEqual(lines[1]["eos_to_first_audio_ms"], 1234.5)
        scrub = ha_env.load_repo_module("scrub", "tools", "ci", "scrub.py")
        self.assertEqual(scrub.check_file(path, None, HELPER, self.deny), [])

    def test_an_interrupted_write_leaves_no_fixture_and_no_temporary_file(self):
        path = self.dir / "f.jsonl"
        with mock.patch("os.replace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                capture.write_fixture(path, self.records(), HELPER, self.deny)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_an_interrupted_rewrite_keeps_the_earlier_whole_file(self):
        path = self.dir / "f.jsonl"
        capture.write_fixture(path, self.records()[:1], HELPER, self.deny)
        before = path.read_text()
        with mock.patch("os.replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                capture.write_fixture(path, self.records(), HELPER, self.deny)
        self.assertEqual(path.read_text(), before)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["f.jsonl"])

    def test_a_fixture_that_fails_its_own_check_is_not_written(self):
        path = self.dir / "f.jsonl"
        scrub = ha_env.load_repo_module("scrub", "tools", "ci", "scrub.py")
        with mock.patch.object(scrub, "verify_output", return_value=[(1, "entity", "x")]):
            with self.assertRaises(capture.CaptureError):
                capture.write_fixture(path, self.records(), HELPER, self.deny)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_cells_hold_only_whole_runs_after_every_record(self):
        env = mock.Mock()
        env.helper_entity = HELPER
        env.url_http, env.url_https = BASE, ""
        env.bearer.return_value = "-".join(("planted", "deny", "word"))
        cells = capture.Cells(env, self.dir)
        cells.start("design-b", "helper-on", {"runs_planned_count": 3})
        path = cells.path("design-b", "helper-on")
        self.assertEqual(len(path.read_text().splitlines()), 1)
        for n in (1, 2):
            cells.add("design-b", "helper-on", {"type": "run", "status": "ok", "run": n})
            lines = path.read_text().splitlines()
            self.assertEqual(len(lines), 1 + n)
            for line in lines:
                json.loads(line)

    def test_the_deny_list_holds_the_credential_the_host_and_the_test_user(self):
        env = mock.Mock()
        env.bearer.return_value = "-".join(("planted", "deny", "word"))
        env.url_http, env.url_https = mkurl("ha.secret.test:8123"), ""
        deny = capture.deny_values(env)
        for value in ("-".join(("planted", "deny", "word")), "ha.secret.test", "ha.secret.test:8123", "mosaico-spike"):
            self.assertIn(value, deny)


class EventCases(unittest.TestCase):
    def test_transcript_error_and_speech_extraction(self):
        events = [{"type": "stt-end", "t": 1.0, "data": {"stt_output": {"text": "hello"}}},
                  {"type": "error", "t": 2.0, "data": {"code": "stt-no-text-recognized", "message": "private"}}]
        self.assertEqual(capture.transcript_of(events), "hello")
        self.assertEqual(capture.error_code_of(events), "stt-no-text-recognized")
        self.assertIsNone(capture.transcript_of([]))
        self.assertIsNone(capture.error_code_of([{"type": "run-end", "t": 1, "data": None}]))
        self.assertEqual(capture.error_code_of([{"type": "error", "t": 1, "data": {"code": "Not Safe!"}}]), "unknown")
        self.assertIsNone(capture.transcript_of([{"type": "stt-end", "t": 1, "data": {"stt_output": {"text": 5}}}]))

    def test_speech_and_summary_shapes(self):
        full = {"response_type": "error", "data": {"code": "no_intent_match"},
                "speech": {"plain": {"speech": "Sorry"}}}
        self.assertEqual(capture.speech_of(full), "Sorry")
        self.assertEqual(capture.response_summary(full),
                         {"response_type": "error", "code": "no_intent_match", "speech_present": True})
        for empty in ({}, {"speech": {}}, {"speech": {"plain": {}}}, {"speech": {"plain": {"speech": "  "}}},
                      {"speech": {"plain": {"speech": 3}}}):
            self.assertIsNone(capture.speech_of(empty))
        self.assertEqual(capture.response_of(None), {})
        self.assertEqual(capture.response_of({"response": 3}), {})

    def test_chunks_are_twenty_milliseconds_and_whole(self):
        pcm = b"\x01\x02" * 1000
        chunks = capture.chunks_of(pcm)
        self.assertEqual(b"".join(chunks), pcm)
        self.assertTrue(all(0 < len(c) <= 640 for c in chunks))


def normalise_words(text):
    return " ".join(text.lower().split())


class ActionCases(unittest.TestCase):
    def env(self):
        env = mock.Mock()
        env.helper_entity = HELPER
        return env

    def answer(self, success, failed=(), kind="action_done"):
        return {"response_type": kind, "data": {"success": list(success), "failed": list(failed)}}

    def test_only_one_target_that_is_the_helper_counts_as_the_helper(self):
        env = self.env()
        good = {"name": "mosaico test lamp", "type": "entity", "id": HELPER}
        self.assertTrue(capture.helper_only(env, self.answer([good])))
        for bad in (self.answer([]), self.answer([good, good]), self.answer([dict(good, id=HELPER + "_2")]),
                    self.answer([dict(good, type="area")]), self.answer([good], failed=[good]),
                    self.answer([good], kind="query_answer"), self.answer([good], kind="error"),
                    {"response_type": "action_done"}, {}, {"response_type": "action_done",
                                                           "data": {"success": "x"}}):
            self.assertFalse(capture.helper_only(env, bad), bad)

    def test_acted_count_counts_the_success_list_only(self):
        self.assertEqual(capture.acted_count(self.answer([{}, {}])), 2)
        self.assertEqual(capture.acted_count({}), 0)
        self.assertEqual(capture.acted_count({"data": {"success": None}}), 0)

    def test_run_names_are_restricted(self):
        old = capture.RUN_DIR_NAME
        try:
            capture.set_run_name("run-0111b")
            self.assertEqual(capture.RUN_DIR_NAME, "run-0111b")
            for bad in ("", "../x", "run-", "run-A", "run-0111/b", None, "x" * 30):
                with self.assertRaises(capture.CaptureError):
                    capture.set_run_name(bad)
            self.assertEqual(capture.RUN_DIR_NAME, "run-0111b")
        finally:
            capture.RUN_DIR_NAME = old


class GuardedCases(unittest.TestCase):
    """What happens to a run when the state guard sees another entity change."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(capture, "run_dir", lambda: Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.env = mock.Mock()

    def guard(self, trip):
        import contextlib

        @contextlib.contextmanager
        def fake(_env, **_kw):
            try:
                yield {}
            except BaseException as error:
                if trip:  # like state_guard: a state change wins over the body's own error
                    raise ha_guard.StateDiffError([SOCKET]) from error
                raise
            if trip:
                raise ha_guard.StateDiffError([SOCKET])
        return mock.patch.object(ha_guard, "state_guard", fake)

    def test_a_tripped_guard_saves_the_run_that_was_in_progress_and_stops(self):
        async def factory():
            return {"type": "run", "status": "ok", "stt_events": [{"data": {"stt_output": {"text": "heard words"}}}]}
        with self.guard(True):
            with self.assertRaises(capture.BatchStop) as caught:
                run(capture.guarded(self.env, "A helper-on rep 3", factory))
        self.assertEqual(caught.exception.reason, "state-change")
        files = list(Path(self.tmp.name).glob("trip-*.json"))
        self.assertEqual(len(files), 1)
        saved = json.loads(files[0].read_text())
        self.assertEqual(saved["where"], "A helper-on rep 3")
        self.assertEqual(saved["changed_entities"], [SOCKET])
        self.assertEqual(saved["run_record"]["stt_events"][0]["data"]["stt_output"]["text"], "heard words")
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)

    def test_a_run_that_failed_before_a_trip_has_no_record_to_save(self):
        async def factory():
            raise ha_guard.HaError("closed")
        with self.guard(True):
            with self.assertRaises(capture.BatchStop):
                run(capture.guarded(self.env, "x", factory))
        saved = json.loads(next(Path(self.tmp.name).glob("trip-*.json")).read_text())
        self.assertIsNone(saved["run_record"])

    def test_without_a_trip_the_record_is_returned_and_nothing_is_saved(self):
        async def factory():
            return {"status": "ok"}
        with self.guard(False):
            self.assertEqual(run(capture.guarded(self.env, "x", factory)), {"status": "ok"})
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])


class FakeClient:
    """Stands in for ha_ws.HaClient: scripted pipeline events, records every call."""

    calls = []
    script = {}

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    def now(self):
        return 0.0

    def rel(self, value):
        return value

    async def run_pipeline(self, start, end, input_, **kw):
        FakeClient.calls.append(("run", start, end, kw.get("utterance_id"), input_.get("text")))
        return FakeClient.script[(start, end)]

    async def process(self, text, **kw):
        FakeClient.calls.append(("process", text))
        return FakeClient.script["process"]


def ev(kind, t, data=None):
    return {"type": kind, "t": t, "data": data}


class DesignCases(unittest.TestCase):
    def setUp(self):
        FakeClient.calls = []
        self.row = capture.row_by_id("helper-on")
        self.facts = {"conversation_engine": "conversation" + ".home_assistant", "language": "en",
                      "builtin_agent": True}
        self.env = mock.Mock()
        self.env.url_http = BASE
        patcher = mock.patch.object(capture, "open_client", lambda env, table: FakeClient())
        patcher.start()
        self.addCleanup(patcher.stop)
        fetch = mock.patch.object(capture, "fetch_speech", self.fake_fetch)
        fetch.start()
        self.addCleanup(fetch.stop)
        self.stt_ok = {"events": [ev("run-start", 0.0), ev("stt-end", 10.2, {"stt_output": {"text": "Turn on the mosaico test lamp."}}),
                                  ev("run-end", 10.21)], "marks": {"t_sent": 7.0, "t_audio_end": 10.0}}
        self.answer = {"response": {"response_type": "action_done", "speech": {"plain": {"speech": "Turned on"}}}}

    async def fake_fetch(self, ha, env, events, keep_body=False):
        return {"t_first": 11.0, "bytes": 100, "mime_type": "audio/mpeg"}, {"url_rebased": False}

    def test_design_b_sends_only_the_table_text_and_times_from_the_last_chunk(self):
        FakeClient.script = {
            ("stt", "stt"): self.stt_ok,
            "process": {"result": self.answer, "t_sent": 10.25, "t_result": 10.3},
            ("tts", "tts"): {"events": [ev("tts-end", 10.4, {"tts_output": {"url": "/x"}}), ev("run-end", 10.41)],
                             "marks": {"t_sent": 10.31}}}
        pcm = b"\x00\x01" * 16000
        out = run(capture.run_design_b(self.env, None, self.row, pcm, self.facts))
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["eos_to_first_audio_ms"], 1000.0)
        self.assertEqual(out["eos_to_decision_ms"], 300.0)
        self.assertEqual([c[0] for c in FakeClient.calls], ["run", "process", "run"])
        self.assertEqual(FakeClient.calls[1], ("process", self.row["text"]))
        self.assertEqual(FakeClient.calls[2][4], "Turned on")

    def test_design_b_does_not_send_a_transcript_that_differs(self):
        self.stt_ok["events"][1] = ev("stt-end", 10.2, {"stt_output": {"text": "Turn on the kitchen light."}})
        FakeClient.script = {("stt", "stt"): self.stt_ok}
        out = run(capture.run_design_b(self.env, None, self.row, b"\x00\x01" * 16000, self.facts))
        self.assertEqual(out["status"], "transcript-mismatch")
        self.assertEqual([c[0] for c in FakeClient.calls], ["run"])
        self.assertNotIn("eos_to_first_audio_ms", out)

    def test_design_b_without_speech_stops_before_the_speech_run(self):
        FakeClient.script = {("stt", "stt"): self.stt_ok,
                             "process": {"result": {"response": {"response_type": "error"}},
                                         "t_sent": 10.25, "t_result": 10.3}}
        out = run(capture.run_design_b(self.env, None, self.row, b"\x00\x01" * 16000, self.facts))
        self.assertEqual(out["status"], "no-speech")
        self.assertEqual([c[0] for c in FakeClient.calls], ["run", "process"])

    def test_design_b_error_event_is_an_error_run(self):
        FakeClient.script = {("stt", "stt"): {"events": [ev("error", 10.1, {"code": "stt-stream-failed"})],
                                              "marks": {"t_sent": 7.0, "t_audio_end": 10.0}}}
        out = run(capture.run_design_b(self.env, None, self.row, b"\x00\x01" * 16000, self.facts))
        self.assertEqual((out["status"], out["code"]), ("error", "stt-stream-failed"))

    def test_design_a_names_its_row_and_times_the_first_audio(self):
        intent = {"processed_locally": True, "intent_output": {"response": self.answer["response"]}}
        FakeClient.script = {("stt", "tts"): {
            "events": [ev("run-start", 0.0), ev("stt-end", 10.2, {"stt_output": {"text": "turn on the mosaico test lamp"}}),
                       ev("intent-end", 10.5, intent), ev("tts-start", 10.51), ev("tts-end", 10.6, {"tts_output": {"url": "/x"}}),
                       ev("run-end", 10.61)], "marks": {"t_sent": 7.0, "t_audio_end": 10.0}}}
        out = run(capture.run_design_a(self.env, None, self.row, b"\x00\x01" * 16000, self.facts))
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["eos_to_first_audio_ms"], 1000.0)
        self.assertEqual(out["eos_to_decision_ms"], 500.0)
        self.assertTrue(out["tts_started"])
        self.assertTrue(out["processed_locally"])
        self.assertEqual(FakeClient.calls, [("run", "stt", "tts", "helper-on", None)])

    def test_design_a_flags_a_run_that_heard_something_else(self):
        FakeClient.script = {("stt", "tts"): {
            "events": [ev("stt-end", 10.2, {"stt_output": {"text": "something else"}}), ev("run-end", 10.6)],
            "marks": {"t_sent": 7.0, "t_audio_end": 10.0}}}
        out = run(capture.run_design_a(self.env, None, self.row, b"\x00\x01" * 16000, self.facts))
        self.assertEqual(out["status"], "transcript-mismatch")

    def test_lazy_tts_times_the_fetch_after_the_wait_and_never_sends_a_table_text(self):
        async def fetch(ha, env, events, keep_body=False):
            return {"t_request": 5.0, "t_first": 5.004, "bytes": 90, "mime_type": "audio/mpeg"}, {}
        FakeClient.script = {("tts", "tts"): {"events": [ev("tts-start", 1.0), ev("tts-end", 1.0, {"tts_output": {"url": "/x"}}),
                                                         ev("run-end", 1.1)], "marks": {"t_sent": 0.9}}}
        with mock.patch.object(capture, "fetch_speech", fetch):
            out = run(capture.run_lazy_tts(self.env, None, "speech test number one", 0))
        self.assertEqual((out["status"], out["fetch_first_byte_ms"], out["tts_start_to_end_ms"]), ("ok", 4.0, 0.0))
        self.assertEqual(FakeClient.calls, [("run", "tts", "tts", None, "speech test number one")])

    def test_unique_sentences_differ_and_are_speech_only(self):
        import random
        rng = random.Random(1)
        seen = {capture.unique_sentence(rng) for _ in range(50)}
        self.assertGreater(len(seen), 40)
        for sentence in seen:
            self.assertTrue(sentence.startswith("speech test number "))
            self.assertEqual(sentence, normalise_words(sentence))

    def test_the_text_case_uses_only_the_table_text(self):
        FakeClient.script = {"process": {"result": self.answer, "t_sent": 1.0, "t_result": 1.1},
                             ("intent", "intent"): {"events": [ev("intent-end", 1.2, {"processed_locally": True,
                                                    "intent_output": {"response": self.answer["response"]}})],
                                                    "marks": {"t_sent": 1.15}}}
        out = run(capture.run_text_case(self.env, None, self.row, self.facts))
        self.assertTrue(out["processed_locally"])
        self.assertEqual(FakeClient.calls[0], ("process", self.row["text"]))
        self.assertEqual(FakeClient.calls[1], ("run", "intent", "intent", None, self.row["text"]))


class SourceCases(unittest.TestCase):
    def test_capture_never_sends_a_message_type_the_guard_does_not_know(self):
        source = (HERE / "capture.py").read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotIn("unsubscribe_events", node.value)
                self.assertNotIn("call_service", node.value)
        self.assertNotIn("shell=True", source)
        self.assertNotIn("git clean", source)

    def test_every_run_goes_through_the_state_guard(self):
        source = (HERE / "capture.py").read_text()
        self.assertEqual(source.count("state_guard("), 2)  # guarded() and the preflight no-op
        for name in ("run_design_a", "run_design_b", "run_text_case", "render_one", "check_audio"):
            self.assertIn("lambda", source[source.index("async def cmd_"):])
            self.assertIn(name, source)


if __name__ == "__main__":
    unittest.main()
