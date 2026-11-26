#!/usr/bin/env python3
"""Tests for push_config (plan 01-13, D-06, D-08): nothing is sent unless ExposureGate accepts.

    python3 -m unittest discover -s spikes/04-mcp/scripts -p 'test_push_config.py'

A loopback listener stands in for the device and counts connections. Tokens are made up at run
time."""
import json
import secrets
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "common"))
import ha_env  # noqa: E402
import ha_guard  # noqa: E402
import push_config  # noqa: E402

HELPER_ENTITY = "input_boolean." + "mosaico_test_lamp"
HELPER_NAME = "mosaico test lamp"


class Listener:
    def __init__(self, reply=b"OK\n"):
        self.reply = reply
        self.lines = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)

    def serve(self):
        self.sock.settimeout(3)
        try:
            while True:
                conn, _ = self.sock.accept()
                with conn:
                    data = b""
                    while not data.endswith(b"\n"):
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    self.lines.append(data)
                    conn.sendall(self.reply)
        except OSError:
            pass

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.sock.close()
        self.thread.join(5)


def make_env():
    return ha_env.HaEnv("tk" + secrets.token_urlsafe(36), "%s://%s:%d" % ("http", "127.0.0.1", 8123), None, None,
                        HELPER_ENTITY, HELPER_NAME, None)


class ExposureRequired(unittest.TestCase):
    def test_no_exposure_record_sends_nothing(self):
        env = make_env()
        with tempfile.TemporaryDirectory() as tmp, Listener() as device:
            missing = ha_guard.ExposureGate(path=Path(tmp) / "none.json")
            with self.assertRaises(ha_guard.Refused) as raised:
                push_config.send_config("127.0.0.1", "123456", env, port=device.port, gate=missing)
            self.assertEqual(raised.exception.code, "no-exposure")
        self.assertEqual(device.lines, [])

    def test_accepted_gate_sends_one_line_and_reports_ok(self):
        env = make_env()
        with tempfile.TemporaryDirectory() as tmp, Listener() as device:
            gate = ha_guard.ExposureGate(path=Path(tmp) / "ha_exposure.json")
            gate.write(env, {})
            self.assertTrue(push_config.send_config("127.0.0.1", "123456", env, port=device.port, gate=gate))
        self.assertEqual(len(device.lines), 1)
        sent = json.loads(device.lines[0])
        self.assertEqual(sent["nonce"], "123456")
        self.assertIs(sent["allow_call"], True)
        self.assertEqual(sent["helper_name"], HELPER_NAME)
        self.assertEqual(sent[push_config.T], env.bearer())


if __name__ == "__main__":
    unittest.main()
