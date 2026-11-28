#!/usr/bin/env python3
"""Tests for check_no_audio_egress.py (VOX-02 leg a): synthetic captures built in memory.

No board and no real traffic is involved. Addresses below are documentation ranges."""
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "check_no_audio_egress.py"

DEV = "192.0.2.10"
HA = "192.0.2.20"
HA_PORT = 8123
BASE = 1_700_000_000        # capture start, whole seconds

DOTTED_QUAD = re.compile(r"([0-9]{1,3}\.){3}[0-9]{1,3}")


# ---------------------------------------------------------------------------------------
# Capture builders

def ip4(text):
    return bytes(int(p) for p in text.split("."))


def ipv4_packet(proto, src, dst, l4):
    total = 20 + len(l4)
    return struct.pack(">BBHHHBBH4s4s", 0x45, 0, total, 0, 0, 64, proto, 0,
                       ip4(src), ip4(dst)) + l4


def tcp_ip(src, dst, sport, dport, seq, payload=b"", flags=0x18):
    l4 = struct.pack(">HHIIBBHHH", sport, dport, seq & 0xFFFFFFFF, 0, 5 << 4, flags, 65535, 0,
                     0) + payload
    return ipv4_packet(6, src, dst, l4)


def udp_ip(src, dst, sport, dport, payload=b""):
    l4 = struct.pack(">HHHH", sport, dport, 8 + len(payload), 0) + payload
    return ipv4_packet(17, src, dst, l4)


def ethernet(ip_bytes):
    return b"\x02\x00\x00\x00\x00\x01" + b"\x02\x00\x00\x00\x00\x02" + b"\x08\x00" + ip_bytes


def pcap_file(packets, link=1, order="<", nano=False):
    """packets: list of (timestamp, ip_bytes). Ethernet framing is added for link 1."""
    magic = 0xA1B23C4D if nano else 0xA1B2C3D4
    out = struct.pack(order + "IHHiIII", magic, 2, 4, 0, 0, 65535, link)
    for ts, ip in sorted(packets, key=lambda p: p[0]):
        frame = ethernet(ip) if link == 1 else ip
        sec = int(ts)
        frac = int(round((ts - sec) * (1_000_000_000 if nano else 1_000_000)))
        out += struct.pack(order + "IIII", sec, frac, len(frame), len(frame)) + frame
    return out


def ws_frame(opcode, payload=b"", masked=True, fin=True):
    first = (0x80 if fin else 0) | opcode
    n = len(payload)
    if n < 126:
        head = struct.pack(">BB", first, (0x80 if masked else 0) | n)
    elif n < 65536:
        head = struct.pack(">BBH", first, (0x80 if masked else 0) | 126, n)
    else:
        head = struct.pack(">BBQ", first, (0x80 if masked else 0) | 127, n)
    if masked:
        key = b"\x11\x22\x33\x44"
        body = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
        return head + key + body
    return head + payload


UPGRADE = (b"GET /api/websocket HTTP/1.1\r\nHost: homeassistant\r\nUpgrade: websocket\r\n"
           b"Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
           b"Sec-WebSocket-Version: 13\r\n\r\n")
