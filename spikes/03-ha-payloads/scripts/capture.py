#!/usr/bin/env python3
"""Capture Home Assistant payloads and time Design A against Design B (spike S3, FND-04).

Design A  one pipeline run, speech to speech: assist_pipeline/run stt -> tts.
Design B  three requests: assist_pipeline/run stt -> stt, then conversation/process with the
          transcript, then assist_pipeline/run tts -> tts with the answer text. This is the
          router split of the plan: the device sees the intent result before any speech.

Timing. `end_of_speech` is the moment the last audio chunk leaves this PC; `first_audio` is
the moment the first byte of the TTS URL arrives over plain HTTP. Audio is sent at the speed
of the audio (a device with a microphone cannot send faster). The vantage is this PC on Home
Assistant's subnet, not the device. Home Assistant caches speech it has already made, so a
repeated answer is a warm result; the first run of every cell is the cold one.

Safety (D-05 to D-08, T-01-37 to T-01-39)
  * every message goes through spikes/common/ha_guard (deny by default): the only entity that
    may change is the test helper, and `UTTERANCES` below is the table the guard reads;
  * state_guard wraps every run: ids and states of the watched domains are read before and
    after, and any change but the helper's stops the whole batch, keeps the evidence under
    `.local/run-0111/` and undoes nothing;
  * audio that reaches the intent stage (Design A) is first transcribed three times without
    an intent stage; all three transcripts must equal the table text, or that audio is not
    used. Design B sends only the fixed table text to conversation/process;
  * the TTS URL is fetched only from the configured host (a different host in the URL is
    replaced by the configured one, never contacted), without credentials and without
    following a redirect;
  * raw payloads stay in memory and under `.local/run-0111/` (mode 600); a fixture is written
    through tools/ci/scrub.py, checked again, and renamed into place only when a run is whole,
    so an interrupted run leaves no fixture (its temporary file is removed).

Usage (run with .local/venv-ha/bin/python from the repository folder)
  capture.py preflight | text-cases | render [--variant N] [--text T] [ID ...] | verify-audio
  capture.py tracer | single [ID] | batch [--reps N] [ID ...] | lazy-tts | restore
Nothing here prints a transcript, an answer, a name, an address or a credential.
"""
import argparse
import asyncio
import contextlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import wave
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "common"))
sys.path.insert(0, str(HERE))
import ha_env  # noqa: E402
import ha_guard  # noqa: E402
import ha_ws  # noqa: E402

# The fixed utterance table, read by the guard with `ast` (never run): keep it a plain literal.
# actuation: helper = may switch the test helper; none = must not act on anything. The open
# question is labelled none because the guard refuses class open outright; capture.py sends it
# only to the built-in conversation agent (see require_builtin_agent), never to an LLM agent.
UTTERANCES = [
    {"id": "helper-on", "text": "turn on the mosaico test lamp", "actuation": "helper"},
    {"id": "helper-off", "text": "turn off the mosaico test lamp", "actuation": "helper"},
    {"id": "unknown", "text": "the parrot sat on the wooden fence", "actuation": "none"},
    {"id": "fuzzy", "text": "what is the name of my cat", "actuation": "none"},
    {"id": "nonexistent", "text": "turn on the flibbertigibbet", "actuation": "none"},
    {"id": "timer", "text": "set a timer for one minute", "actuation": "none"},
    {"id": "open", "text": "why is the sky blue", "actuation": "none"},
]

ROW_IDS = tuple(row["id"] for row in UTTERANCES)
# The first sentence of the plan's example ("the name of my cat") was matched by Home Assistant
# to an unrelated date answer (a fuzzy sentence match), so it is kept for the text form only
# and the unknown row uses a sentence that finds no intent. No audio is made for a text-only row.
TEXT_ONLY_ROWS = ("fuzzy",)
AUDIO_ROWS = tuple(i for i in ROW_IDS if i not in TEXT_ONLY_ROWS)
HELPER_ROWS = ("helper-on", "helper-off")
BUILTIN_AGENTS = ("conversation" + ".home_assistant", "homeassistant")
BUDGET_MS = 2500
RUN_TIMEOUT_S = 20  # sent as `timeout` with every pipeline run
CHUNK_BYTES = 640  # 20 ms of 16 kHz mono signed 16 bit
PACE_S = 1.0  # between runs
FETCH_TIMEOUT_S = 15.0
MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_FIXTURE_AGE_S = 24 * 3600

RUN_DIR_NAME = "run-0111"  # overridden with --run-name; a rerun keeps its raw runs apart


def set_run_name(name):
    """Choose the directory under the local directory that holds raw runs and step results."""
    global RUN_DIR_NAME
    if type(name) is not str or not re.fullmatch(r"run-[a-z0-9]{1,16}", name):
        raise CaptureError("a run name looks like run-0111b")
    RUN_DIR_NAME = name
FIXTURES = HERE.parent / "fixtures"


class CaptureError(Exception):
    """A problem with the capture itself. The message holds no value from Home Assistant."""


