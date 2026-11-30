#!/usr/bin/env python3
"""Home Assistant WebSocket client for the spikes (D-06, D-08, T-01-63, T-01-64).

  async with ha_ws.HaClient(env) as ha:        # connect, authenticate, auth/current_user
      cfg = await ha.config()                  # {"version": ...}
      out = await ha.process(text)             # conversation/process (guarded)
      run = await ha.run_pipeline("stt", "stt", {"sample_rate": 16000}, audio=chunks)
      ha.save_events("fixture.jsonl")          # scrubbed through tools/ci/scrub.py

Rules built into the client
  * the credential comes only from ha_env (`env.bearer()`), goes on the wire only in the one
    `auth` message, and never into a log, an exception, an event record or a file;
  * every message passes ha_guard.check_ws_message before it is sent: no other message type
    exists for this client, and `auth/current_user` is the first request;
  * the account must not be an administrator (`is_admin` false), or the client refuses to go on;
  * every wait has a deadline, every event carries a monotonic timestamp taken when it was
    received (a reader task takes it, so sending audio does not delay it);
  * TLS is verified against the system store or the CA file of the settings file; there is
    no switch to turn verification off; proxies from the environment are ignored; a
    redirect to another host is refused before the token is sent;
  * recorded events are scrubbed (default-deny) and written atomically: an interrupted or
    failed save leaves no file.

The `websockets` package (17.4, hash-locked in tools/host/requirements-ha.lock) is imported
only when a real connection is opened, so this module imports with the standard library.
"""
import asyncio
import json
import re
import ssl
import time
from urllib.parse import urlsplit

import ha_env
import ha_guard

CONNECT_TIMEOUT_S = 10.0
DEFAULT_PIPELINE_TIMEOUT_S = 20
MAX_EVENTS = 20000
RUN_SLACK_S = 5.0  # a run may take this much longer than its own timeout
MAX_AUDIO_BYTES = 2 * 1024 * 1024
MAX_FRAME_BYTES = 64 * 1024
BYTES_PER_SECOND = 16000 * 2  # 16 kHz, mono, signed 16 bit
_SAFE_CODE = re.compile(r"^[a-z0-9_]{1,40}$")
_VERSION = re.compile(r"^[0-9A-Za-z.+-]{1,32}$")
_CLOSED = object()


class AuthError(Exception):
    """Home Assistant did not accept the token."""


class AdminAccountError(Exception):
    """The token belongs to an administrator; the spikes must use a non-admin user."""


def _code(value):
    return value if type(value) is str and _SAFE_CODE.match(value) else "unknown"


def _default_connect(env, scheme):
    """A coroutine function (uri, ssl_context, timeout) -> websockets connection."""
    async def connect(uri, context, timeout):
        from websockets.asyncio.client import connect as ws_connect  # optional package
        kwargs = dict(proxy=None, compression=None, max_size=4 * 1024 * 1024,
                      open_timeout=timeout, close_timeout=2.0, ping_interval=None,
                      user_agent_header=None)
        if context is not None:
            kwargs["ssl"] = context
        return await ws_connect(uri, **kwargs)
    return connect


def _same_host(header, netloc, scheme):
    default = 443 if scheme == "https" else 80
    try:
        want, got = urlsplit("//" + netloc), urlsplit("//" + str(header))
        names = (want.hostname, got.hostname)
        return names[0] == names[1] and (want.port or default) == (got.port or default)
    except ValueError:
        return False