SWITCH = (b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
          b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n\r\n")


def ws_session(frames, sport=40000, t0=BASE, split_at=None, dev=DEV, ha=HA, port=HA_PORT):
    """Packets of one device-to-HA WebSocket connection. `frames` is a list of
    (offset_seconds, frame_bytes) sent by the device after the upgrade. `split_at` cuts the
    frame stream sent at that index into two segments in the middle of the frame."""
    pkts = []
    pkts.append((t0, tcp_ip(dev, ha, sport, port, 1000, flags=0x02)))
    pkts.append((t0 + 0.001, tcp_ip(ha, dev, port, sport, 5000, flags=0x12)))
    pkts.append((t0 + 0.002, tcp_ip(dev, ha, sport, port, 1001, flags=0x10)))
    cseq = 1001
    pkts.append((t0 + 0.01, tcp_ip(dev, ha, sport, port, cseq, UPGRADE)))
    cseq += len(UPGRADE)
    sseq = 5001
    pkts.append((t0 + 0.02, tcp_ip(ha, dev, port, sport, sseq, SWITCH)))
    sseq += len(SWITCH)
    server_frame = ws_frame(1, b'{"type":"auth_required"}', masked=False)
    pkts.append((t0 + 0.03, tcp_ip(ha, dev, port, sport, sseq, server_frame)))
    sseq += len(server_frame)
    for index, (offset, frame) in enumerate(frames):
        if split_at == index:
            half = len(frame) // 2
            pkts.append((t0 + offset, tcp_ip(dev, ha, sport, port, cseq, frame[:half])))
            pkts.append((t0 + offset + 0.001,
                         tcp_ip(dev, ha, sport, port, cseq + half, frame[half:])))
        else:
            pkts.append((t0 + offset, tcp_ip(dev, ha, sport, port, cseq, frame)))
        cseq += len(frame)
        reply = ws_frame(1, b'{"type":"pong"}', masked=False)
        pkts.append((t0 + offset + 0.002, tcp_ip(ha, dev, port, sport, sseq, reply)))
        sseq += len(reply)
    return pkts


def idle_frames(seconds=300):
    frames = [(0.1, ws_frame(1, b'{"type":"auth","access_token":"x"}'))]
    for t in range(30, seconds, 30):
        frames.append((float(t), ws_frame(9, b"")))
        frames.append((t + 0.5, ws_frame(1, b'{"id":1,"type":"ping"}')))
    frames.append((float(seconds) - 0.01, ws_frame(10, b"")))
    return frames


def idle_capture(extra=(), seconds=300):
    packets = ws_session(idle_frames(seconds))
    packets.append((BASE + seconds, tcp_ip(HA, DEV, HA_PORT, 40000, 99999, b"", 0x10)))
    packets.extend(extra)
    return pcap_file(packets)


def run_script(args, data=None, name="cap.pcap"):
    """Run the script as a subprocess. Returns (exit code, stdout, stderr, json report)."""
    with tempfile.TemporaryDirectory() as tmp:
        argv = [sys.executable, str(SCRIPT)] + list(args)
        report_path = os.path.join(tmp, "report.json")
        if data is not None:
            path = os.path.join(tmp, name)
            with open(path, "wb") as handle:
                handle.write(data)
            argv += ["--json-out", report_path, path]
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        report = None
        if os.path.exists(report_path):
            with open(report_path, encoding="utf-8") as handle:
                report = json.load(handle)
        return proc.returncode, proc.stdout, proc.stderr, report


def judge(data, extra_args=()):
    return run_script(["--device-ip", DEV] + list(extra_args), data)


def classes(report):
    return [f["class"] for f in report["flows"]]


# ---------------------------------------------------------------------------------------

class TracerCases(unittest.TestCase):
    def test_idle_websocket_link_passes(self):
        code, out, err, report = judge(idle_capture())
        self.assertEqual(code, 0, out + err)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["reasons"], [])
        self.assertEqual(classes(report), ["ha-ws"])
        ws = report["flows"][0]["ws"]
        self.assertEqual(ws["binary"], 0)
        self.assertGreaterEqual(ws["text"], 10)
        self.assertGreaterEqual(ws["ping"], 9)
        self.assertEqual(ws["pong"], 1)
        self.assertGreaterEqual(report["duration_s"], 299)

    def test_report_holds_no_dotted_quad(self):
        code, out, err, report = judge(idle_capture())
        self.assertEqual(code, 0)
        self.assertFalse(DOTTED_QUAD.search(json.dumps(report)))
        self.assertFalse(DOTTED_QUAD.search(out + err))
        self.assertNotIn(DEV, json.dumps(report) + out + err)

    def test_one_binary_frame_fails(self):
        frames = idle_frames() + [(100.0, ws_frame(2, b"\x01" + b"\x00" * 640))]
        data = pcap_file(ws_session(frames) + [(BASE + 300, tcp_ip(HA, DEV, HA_PORT, 40000, 9, b"", 0x10))])
        code, out, err, report = judge(data)
        self.assertEqual(code, 1, out + err)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("binary-ws-frame", report["reasons"])
        self.assertEqual(report["flows"][0]["ws"]["binary"], 1)

    def test_binary_frame_split_across_two_segments_is_found(self):
        frames = idle_frames()
        frames.append((100.0, ws_frame(2, b"\x01" + b"\x7f" * 400)))
        data = pcap_file(ws_session(frames, split_at=len(frames) - 1) +
                         [(BASE + 300, tcp_ip(HA, DEV, HA_PORT, 40000, 9, b"", 0x10))])
        code, out, err, report = judge(data)
        self.assertEqual(code, 1, out + err)
        self.assertEqual(report["flows"][0]["ws"]["binary"], 1)

    def test_out_of_order_and_retransmitted_segments_still_find_it(self):
        frame = ws_frame(2, b"\x01" + b"\x55" * 300)
        packets = ws_session([(0.1, ws_frame(1, b"{}"))])
        # the device's next sequence number after the upgrade and the one text frame
        seq = 1001 + len(UPGRADE) + len(ws_frame(1, b"{}"))
        half = len(frame) // 2
        late = tcp_ip(DEV, HA, 40000, HA_PORT, seq, frame[:half])
        early = tcp_ip(DEV, HA, 40000, HA_PORT, seq + half, frame[half:])
        packets += [(BASE + 1.0, early), (BASE + 1.1, late), (BASE + 1.2, late)]
        packets.append((BASE + 300, tcp_ip(HA, DEV, HA_PORT, 40000, 9, b"", 0x10)))
        code, out, err, report = judge(pcap_file(packets))
        self.assertEqual(code, 1, out + err)
        self.assertEqual(report["flows"][0]["ws"]["binary"], 1)

    def test_short_capture_is_incomplete_never_pass(self):
        code, out, err, report = judge(idle_capture(seconds=100))
        self.assertEqual(code, 3, out + err)
        self.assertEqual(report["verdict"], "INCOMPLETE")
        self.assertIn("capture-too-short", report["reasons"])

    def test_min_seconds_can_be_lowered(self):
        code, out, err, report = judge(idle_capture(seconds=100), ["--min-seconds", "60"])
        self.assertEqual(code, 0, out + err)

    def test_not_a_capture_exits_2(self):
        code, out, err, report = judge(b"this is not a packet capture, just text\n" * 20)
        self.assertEqual(code, 2, out + err)
        self.assertIsNone(report)

    def test_truncated_global_header_exits_2(self):
        code, _, _, _ = judge(b"\xd4\xc3\xb2\xa1\x02\x00")
        self.assertEqual(code, 2)

    def test_missing_file_exits_2(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "--device-ip", DEV,
                               "/nonexistent/capture.pcap"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)

    def test_missing_device_ip_exits_64(self):
        code, _, err, _ = run_script([], idle_capture())
        self.assertEqual(code, 64, err)

    def test_bad_device_ip_exits_64(self):
        code, _, err, _ = run_script(["--device-ip", "not-an-address"], idle_capture())
        self.assertEqual(code, 64, err)

    def test_big_endian_and_nanosecond_pcap_read_the_same(self):
        packets = ws_session(idle_frames()) + [
            (BASE + 300, tcp_ip(HA, DEV, HA_PORT, 40000, 99999, b"", 0x10))]
        for order, nano in ((">", False), ("<", True), (">", True)):
            code, out, err, report = judge(pcap_file(packets, order=order, nano=nano))
            self.assertEqual(code, 0, "%s %s: %s%s" % (order, nano, out, err))


if __name__ == "__main__":
    unittest.main()
