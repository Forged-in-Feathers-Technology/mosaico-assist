#!/usr/bin/env python3
"""Tests for tools/host/soak_driver.py against a local http.server stub on 127.0.0.1."""
import io
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "host"))
import soak_driver  # noqa: E402

SESSION = "0123456789abcdef0123456789abcdef"


class Stub(BaseHTTPRequestHandler):
    seen = []
    status = 202

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        Stub.seen.append((self.path, json.loads(body or b"{}")))
        if self.path == "/api/webim/sessions":
            code, reply = 201, {"session": SESSION}
        else:
            code, reply = Stub.status, {"state": "queued"}
        data = json.dumps(reply).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class DriverCases(unittest.TestCase):
    def setUp(self):
        Stub.seen, Stub.status = [], 202
        self.server = HTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def drive(self):
        out = io.StringIO()
        code = soak_driver.run(self.url, 1.0, 0.5, scale=120.0, out=out)
        return code, out.getvalue()

    def test_screen_requests_go_to_the_web_chat_send_route(self):
        code, text = self.drive()
        self.assertEqual(code, 0, text)
        self.assertEqual(Stub.seen[0][0], "/api/webim/sessions")
        sends = [b for p, b in Stub.seen if p == "/api/webim/send"]
        self.assertEqual(len(sends), 2)
        self.assertEqual(sends[0]["session"], SESSION)
        self.assertIn("list screen", sends[0]["text"])
        self.assertNotEqual(sends[0]["client_message_id"], sends[1]["client_message_id"])
        self.assertIn("screen request sent", text)

    def test_a_rejected_send_is_reported_and_exits_1(self):
        Stub.status = 500
        code, text = self.drive()
        self.assertEqual(code, 1)
        self.assertIn("FAILED", text)

    def test_checklist_lists_the_manual_steps(self):
        text = "\n".join(e[2] for e in soak_driver.build_schedule(60, 6))
        for phrase in ("SAY a turn", "announcement", "set a timer", "SHOW your face",
                       "HIDE your face"):
            self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