class HaClient:
    """One authenticated WebSocket session. Use as an async context manager."""

    def __init__(self, env, *, scheme=None, timeout=10.0, connect=None, gate=None,
                 utterances=None, clock=time.monotonic):
        if type(env) is not ha_env.HaEnv:
            raise TypeError("env must come from ha_env.load()")
        self._env = env
        self._scheme = scheme or ("https" if env.url_https else "http")
        base = env.url_https if self._scheme == "https" else env.url_http
        if not base:
            raise ha_guard.HaError("no %s URL in the settings file" % self._scheme)
        self._netloc = urlsplit(base).netloc
        self._uri = ("wss" if self._scheme == "https" else "ws") + "://" + self._netloc + "/api/websocket"
        self._timeout = float(timeout)
        self._connect = connect
        self._gate = gate
        self._utterances = utterances
        self._clock = clock
        self._t0 = None
        self._ws = None
        self._reader = None
        self._failure = None
        self._queues = {}
        self._kinds = {}
        self._next_id = 0
        self.events = []
        self.t_last_sent = None
        self.ha_version = None
        self.is_admin = None

    def __repr__(self):
        return "HaClient(scheme=%s, open=%s)" % (self._scheme, self._ws is not None)

    # ------------------------------------------------------------------ session

    def _now(self):
        return self._clock() - self._t0

    def now(self):
        """Seconds since the session began, on the clock that stamps every event."""
        return self._now()

    def rel(self, clock_value):
        """A reading of the session clock (time.monotonic by default) as seconds since the
        session began, so an HTTP fetch timed outside the client lines up with the events."""
        return clock_value - self._t0

    def _record(self, direction, message, t=None):
        if len(self.events) < MAX_EVENTS:
            self.events.append({"seq": len(self.events), "t": self._now() if t is None else t,
                                "kind": direction, "msg": message})

    def _tls(self):
        if self._scheme != "https":
            return None
        env = self._env
        try:
            return ssl.create_default_context(cafile=env.ca_pem) if env.ca_pem \
                else ssl.create_default_context()
        except (OSError, ssl.SSLError):
            raise ha_guard.HaError("the CA file cannot be loaded") from None

    async def __aenter__(self):
        self._t0 = self._clock()
        connect = self._connect or _default_connect(self._env, self._scheme)
        try:
            self._ws = await connect(self._uri, self._tls(), self._timeout)
            request = getattr(self._ws, "request", None)
            if request is not None and not _same_host(request.headers.get("Host"),
                                                      self._netloc, self._scheme):
                raise ha_guard.HaError("the server redirected to another host")
            await self._authenticate()
            self._reader = asyncio.ensure_future(self._read_loop())
            me = await self._call("auth/current_user", {})
            self.is_admin = me.get("is_admin") if type(me) is dict else None
            if self.is_admin is not False:
                raise AdminAccountError(
                    "the token belongs to an administrator (or is_admin is missing); "
                    "create a non-admin user for the spikes")
        except (ha_guard.HaError, ha_guard.Refused, AuthError, AdminAccountError):
            await self._close()
            raise
        except Exception as error:
            await self._close()
            # websockets, ssl and socket errors can carry host names: keep the type only.
            raise ha_guard.HaError("connect failed (%s)" % type(error).__name__) from None
        except BaseException:
            await self._close()
            raise
        return self

    async def __aexit__(self, *_exc):
        await self._close()

    async def _close(self):
        reader, self._reader = self._reader, None
        if reader is not None:
            reader.cancel()
            try:
                await reader
            except BaseException:  # the reader's own end
                pass
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def _recv_raw(self, timeout):
        """One receive with a deadline."""
        try:
            data = await asyncio.wait_for(self._ws.recv(), timeout)
        except asyncio.TimeoutError:
            raise ha_guard.HaError("timed out waiting for Home Assistant") from None
        if type(data) is not str:
            raise ha_guard.HaError("unexpected binary frame from Home Assistant")
        try:
            message = ha_guard.parse_strict(data)
        except ha_guard.Refused:
            raise ha_guard.HaError("Home Assistant sent invalid JSON") from None
        if type(message) is not dict:
            raise ha_guard.HaError("Home Assistant sent a non-object message")
        return message

    async def _authenticate(self):
        first = await self._recv_raw(self._timeout)
        self._record("recv", first)
        if first.get("type") != "auth_required":
            raise ha_guard.HaError("Home Assistant did not ask for authentication")
        version = first.get("ha_version")
        if type(version) is str and _VERSION.match(version):
            self.ha_version = version
        # The only place the credential leaves this process.
        auth = {"type": "auth"}
        auth["access_token"] = self._env.bearer()
        await self._ws.send(_json(auth))
        self._record("send", {"type": "auth"})  # never the token
        reply = await self._recv_raw(self._timeout)
        self._record("recv", {"type": reply.get("type")})
        if reply.get("type") == "auth_invalid":
            raise AuthError("Home Assistant refused the token (auth_invalid)")
        if reply.get("type") != "auth_ok":
            raise ha_guard.HaError("unexpected answer to the authentication message")
        version = reply.get("ha_version")
        if type(version) is str and _VERSION.match(version):
            self.ha_version = version

    # ------------------------------------------------------------------- reader

    def _trim(self, message):
        """Drop what the spikes must never keep: the location in get_config and the person
        in auth/current_user. Done on arrival, before the message is recorded or routed."""
        if message.get("type") != "result" or message.get("success") is not True:
            return message
        kind = self._kinds.get(message.get("id"))
        result = message.get("result")
        if kind == "get_config":
            version = result.get("version") if type(result) is dict else None
            keep = {"version": version if type(version) is str and _VERSION.match(version) else None}
        elif kind == "auth/current_user":
            result = result if type(result) is dict else {}
            keep = {"is_admin": result.get("is_admin"), "is_owner": result.get("is_owner")}
        else:
            return message
        trimmed = dict(message)
        trimmed["result"] = keep
        return trimmed

    def _queue(self, msg_id):
        queue = self._queues.get(msg_id)
        if queue is None:
            queue = self._queues[msg_id] = asyncio.Queue()
            if self._failure is not None:
                queue.put_nowait(_CLOSED)
        return queue

    async def _read_loop(self):
        try:
            while True:
                data = await self._ws.recv()
                t = self._now()
                if type(data) is not str:
                    continue  # the server never sends audio to this client
                try:
                    message = ha_guard.parse_strict(data)
                except ha_guard.Refused:
                    self._record("recv", {"type": "invalid-json"}, t)
                    continue
                if type(message) is not dict:
                    continue
                message = self._trim(message)
                self._record("recv", message, t)
                msg_id = message.get("id")
                if type(msg_id) is int:
                    self._queue(msg_id).put_nowait((t, message))
        except asyncio.CancelledError:
            raise
        except BaseException as error:
            self._failure = type(error).__name__
            for queue in self._queues.values():
                queue.put_nowait(_CLOSED)

    async def _next(self, msg_id, deadline):
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise ha_guard.HaError("timed out waiting for Home Assistant")
        try:
            item = await asyncio.wait_for(self._queue(msg_id).get(), remaining)
        except asyncio.TimeoutError:
            raise ha_guard.HaError("timed out waiting for Home Assistant") from None
        if item is _CLOSED:
            raise ha_guard.HaError("the connection closed (%s)" % self._failure)
        return item

    # ----------------------------------------------------------------- requests

    async def _send(self, msg_type, fields, utterance_id=None):
        """Guard, then send. Returns the message id."""
        self._next_id += 1
        message = {"id": self._next_id, "type": msg_type}
        message.update(fields)
        ha_guard.check_ws_message(message, self._env, gate=self._gate,
                                  utterances=self._utterances, utterance_id=utterance_id)
        self._queue(self._next_id)
        self._kinds[self._next_id] = msg_type
        self.t_last_sent = self._now()
        await self._ws.send(_json(message))
        self._record("send", message, self.t_last_sent)
        return self._next_id

    async def _call_timed(self, msg_type, fields, timeout=None, utterance_id=None):
        """Send one request and wait for its result: (result, t_sent, t_result)."""
        msg_id = await self._send(msg_type, fields, utterance_id)
        t_sent = self.t_last_sent
        deadline = self._clock() + (timeout or self._timeout)
        while True:
            t, message = await self._next(msg_id, deadline)
            if message.get("type") != "result":
                continue
            if message.get("success") is not True:
                error = message.get("error")
                code = _code(error.get("code")) if type(error) is dict else "unknown"
                raise ha_guard.HaError("%s failed (error code %s)" % (msg_type, code))
            return message.get("result"), t_sent, t

    async def _call(self, msg_type, fields, timeout=None, utterance_id=None):
        return (await self._call_timed(msg_type, fields, timeout, utterance_id))[0]

    async def config(self):
        """Home Assistant's version only; the rest of get_config (location, units) is not kept."""
        result = await self._call("get_config", {})
        version = result.get("version") if type(result) is dict else None
        return {"version": version if type(version) is str and _VERSION.match(version) else None}

    async def list_pipelines(self):
        return await self._call("assist_pipeline/pipeline/list", {})

    async def get_pipeline(self, pipeline_id):
        return await self._call("assist_pipeline/pipeline/get", {"pipeline_id": pipeline_id})

    async def subscribe_entities(self, entity_ids):
        """subscribe_entities (read-only, guarded to the helper and the two fixed input_text
        ids). Returns the subscription id; read what follows with next_message."""
        return await self._send("subscribe_entities", {"entity_ids": list(entity_ids)})

    async def render_template(self, name, *, timeout=5):
        """render_template of the fixed satellite template for `name` (guarded). Returns the
        subscription id; read the result and the first event with next_message."""
        return await self._send("render_template",
                                {"template": ha_guard.satellite_template(name), "timeout": timeout})

    async def next_message(self, msg_id, timeout):
        """The next (t, message) for a subscription, or None when `timeout` seconds pass."""
        try:
            item = await asyncio.wait_for(self._queue(msg_id).get(), max(0.0, timeout))
        except asyncio.TimeoutError:
            return None
        if item is _CLOSED:
            raise ha_guard.HaError("the connection closed (%s)" % self._failure)
        return item

    async def process(self, text, *, timeout=None, **optional):
        """conversation/process. `optional` may hold language, agent_id, conversation_id,
        device_id and satellite_id (None values are dropped; the guard refuses any other
        key). Returns {"result", "t_sent", "t_result"} (monotonic seconds)."""
        fields = {"text": text}
        fields.update({k: v for k, v in optional.items() if v is not None})
        result, sent, received = await self._call_timed("conversation/process", fields, timeout)
        return {"result": result, "t_sent": sent, "t_result": received}

    async def run_pipeline(self, start_stage, end_stage, input_, *, audio=None, realtime=False,
                           timeout=DEFAULT_PIPELINE_TIMEOUT_S, utterance_id=None, **optional):
        """assist_pipeline/run until run-end. `audio` is an iterable of 16 kHz mono s16le
        chunks, sent as binary frames after run-start (handler id byte first, then an empty
        end frame). `optional` may hold pipeline, conversation_id and device_id (default
        pipeline: the settings file's). Returns {"events": [{"t", "type", "data"}],
        "marks": {...}}; marks has t_sent, t_audio_end (last chunk sent) and t_run_end when
        they happened."""
        fields = {"start_stage": start_stage, "end_stage": end_stage, "input": input_,
                  "timeout": timeout}
        optional.setdefault("pipeline", self._env.pipeline_id)
        fields.update({k: v for k, v in optional.items() if v is not None})
        msg_id = await self._send("assist_pipeline/run", fields, utterance_id)
        marks = {"t_sent": self.t_last_sent}
        deadline = self._clock() + float(timeout) + RUN_SLACK_S
        events, handler, sent_audio = [], None, False
        while True:
            t, message = await self._next(msg_id, deadline)
            kind = message.get("type")
            if kind == "result":
                if message.get("success") is not True:
                    error = message.get("error")
                    code = _code(error.get("code")) if type(error) is dict else "unknown"
                    raise ha_guard.HaError("assist_pipeline/run failed (error code %s)" % code)
                continue
            if kind != "event" or type(message.get("event")) is not dict:
                continue
            event = message["event"]
            events.append({"t": t, "type": event.get("type"), "data": event.get("data")})
            if event.get("type") == "run-start" and audio is not None and not sent_audio:
                data = event.get("data") if type(event.get("data")) is dict else {}
                runner = data.get("runner_data") if type(data.get("runner_data")) is dict else {}
                handler = runner.get("stt_binary_handler_id")
                if type(handler) is not int or not 0 <= handler <= 255:
                    raise ha_guard.HaError("run-start carried no usable audio handler id")
                marks["t_audio_end"] = await self._send_audio(handler, audio, realtime)
                sent_audio = True
            if event.get("type") == "run-end":
                marks["t_run_end"] = t
                return {"events": events, "marks": marks}

    async def _send_audio(self, handler, chunks, realtime=False):
        prefix, total, count = bytes([handler]), 0, 0
        last = self._now()
        started, due = self._clock(), 0.0
        for chunk in chunks:
            if type(chunk) is not bytes or not 0 < len(chunk) <= MAX_FRAME_BYTES:
                raise ha_guard.HaError("audio chunks must be non-empty bytes of at most 64 KiB")
            total += len(chunk)
            if total > MAX_AUDIO_BYTES:
                raise ha_guard.HaError("audio is longer than the 2 MiB limit")
            if realtime:
                # A chunk leaves when the audio before it has played; a late one is not hurried.
                wait = started + due - self._clock()
                if wait > 0:
                    await asyncio.sleep(wait)
                due += len(chunk) / BYTES_PER_SECOND
            await self._ws.send(prefix + chunk)
            last, count = self._now(), count + 1
        await self._ws.send(prefix)  # the empty frame ends the stream
        self._record("send", {"type": "audio-sent", "chunks": count, "bytes": total}, last)
        return last

    # ----------------------------------------------------------------- recording

    def save_events(self, path, *, helper=None, deny=()):
        """Write every recorded event as scrubbed JSON lines. The text is built and checked
        first and written through a temporary file, so a failure leaves no file at `path`
        and an existing file untouched."""
        scrub = ha_env.load_repo_module("scrub", "tools", "ci", "scrub.py")
        helper = helper or self._env.helper_entity
        deny = tuple(deny) + (self._env.bearer(),)
        lines = [scrub.dumps(scrub.scrub_json(event, helper, deny)) + "\n"
                 for event in self.events]
        text = "".join(lines)
        if scrub.verify_output(text, "ha-json", helper, deny):
            raise ha_guard.HaError("the scrubbed events still fail the scrub check; nothing written")
        scrub.write_atomic(path, [text])
        return len(lines)


def _json(message):
    return json.dumps(message, separators=(",", ":"), ensure_ascii=True)