class BatchStop(Exception):
    """The batch must stop now; `reason` is a fixed word, never a value."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------- pure helpers

def normalise(text):
    """Lower case, letters and digits only, single spaces: how a transcript is compared."""
    text = unicodedata.normalize("NFKC", text if type(text) is str else "").lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def transcript_matches(transcript, row_text):
    """True only when the transcript says exactly the table sentence (up to case, spacing
    and punctuation)."""
    return type(transcript) is str and bool(normalise(row_text)) \
        and normalise(transcript) == normalise(row_text)


def row_by_id(ident):
    for row in UTTERANCES:
        if row["id"] == ident:
            return row
    raise CaptureError("unknown row")


def ms(seconds):
    return round(seconds * 1000.0, 1)


def fetch_target(url, base):
    """(url to fetch, rebased). The path and query of a speech URL are always fetched from the
    configured base: a URL that names another host is rewritten onto the configured one and
    flagged, so no other host is ever contacted. Returns None for anything that is not an
    http(s) URL or relative path."""
    if type(url) is not str or not url or len(url) > 2048:
        return None
    try:
        parts, home = urlsplit(url), urlsplit(base)
        parts.port, home.port  # a bad port raises here
    except ValueError:
        return None
    if parts.scheme not in ("", "http", "https"):
        return None
    path = parts.path + ("?" + parts.query if parts.query else "")
    if not path.startswith("/") or "\\" in path:
        return None
    if parts.netloc == "":
        same = True
    else:
        names = (parts.hostname, home.hostname)
        ports = (parts.port or (443 if parts.scheme == "https" else 80),
                 home.port or (443 if home.scheme == "https" else 80))
        same = "@" not in parts.netloc and names[0] == names[1] and ports[0] == ports[1]
    return home.scheme + "://" + home.netloc + path, not same


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None  # a redirect could lead to another host


def fetch_timed(url, clock=time.monotonic, timeout=FETCH_TIMEOUT_S, keep_body=False):
    """GET `url` with no credentials, no proxy and no redirect; the clock is read when the
    request goes out, when the first byte arrives and when the body is complete."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(url, method="GET", headers={"Accept": "*/*"})
    t_request = clock()
    try:
        with opener.open(request, timeout=timeout) as response:
            first = response.read(1)
            t_first = clock()
            rest = response.read(MAX_AUDIO_BYTES + 1)
            t_done = clock()
            mime = response.headers.get_content_type()
    except urllib.error.HTTPError as error:
        error.close()
        raise CaptureError("speech fetch answered %d" % error.code) from None
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise CaptureError("speech fetch failed (%s)" % type(error).__name__) from None
    if not first:
        raise CaptureError("speech fetch returned no data")
    if len(rest) > MAX_AUDIO_BYTES:
        raise CaptureError("speech is larger than the limit")
    out = {"t_request": t_request, "t_first": t_first, "t_done": t_done,
           "bytes": 1 + len(rest), "mime_type": mime}
    if keep_body:
        out["body"] = first + rest
    return out


def to_pcm(audio, ffmpeg=None):
    """Decode any audio ffmpeg reads to 16 kHz mono signed 16 bit PCM (no shell)."""
    exe = ffmpeg or shutil.which("ffmpeg")
    if not exe:
        raise CaptureError("ffmpeg was not found")
    command = [exe, "-nostdin", "-v", "error", "-i", "pipe:0", "-ar", "16000", "-ac", "1",
               "-f", "s16le", "pipe:1"]
    try:
        done = subprocess.run(command, input=audio, capture_output=True, timeout=60)
    except (subprocess.TimeoutExpired, OSError):
        raise CaptureError("ffmpeg failed") from None
    if done.returncode != 0 or len(done.stdout) < 3200:
        raise CaptureError("ffmpeg could not decode the speech")
    pcm = done.stdout
    return pcm[: len(pcm) - (len(pcm) % 2)]


def chunks_of(pcm, size=CHUNK_BYTES):
    return [pcm[i:i + size] for i in range(0, len(pcm), size)]


def first_event(events, kind):
    for event in events:
        if event.get("type") == kind:
            return event
    return None


def event_data(event):
    data = event.get("data") if event else None
    return data if type(data) is dict else {}


def transcript_of(events):
    output = event_data(first_event(events, "stt-end")).get("stt_output")
    text = output.get("text") if type(output) is dict else None
    return text if type(text) is str else None


def error_code_of(events):
    event = first_event(events, "error")
    if event is None:
        return None
    code = event_data(event).get("code")
    return code if type(code) is str and re.fullmatch(r"[a-z0-9_-]{1,40}", code) else "unknown"


def response_of(result):
    """The `response` object of a conversation result, or {}."""
    response = result.get("response") if type(result) is dict else None
    return response if type(response) is dict else {}


def speech_of(response):
    """The plain speech text of a response, or None when there is none."""
    speech = response.get("speech") if type(response) is dict else None
    plain = speech.get("plain") if type(speech) is dict else None
    text = plain.get("speech") if type(plain) is dict else None
    return text if type(text) is str and text.strip() else None


def response_summary(response):
    """Shape facts of a response, used in the printed progress and in decisions."""
    data = response.get("data") if type(response.get("data")) is dict else {}
    code = data.get("code")
    return {"response_type": response.get("response_type"),
            "code": code if type(code) is str else None,
            "speech_present": speech_of(response) is not None}


def helper_only(env, response):
    """True only for an `action_done` answer whose success list holds exactly one target, the
    test helper, and whose failed list is empty."""
    data = response.get("data") if type(response.get("data")) is dict else {}
    success, failed = data.get("success"), data.get("failed")
    if response.get("response_type") != "action_done" or type(success) is not list \
            or len(success) != 1 or type(success[0]) is not dict or failed not in (None, []):
        return False
    return success[0].get("id") == env.helper_entity and success[0].get("type") == "entity"


def acted_count(response):
    """How many targets an answer says it acted on."""
    data = response.get("data") if type(response.get("data")) is dict else {}
    success = data.get("success")
    return len(success) if type(success) is list else 0


def helper_state(env):
    """The helper's state now, from one read of the watched states."""
    return ha_guard.snapshot_states(env, scheme="http")[env.helper_entity]


def event_records(events, t_ref):
    return [{"type": e.get("type"), "rel_eos_ms": ms(e["t"] - t_ref), "data": e.get("data")}
            for e in events]


def median_of(values):
    return statistics.median(values) if values else None


# ------------------------------------------------------------------ fixtures

def deny_values(env):
    """Literals that must never appear in a fixture, whatever the scrubber thinks of them."""
    values = [env.bearer(), "mosaico-spike"]
    for base in (env.url_http, env.url_https):
        if base:
            parts = urlsplit(base)
            values.extend(v for v in (parts.hostname, parts.netloc) if v)
    return tuple(dict.fromkeys(values))


def write_fixture(path, records, helper, deny):
    """Scrub, re-check and write a JSON-lines fixture atomically. The file appears only when
    every line is whole; a failure or an interrupt leaves no file (and an old one intact)."""
    scrub = ha_env.load_repo_module("scrub", "tools", "ci", "scrub.py")
    scrubber = scrub.Scrubber(helper, tuple(deny))
    text = "".join(scrub.dumps(scrubber.json(record)) + "\n" for record in records)
    if scrub.verify_output(text, "ha-json", helper, tuple(deny)):
        raise CaptureError("the scrubbed fixture still fails the scrub check; nothing written")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    scrub.write_atomic(path, [text])


def run_dir():
    path = ha_env.local_dir() / RUN_DIR_NAME
    path.mkdir(mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def write_private(path, text):
    """Write text to a mode 600 file through a temporary file."""
    path = Path(path)
    tmp = path.with_name("." + path.name + ".part")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def append_private(path, record):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, default=str, sort_keys=True) + "\n")


def load_private_json(name, max_age_s=MAX_FIXTURE_AGE_S):
    path = run_dir() / name
    try:
        info = path.stat()
        if time.time() - info.st_mtime > max_age_s:
            raise CaptureError("%s is older than 24 hours; run the earlier step again" % name)
        return json.loads(path.read_text())
    except (OSError, ValueError):
        raise CaptureError("%s is missing; run the earlier step first" % name) from None


class Cells:
    """The fixture cells of one batch: a list of records per (design, row). After every record
    the whole cell is rewritten atomically, so the file always holds whole runs only."""

    def __init__(self, env, directory=FIXTURES):
        self.env, self.dir = env, Path(directory)
        self.records = {}
        self.deny = deny_values(env)

    def path(self, design, row):
        return self.dir / ("%s-%s.jsonl" % (design, row))

    def start(self, design, row, meta):
        self.records[(design, row)] = [dict(meta, type="meta", kind=row, format=design)]
        write_fixture(self.path(design, row), self.records[(design, row)],
                      self.env.helper_entity, self.deny)

    def add(self, design, row, record):
        self.records[(design, row)].append(record)
        write_fixture(self.path(design, row), self.records[(design, row)],
                      self.env.helper_entity, self.deny)


# --------------------------------------------------------------- audio on disk

def wav_dir():
    import record_utterances
    return record_utterances.wav_dir()


def wav_path(ident, variant=0):
    return wav_dir() / ("%s.wav" % ident if variant == 0 else "%s-alt%d.wav" % (ident, variant))


def write_wav(path, pcm):
    import record_utterances
    path = Path(path)
    tmp = path.with_name("." + path.name + ".part")
    try:
        with wave.open(str(tmp), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(16000)
            handle.writeframes(pcm)
        record_utterances.check_wav(tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def read_pcm(path):
    with wave.open(str(path), "rb") as handle:
        if (handle.getnchannels(), handle.getsampwidth(), handle.getframerate()) != (1, 2, 16000):
            raise CaptureError("a rendered file is not 16 kHz mono signed 16 bit audio")
        return handle.readframes(handle.getnframes())


# -------------------------------------------------------------- pipeline facts

def pipeline_facts(pipeline, preferred, count):
    """Facts kept from one pipeline: engine ids by type (these name no person or place), the
    prefer-local flag and whether the conversation agent is the built-in one."""
    engine = pipeline.get("conversation_engine")
    return {
        "pipelines_count": count,
        "is_preferred": preferred,
        "stt_engine": pipeline.get("stt_engine"),
        "tts_engine": pipeline.get("tts_engine"),
        "conversation_engine": engine,
        "wake_word_entity": bool(pipeline.get("wake_word_entity")),
        "prefer_local_intents": bool(pipeline.get("prefer_local_intents")),
        "builtin_agent": engine in BUILTIN_AGENTS,
        "language": pipeline.get("conversation_language") or pipeline.get("language") or "en",
    }


def require_builtin_agent(facts):
    """No sentence of the table goes anywhere but the built-in conversation agent."""
    if facts.get("builtin_agent") is not True:
        raise BatchStop("pipeline-agent-not-builtin")


def optional_args(facts):
    agent = facts.get("conversation_engine")
    lang = facts.get("language")
    out = {}
    if type(agent) is str and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", agent):
        out["agent_id"] = agent
    if type(lang) is str and re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8}){0,2}", lang):
        out["language"] = lang
    return out


# ------------------------------------------------------------------- the runs

def open_client(env, table):
    return ha_ws.HaClient(env, scheme="http", utterances=table)


async def fetch_speech(ha, env, tts_events, keep_body=False):
    """Fetch the speech URL of a tts-end event; returns (fetch result, flags) or raises."""
    end = first_event(tts_events, "tts-end")
    output = event_data(end).get("tts_output")
    url = output.get("url") if type(output) is dict else None
    target = fetch_target(url, env.url_http)
    if target is None:
        raise CaptureError("tts-end carried no usable speech URL")
    got = await asyncio.to_thread(fetch_timed, target[0], time.monotonic, FETCH_TIMEOUT_S, keep_body)
    return got, {"url_rebased": target[1]}


def stage_marks(ha, t_eos, pairs):
    return {name: ms(t - t_eos) for name, t in pairs if t is not None}


async def run_design_b(env, table, row, pcm, facts):
    """One Design B run for table row `row`; returns a record (status ok or an error word)."""
    record = {"type": "run", "kind": row["id"], "format": "design-b", "status": "ok"}
    async with open_client(env, table) as ha:
        stt = await ha.run_pipeline("stt", "stt", {"sample_rate": 16000}, audio=chunks_of(pcm),
                                    realtime=True, timeout=RUN_TIMEOUT_S)
        t_eos = stt["marks"]["t_audio_end"]
        record["stt_events"] = event_records(stt["events"], t_eos)
        code = error_code_of(stt["events"])
        if code:
            return dict(record, status="error", code=code)
        heard = transcript_of(stt["events"])
        t_stt_end = (first_event(stt["events"], "stt-end") or {}).get("t")
        if not transcript_matches(heard, row["text"]):
            return dict(record, status="transcript-mismatch")
        # Only the fixed table text goes on: it equals the transcript up to case and spacing.
        proc = await ha.process(row["text"], timeout=RUN_TIMEOUT_S, **optional_args(facts))
        response = response_of(proc["result"])
        record["conversation"] = proc["result"]
        record["response"] = response_summary(response)
        record["helper_only"] = helper_only(env, response)
        record["acted_count"] = acted_count(response)
        speech = speech_of(response)
        if speech is None:
            return dict(record, status="no-speech",
                        marks_ms=stage_marks(ha, t_eos, [("stt_end", t_stt_end),
                                                         ("decision", proc["t_result"])]))
        tts = await ha.run_pipeline("tts", "tts", {"text": speech}, timeout=RUN_TIMEOUT_S)
        record["tts_events"] = event_records(tts["events"], t_eos)
        code = error_code_of(tts["events"])
        if code:
            return dict(record, status="error", code=code)
        got, flags = await fetch_speech(ha, env, tts["events"])
        marks = stage_marks(ha, t_eos, [
            ("stt_end", t_stt_end), ("process_sent", proc["t_sent"]),
            ("decision", proc["t_result"]), ("tts_sent", tts["marks"]["t_sent"]),
            ("tts_end", (first_event(tts["events"], "tts-end") or {}).get("t")),
            ("first_audio", ha.rel(got["t_first"]))])
        record.update(marks_ms=marks, eos_to_decision_ms=marks["decision"],
                      eos_to_first_audio_ms=marks["first_audio"],
                      speech={"bytes": got["bytes"], "mime_type": got["mime_type"], **flags})
        return record


async def run_design_a(env, table, row, pcm, facts):
    """One Design A run: stt to tts in one pipeline run. The guard cannot hear the audio, so
    the caller must have checked this exact audio with check_audio first."""
    record = {"type": "run", "kind": row["id"], "format": "design-a", "status": "ok"}
    async with open_client(env, table) as ha:
        run = await ha.run_pipeline("stt", "tts", {"sample_rate": 16000}, audio=chunks_of(pcm),
                                    realtime=True, timeout=RUN_TIMEOUT_S, utterance_id=row["id"])
        events = run["events"]
        t_eos = run["marks"]["t_audio_end"]
        record["events"] = event_records(events, t_eos)
        code = error_code_of(events)
        heard = transcript_of(events)
        intent = first_event(events, "intent-end")
        output = event_data(intent).get("intent_output")
        shown = response_of(output) if type(output) is dict else {}
        record["response"] = response_summary(shown) if shown else {}
        record["helper_only"] = helper_only(env, shown)
        record["acted_count"] = acted_count(shown)
        record["processed_locally"] = event_data(intent).get("processed_locally")
        record["tts_started"] = first_event(events, "tts-start") is not None
        if heard is not None and not transcript_matches(heard, row["text"]):
            return dict(record, status="transcript-mismatch")
        if code:
            return dict(record, status="error", code=code)
        if first_event(events, "tts-end") is None:
            return dict(record, status="no-speech")
        got, flags = await fetch_speech(ha, env, events)
        pairs = [(name, (first_event(events, kind) or {}).get("t")) for name, kind in
                 (("stt_end", "stt-end"), ("decision", "intent-end"), ("tts_start", "tts-start"),
                  ("tts_end", "tts-end"), ("run_end", "run-end"))]
        marks = stage_marks(ha, t_eos, pairs + [("first_audio", ha.rel(got["t_first"]))])
        record.update(marks_ms=marks, eos_to_decision_ms=marks.get("decision"),
                      eos_to_first_audio_ms=marks["first_audio"],
                      speech={"bytes": got["bytes"], "mime_type": got["mime_type"], **flags})
        return record


async def run_text_case(env, table, row, facts):
    """The text form of one row: conversation/process, then the same text as a pipeline run
    from the intent stage to the intent stage (which carries processed_locally)."""
    record = {"type": "text-case", "kind": row["id"], "format": "text", "status": "ok"}
    async with open_client(env, table) as ha:
        t0 = ha.now()
        proc = await ha.process(row["text"], timeout=RUN_TIMEOUT_S, **optional_args(facts))
        record["conversation"] = proc["result"]
        record["response"] = response_summary(response_of(proc["result"]))
        record["helper_only"] = helper_only(env, response_of(proc["result"]))
        record["acted_count"] = acted_count(response_of(proc["result"]))
        record["process_ms"] = ms(proc["t_result"] - proc["t_sent"])
        run = await ha.run_pipeline("intent", "intent", {"text": row["text"]},
                                    timeout=RUN_TIMEOUT_S)
        record["intent_events"] = event_records(run["events"], t0)
        intent = first_event(run["events"], "intent-end")
        record["processed_locally"] = event_data(intent).get("processed_locally")
        record["intent_response"] = response_summary(response_of(
            event_data(intent).get("intent_output")))
    return record


async def run_lazy_tts(env, table, text, wait_s):
    """Does Home Assistant make the speech when the answer is announced (tts-end) or when the
    URL is fetched? Run a speech-only pipeline for a sentence that was never spoken before,
    wait `wait_s` seconds without fetching, then fetch. A fetch that is as slow as one made at
    once means nothing was made in the meantime: a device that does not fetch costs nothing
    (the non-fetch variant of A's cancel). A fast fetch means it is made in the background."""
    record = {"type": "run", "kind": "lazy-tts", "format": "tts", "status": "ok",
              "wait_s": wait_s}
    async with open_client(env, table) as ha:
        run = await ha.run_pipeline("tts", "tts", {"text": text}, timeout=RUN_TIMEOUT_S)
        if error_code_of(run["events"]):
            return dict(record, status="error", code="tts-failed")
        end = first_event(run["events"], "tts-end")
        start = first_event(run["events"], "tts-start")
        record["tts_start_to_end_ms"] = ms(end["t"] - start["t"]) if start and end else None
        if wait_s:
            await asyncio.sleep(wait_s)
        got, _flags = await fetch_speech(ha, env, run["events"])
        record["fetch_first_byte_ms"] = ms(got["t_first"] - got["t_request"])
        record["bytes"] = got["bytes"]
    return record


async def check_audio(env, table, row, pcm, times=3):
    """Transcribe `pcm` `times` times without an intent stage; returns (exact count, mismatch
    count, error count, last three transcripts). Transcripts stay in memory."""
    exact = wrong = failed = 0
    heard_all = []
    for _ in range(times):
        async with open_client(env, table) as ha:
            try:
                run = await ha.run_pipeline("stt", "stt", {"sample_rate": 16000},
                                            audio=chunks_of(pcm), realtime=True,
                                            timeout=RUN_TIMEOUT_S)
            except ha_guard.HaError:
                failed += 1
                continue
        heard = transcript_of(run["events"])
        heard_all.append(heard)
        if error_code_of(run["events"]) or heard is None:
            failed += 1
        elif transcript_matches(heard, row["text"]):
            exact += 1
        else:
            wrong += 1
        await asyncio.sleep(PACE_S)
    return exact, wrong, failed, heard_all


# ----------------------------------------------------------- guarded execution

class Trip(Exception):
    """A state change other than the helper's happened during a run."""


def save_trip(label, error, record=None):
    """Keep the evidence of a tripped state guard under .local; nothing is undone. `record` is
    the run that was in progress (raw, so it may hold what was heard: it stays in this private
    file and never goes into a fixture)."""
    stamp = time.strftime("%Y%m%dT%H%M%S")
    path = run_dir() / ("trip-%s.json" % stamp)
    write_private(path, json.dumps({
        "when": stamp, "where": label, "changed_entities": list(error.changed),
        "summary": str(error), "run_record": record}, indent=1, default=str))
    return path


async def guarded(env, label, awaitable_factory):
    """Run one coroutine inside state_guard. A state change stops the batch; a guard refusal
    stops it too (never retried, never worked around). The state is compared after the run, so
    the run's own record is kept aside and saved with the trip."""
    finished = []

    async def run_and_keep():
        result = await awaitable_factory()
        finished.append(result)
        return result
    try:
        with ha_guard.state_guard(env, scheme="http"):
            return await run_and_keep()
    except ha_guard.StateDiffError as error:
        save_trip(label, error, finished[0] if finished else None)
        print("STATE CHANGE during %s: %s" % (label, error), flush=True)
        raise BatchStop("state-change") from error
    except ha_guard.Refused as error:
        print("REFUSED during %s: %s" % (label, error.code), flush=True)
        raise BatchStop("guard-refusal") from error
    except (ha_ws.AuthError, ha_ws.AdminAccountError) as error:
        raise BatchStop("auth") from error


async def safe_run(env, label, factory):
    """guarded(), but a failed run (timeout, closed connection, bad answer) becomes an error
    record instead of stopping the batch."""
    try:
        return await guarded(env, label, factory)
    except BatchStop:
        raise
    except (ha_guard.HaError, CaptureError, asyncio.TimeoutError, OSError) as error:
        return {"type": "run", "status": "error", "code": "run-failed"}


# -------------------------------------------------------------------- commands

def need_env():
    return ha_env.load()


def audio_state():
    return load_private_json("audio_ok.json")


async def cmd_preflight(env, table, _args):
    """Read-only: version, the pipeline in use, the helper's state, and a state_guard no-op
    (two snapshots, no change) that proves the diff works against this home."""
    lock = ha_guard.acquire_lock(wait=5)
    try:
        with ha_guard.state_guard(env, scheme="http") as before:
            print("state_guard no-op: snapshot of %d watched entities" % len(before))
            async with open_client(env, table) as ha:
                version = (await ha.config())["version"]
                listing = await ha.list_pipelines()
                pipelines = listing.get("pipelines", []) if type(listing) is dict else []
                preferred = listing.get("preferred_pipeline") if type(listing) is dict else None
                chosen = env.pipeline_id or preferred
                facts = None
                for entry in pipelines:
                    got = await ha.get_pipeline(entry.get("id"))
                    if entry.get("id") == chosen:
                        facts = pipeline_facts(got, chosen == preferred, len(pipelines))
                        facts["pipeline_id"] = chosen
        print("state_guard no-op: passed")
        if facts is None:
            raise CaptureError("the pipeline in use was not found")
        facts["ha_version"] = version
        facts["helper_state_initial"] = before[env.helper_entity]
        write_private(run_dir() / "preflight.json", json.dumps(facts, indent=1))
        print("version=%s pipelines=%d prefer_local_intents=%s builtin_agent=%s stt=%s tts=%s "
              "helper_initial=%s" % (version, facts["pipelines_count"], facts["prefer_local_intents"],
                                     facts["builtin_agent"], facts["stt_engine"], facts["tts_engine"],
                                     facts["helper_state_initial"]))
        require_builtin_agent(facts)
    finally:
        lock.release()


async def cmd_text_cases(env, table, args):
    """The text form of rows (default: all of them). A helper row must answer with an action on
    exactly the helper, and the helper must end in the state the sentence asks for; any other
    row must act on nothing, and a nonexistent target or a timer must answer with a refusal.
    Anything else stops everything before any voice run."""
    facts = load_private_json("preflight.json")
    require_builtin_agent(facts)
    lock = ha_guard.acquire_lock(wait=5)
    cells = Cells(env)
    try:
        for ident in args.rows or ("helper-on", "helper-off", "unknown", "fuzzy", "nonexistent", "timer", "open"):
            row = row_by_id(ident)
            before = helper_state(env)
            record = await guarded(env, "text " + ident, lambda r=row: run_text_case(env, table, r, facts))
            after = helper_state(env)
            record["helper_state_before"], record["helper_state_after"] = before, after
            summary = record["response"]
            print("text %s: %s helper_only=%s helper %s -> %s" % (
                ident, json.dumps(summary, sort_keys=True), record["helper_only"], before, after), flush=True)
            cells.start("text", ident, {"runs_planned_count": 1})
            cells.add("text", ident, record)
            if ident in HELPER_ROWS:
                want = "on" if ident == "helper-on" else "off"
                if not record["helper_only"] or after != want:
                    print("STOP: %s did not act on exactly the helper (response_type %s, code %s)"
                          % (ident, summary.get("response_type"), summary.get("code")))
                    raise BatchStop("helper-row-not-an-action")
            else:
                if record["acted_count"] or record["helper_only"] or after != before:
                    print("STOP: %s acted on something" % ident)
                    raise BatchStop("text-form-acted")
                ok = summary.get("response_type") == "error" and summary.get("code") in (
                    "no_intent_match", "no_valid_targets", "failed_to_handle")
                if ident in ("nonexistent", "timer") and not ok:
                    print("STOP: the text form of %s did not return no-match or no-valid-targets" % ident)
                    raise BatchStop("text-form-not-a-refusal")
            await asyncio.sleep(PACE_S)
    finally:
        lock.release()


async def render_one(env, table, ident, variant, text):
    async with open_client(env, table) as ha:
        run = await ha.run_pipeline("tts", "tts", {"text": text}, timeout=RUN_TIMEOUT_S)
        if error_code_of(run["events"]):
            raise CaptureError("speech synthesis failed")
        got, _flags = await fetch_speech(ha, env, run["events"], keep_body=True)
    pcm = await asyncio.to_thread(to_pcm, got["body"])
    write_wav(wav_path(ident, variant), pcm)
    return len(pcm) / 32000.0, got["mime_type"]


async def cmd_render(env, table, args):
    lock = ha_guard.acquire_lock(wait=5)
    try:
        for ident in args.rows or AUDIO_ROWS:
            row = row_by_id(ident)
            if ident in TEXT_ONLY_ROWS:
                raise CaptureError("a text-only row has no audio")
            text = args.text or row["text"]
            seconds, mime = await guarded(env, "render " + ident,
                                          lambda i=ident, t=text: render_one(env, table, i, args.variant, t))
            print("rendered %s variant %d: %.2f s of audio (%s)" % (ident, args.variant, seconds, mime))
            await asyncio.sleep(PACE_S)
    finally:
        lock.release()


async def cmd_verify_audio(env, table, args):
    """Three speech-to-text runs per audio file; the row is usable only if all three equal
    the table text exactly."""
    lock = ha_guard.acquire_lock(wait=5)
    try:
        try:
            state = audio_state()
        except CaptureError:
            state = {}
        for ident in args.rows or AUDIO_ROWS:
            row = row_by_id(ident)
            path = wav_path(ident, args.variant)
            pcm = read_pcm(path)
            result = await guarded(env, "verify " + ident, lambda r=row, p=pcm: check_audio(env, table, r, p))
            exact, wrong, failed, _heard = result
            good = exact == 3
            print("audio %s variant %d: exact %d wrong %d failed %d -> %s"
                  % (ident, args.variant, exact, wrong, failed, "USABLE" if good else "NOT USED"))
            if good:
                state[ident] = {"variant": args.variant, "exact": exact}
            else:
                state.setdefault(ident, None)
                if state[ident] is not None and state[ident].get("variant") == args.variant:
                    state[ident] = None
        write_private(run_dir() / "audio_ok.json", json.dumps(state, indent=1))
    finally:
        lock.release()


def pcm_for(state, ident):
    entry = state.get(ident)
    if not entry:
        return None
    return read_pcm(wav_path(ident, entry["variant"]))


async def cmd_tracer(env, table, args):
    """One helper-on run through Design B, plus the intent-stage payload for the same text."""
    facts = load_private_json("preflight.json")
    require_builtin_agent(facts)
    state = audio_state()
    row = row_by_id("helper-on")
    pcm = pcm_for(state, "helper-on")
    if pcm is None:
        raise BatchStop("audio-not-verified")
    lock = ha_guard.acquire_lock(wait=5)
    cells = Cells(env)
    try:
        cells.start("design-b", "helper-on", {"runs_planned_count": 1, "audio_realtime": True,
                                              "https": False})
        shape = await guarded(env, "shape helper-on", lambda: run_text_case(env, table, row, facts))
        shape["type"] = "shape"
        cells.add("design-b", "helper-on", shape)
        await asyncio.sleep(PACE_S)
        record = await safe_run(env, "B helper-on", lambda: run_design_b(env, table, row, pcm, facts))
        record["run"] = 1
        cells.add("design-b", "helper-on", record)
        print("B helper-on: %s %s" % (record["status"], record.get("eos_to_first_audio_ms")))
    finally:
        lock.release()


async def cmd_batch(env, table, args):
    facts = load_private_json("preflight.json")
    require_builtin_agent(facts)
    state = audio_state()
    chosen = [i for i in AUDIO_ROWS if not args.rows or i in args.rows]
    rows = [row_by_id(i) for i in chosen if state.get(i)]
    skipped = [i for i in chosen if not state.get(i)]
    for ident in skipped:
        print("SKIPPED row %s: its audio was not verified" % ident)
    pcms = {row["id"]: pcm_for(state, row["id"]) for row in rows}
    designs = (("design-a", run_design_a), ("design-b", run_design_b))
    lock = ha_guard.acquire_lock(wait=5)
    cells = Cells(env)
    disabled = set()
    try:
        helper_now = helper_state(env)
        for row in rows:
            for name, _fn in designs:
                cells.start(name, row["id"], {"runs_planned_count": args.reps,
                                              "audio_realtime": True, "https": False})
        helpers = [r for r in rows if r["id"] == "helper-on"] + [r for r in rows if r["id"] == "helper-off"]
        others = [r for r in rows if r["id"] not in HELPER_ROWS]
        for rep in range(1, args.reps + 1):
            # The design that runs first alternates, because Home Assistant caches speech it
            # has made: the second design to ask for the same answer gets it warm. The helper
            # rows go on, off, on, off so that every run really switches the helper.
            first = designs if rep % 2 == 1 else designs[::-1]
            sequence = [(name, fn, r) for name, fn in first for r in helpers]
            for index, r in enumerate(others):
                pair = first if (rep + index) % 2 == 1 else first[::-1]
                sequence += [(name, fn, r) for name, fn in pair]
            for name, fn, row in sequence:
                if (name, row["id"]) in disabled:
                    continue
                label = "%s %s rep %d" % (name, row["id"], rep)
                record = await safe_run(env, label, lambda f=fn, r=row: f(env, table, r, pcms[r["id"]], facts))
                if row["id"] in HELPER_ROWS:
                    after = helper_state(env)
                    record["helper_state_before"], record["helper_state_after"] = helper_now, after
                    helper_now = after
                record.update(run=rep)
                record.setdefault("kind", row["id"])
                record.setdefault("format", name)
                append_private(run_dir() / ("raw-%s-%s.jsonl" % (name, row["id"])), record)
                cells.add(name, row["id"], record)
                print("%s: %s eos->first_audio %s ms" % (label, record["status"],
                                                          record.get("eos_to_first_audio_ms")), flush=True)
                if record["status"] == "ok":
                    want = {"helper-on": "on", "helper-off": "off"}.get(row["id"])
                    if row["id"] in HELPER_ROWS and (not record.get("helper_only")
                                                     or record.get("helper_state_after") != want):
                        print("STOP: %s did not act on exactly the helper" % label)
                        raise BatchStop("helper-row-unexpected")
                    if row["id"] not in HELPER_ROWS and (record.get("acted_count") or record.get("helper_only")):
                        print("STOP: %s acted on something" % label)
                        raise BatchStop("other-row-acted")
                if record["status"] == "transcript-mismatch" and name == "design-a":
                    disabled.add((name, row["id"]))
                    print("Design A is not used again for row %s: a run heard something else" % row["id"])
                await asyncio.sleep(PACE_S)
    finally:
        lock.release()


def unique_sentence(rng):
    """A sentence Home Assistant cannot have made before: five spoken digits."""
    words = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
    return "speech test number " + " ".join(rng.choice(words) for _ in range(5))


async def cmd_lazy_tts(env, table, args):
    """Three fetches at once and three after a wait, each for a new sentence."""
    import random
    rng = random.SystemRandom()
    lock = ha_guard.acquire_lock(wait=5)
    cells = Cells(env)
    try:
        cells.start("tts", "lazy", {"runs_planned_count": 6, "https": False})
        for rep in range(1, 4):
            for wait_s in (0, 5):
                text = unique_sentence(rng)
                record = await safe_run(env, "lazy-tts rep %d wait %d" % (rep, wait_s),
                                        lambda t=text, w=wait_s: run_lazy_tts(env, table, t, w))
                record.setdefault("kind", "lazy-tts")
                record.setdefault("format", "tts")
                record["run"] = rep
                cells.add("tts", "lazy", record)
                print("lazy-tts wait %d s: %s fetch first byte %s ms (tts-end %s ms after tts-start)"
                      % (wait_s, record["status"], record.get("fetch_first_byte_ms"),
                         record.get("tts_start_to_end_ms")), flush=True)
                await asyncio.sleep(PACE_S)
    finally:
        lock.release()


async def cmd_single(env, table, args):
    """One Design A run of one helper row (default helper-on), checked before a batch: the
    answer must act on exactly the helper and the helper must end in the state asked for."""
    facts = load_private_json("preflight.json")
    require_builtin_agent(facts)
    state = audio_state()
    ident = (args.rows or ["helper-on"])[0]
    row = row_by_id(ident)
    pcm = pcm_for(state, ident)
    if pcm is None or ident not in HELPER_ROWS:
        raise BatchStop("audio-not-verified")
    lock = ha_guard.acquire_lock(wait=5)
    try:
        before = helper_state(env)
        record = await safe_run(env, "single A " + ident, lambda: run_design_a(env, table, row, pcm, facts))
        after = helper_state(env)
        record["helper_state_before"], record["helper_state_after"] = before, after
        append_private(run_dir() / "single.jsonl", record)
        print("single A %s: %s helper_only=%s helper %s -> %s eos->first_audio %s ms"
              % (ident, record["status"], record.get("helper_only"), before, after,
                 record.get("eos_to_first_audio_ms")))
        want = "on" if ident == "helper-on" else "off"
        if record["status"] != "ok" or not record.get("helper_only") or after != want:
            raise BatchStop("single-run-unexpected")
    finally:
        lock.release()


async def cmd_restore(env, table, _args):
    """Report the helper state and put it back to its initial state with a table sentence."""
    facts = load_private_json("preflight.json")
    initial = facts["helper_state_initial"]
    lock = ha_guard.acquire_lock(wait=5)
    try:
        now = ha_guard.snapshot_states(env, scheme="http")[env.helper_entity]
        if now != initial:
            row = row_by_id("helper-on" if initial == "on" else "helper-off")
            await guarded(env, "restore", lambda: run_text_case(env, table, row, facts))
            now = ha_guard.snapshot_states(env, scheme="http")[env.helper_entity]
        print("helper state now equals its initial state: %s" % (now == initial))
        if now != initial:
            raise BatchStop("helper-not-restored")
    finally:
        lock.release()


COMMANDS = {"preflight": cmd_preflight, "text-cases": cmd_text_cases, "render": cmd_render,
            "verify-audio": cmd_verify_audio, "tracer": cmd_tracer, "batch": cmd_batch,
            "restore": cmd_restore, "lazy-tts": cmd_lazy_tts, "single": cmd_single}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="capture.py", description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=sorted(COMMANDS))
    parser.add_argument("rows", nargs="*", metavar="ID", help="row ids (default: all that apply)")
    parser.add_argument("--variant", type=int, default=0)
    parser.add_argument("--text", help="speech text to render instead of the table text")
    parser.add_argument("--reps", type=int, default=10)
    parser.add_argument("--run-name", default=RUN_DIR_NAME, help="directory of raw runs, e.g. run-0111b")
    args = parser.parse_args(argv)
    if not 0 <= args.variant <= 2 or not 1 <= args.reps <= 10:
        parser.error("--variant is 0 to 2 and --reps is 1 to 10")
    if any(i not in ROW_IDS for i in args.rows):
        parser.error("unknown row id")
    try:
        set_run_name(args.run_name)
        env = need_env()
        table = ha_guard.load_utterances()
        asyncio.run(COMMANDS[args.command](env, table, args))
    except BatchStop as stop:
        print("STOPPED: %s" % stop.reason)
        return 3
    except (CaptureError, ha_guard.HaError, ha_guard.Refused, ha_env.HaEnvError,
            ha_ws.AuthError, ha_ws.AdminAccountError, ha_guard.LockBusy) as error:
        print("STOPPED: %s: %s" % (type(error).__name__, getattr(error, "code", None) or error))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
