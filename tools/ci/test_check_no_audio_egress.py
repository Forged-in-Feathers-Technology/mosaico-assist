#!/usr/bin/env python3
"""Tests for check_no_audio_egress.py (VOX-02 leg a): synthetic captures built in memory.

No board and no real traffic is involved. Addresses below are documentation ranges."""
import base64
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


def frame_for(link, ip_bytes):
    """Link-layer framing of one IPv4 packet: Ethernet 1, raw 101, Linux SLL 113, SLL2 276."""
    if link == 1:
        return b"\x02\x00\x00\x00\x00\x01" + b"\x02\x00\x00\x00\x00\x02" + b"\x08\x00" + ip_bytes
    if link == 113:
        return struct.pack(">HHH8sH", 0, 1, 6, b"\x00" * 8, 0x0800) + ip_bytes
    if link == 276:
        return struct.pack(">HHIHBB8s", 0x0800, 0, 1, 1, 0, 6, b"\x00" * 8) + ip_bytes
    return ip_bytes


def pcap_file(packets, link=1, order="<", nano=False):
    """packets: list of (timestamp, ip_bytes), framed for the link type."""
    magic = 0xA1B23C4D if nano else 0xA1B2C3D4
    out = struct.pack(order + "IHHiIII", magic, 2, 4, 0, 0, 65535, link)
    for ts, ip in sorted(packets, key=lambda p: p[0]):
        frame = frame_for(link, ip)
        sec = int(ts)
        frac = int(round((ts - sec) * (1_000_000_000 if nano else 1_000_000)))
        out += struct.pack(order + "IIII", sec, frac, len(frame), len(frame)) + frame
    return out


def pcapng_file(packets, link=1, order="<", resolution=6, simple_tail=()):
    """packets: (timestamp, ip_bytes) as enhanced packet blocks. `simple_tail` packets
    (ip_bytes only) follow as simple packet blocks, which carry no timestamp."""
    def block(btype, body):
        body += b"\x00" * (-len(body) % 4)
        total = len(body) + 12
        return struct.pack(order + "II", btype, total) + body + struct.pack(order + "I", total)
    out = block(0x0A0D0D0A, struct.pack(order + "IHHq", 0x1A2B3C4D, 1, 0, -1))
    options = struct.pack(order + "HH", 9, 1) + bytes([resolution]) + b"\x00" * 3
    options += struct.pack(order + "HH", 0, 0)
    out += block(1, struct.pack(order + "HHI", link, 0, 65535) + options)
    for ts, ip in sorted(packets, key=lambda p: p[0]):
        frame = frame_for(link, ip)
        ticks = int(round(ts * 10 ** resolution))
        out += block(6, struct.pack(order + "IIIII", 0, ticks >> 32, ticks & 0xFFFFFFFF,
                                    len(frame), len(frame)) + frame)
    for ip in simple_tail:
        frame = frame_for(link, ip)
        out += block(3, struct.pack(order + "I", len(frame)) + frame)
    return out


FORMATS = {
    "pcap-eth": lambda p: pcap_file(p),
    "pcap-ns-be": lambda p: pcap_file(p, order=">", nano=True),
    "pcap-raw": lambda p: pcap_file(p, link=101),
    "pcap-sll": lambda p: pcap_file(p, link=113),
    "pcap-sll2": lambda p: pcap_file(p, link=276),
    "pcapng-eth": lambda p: pcapng_file(p),
    "pcapng-be-ns": lambda p: pcapng_file(p, order=">", resolution=9),
    "pcapng-sll": lambda p: pcapng_file(p, link=113),
    "pcapng-sll2": lambda p: pcapng_file(p, link=276),
    "pcapng-raw": lambda p: pcapng_file(p, link=101),
}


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


# The sample nonce of RFC 6455 section 1.3 ("the sample nonce", base64), built at runtime: written
# as a literal after "Key: " it matches gitleaks' generic-api-key rule though it is public.
RFC6455_SAMPLE_KEY = base64.b64encode(b"the sample nonce")
UPGRADE = (b"GET /api/websocket HTTP/1.1\r\nHost: homeassistant\r\nUpgrade: websocket\r\n"
           b"Connection: Upgrade\r\nSec-WebSocket-Key: " + RFC6455_SAMPLE_KEY + b"\r\n"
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


def client_hello(sni):
    """One TLS ClientHello record with a supported_versions extension before server_name."""
    name = sni.encode()
    entry = struct.pack(">BH", 0, len(name)) + name
    listing = struct.pack(">H", len(entry)) + entry
    exts = struct.pack(">HH", 43, 3) + b"\x02\x03\x04" + struct.pack(">HH", 0, len(listing)) + listing
    body = (b"\x03\x03" + b"\x00" * 32 + b"\x00" + struct.pack(">H", 4) + b"\x13\x01\x13\x02" +
            b"\x01\x00" + struct.pack(">H", len(exts)) + exts)
    hs = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x01" + struct.pack(">H", len(hs)) + hs


def upstream(proto, dst, sport, dport, t0, seconds, per_second, seq=2000, chunk=1000):
    """Device-to-`dst` payload at `per_second` bytes in each of `seconds` whole seconds."""
    pkts = []
    for i in range(seconds):
        left, k = per_second, 0
        while left > 0:
            size = min(chunk, left)
            ts = t0 + i + 0.01 + k * 0.05
            if proto == "udp":
                pkts.append((ts, udp_ip(DEV, dst, sport, dport, b"\xaa" * size)))
            else:
                pkts.append((ts, tcp_ip(DEV, dst, sport, dport, seq, b"\x17" * size)))
                seq += size
            left -= size
            k += 1
    return pkts, seq


def tls_flow(sni, t0, seconds, per_second, dst="198.51.100.7", dport=443, sport=41000):
    """A TCP flow whose first upstream bytes are a ClientHello for `sni`."""
    hello = client_hello(sni)
    pkts = [(t0, tcp_ip(DEV, dst, sport, dport, 7000, flags=0x02)),
            (t0 + 0.001, tcp_ip(dst, DEV, dport, sport, 9000, flags=0x12)),
            (t0 + 0.02, tcp_ip(DEV, dst, sport, dport, 7001, hello))]
    more, _ = upstream("tcp", dst, sport, dport, t0 + 0.1, seconds, per_second,
                       seq=7001 + len(hello))
    return pkts + more


def span():
    """Two packets between other hosts that stretch the capture to 300 s."""
    return [(BASE, tcp_ip("192.0.2.50", "192.0.2.51", 1, 2, 1, b"", 0x10)),
            (BASE + 300, tcp_ip("192.0.2.50", "192.0.2.51", 1, 2, 2, b"", 0x10))]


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


class RequireHaFlowCases(unittest.TestCase):
    """--require-ha-flow: a capture that never saw the device talk to HA cannot pass."""

    def blind(self):
        # mDNS and SNTP from the device plus other hosts stretching the capture to 300 s
        return pcap_file([
            (BASE + 2, udp_ip(DEV, "224.0.0.251", 5353, 5353, b"m" * 60)),
            (BASE + 3, udp_ip(DEV, "192.0.2.1", 50001, 123, b"n" * 48)),
        ] + span())

    def test_capture_without_a_ha_ws_flow_is_incomplete(self):
        code, out, err, report = judge(self.blind(), ["--require-ha-flow"])
        self.assertEqual(code, 3, out + err)
        self.assertEqual(report["verdict"], "INCOMPLETE")
        self.assertEqual(report["reasons"], ["no-ha-ws-flow"])
        self.assertIn("no-ha-ws-flow", out)

    def test_capture_with_an_idle_ha_ws_flow_passes(self):
        code, out, err, report = judge(idle_capture(), ["--require-ha-flow"])
        self.assertEqual(code, 0, out + err)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(classes(report), ["ha-ws"])

    def test_binary_frame_still_fails_with_the_flag(self):
        frames = idle_frames() + [(100.0, ws_frame(2, b"\x01" + b"\x00" * 640))]
        data = pcap_file(ws_session(frames) +
                         [(BASE + 300, tcp_ip(HA, DEV, HA_PORT, 40000, 9, b"", 0x10))])
        code, out, err, report = judge(data, ["--require-ha-flow"])
        self.assertEqual(code, 1, out + err)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("binary-ws-frame", report["reasons"])

    def test_fail_outranks_a_missing_ha_flow(self):
        pkts, _ = upstream("udp", "198.51.100.9", 50000, 9999, BASE, 5, 32000)
        code, out, err, report = judge(pcap_file(pkts + span()), ["--require-ha-flow"])
        self.assertEqual(code, 1, out + err)
        self.assertIn("audio-shaped", report["reasons"])
        self.assertIn("no-ha-ws-flow", report["reasons"])

    def test_without_the_flag_the_blind_capture_still_passes(self):
        code, out, err, report = judge(self.blind())
        self.assertEqual(code, 0, out + err)
        self.assertEqual(report["verdict"], "PASS")


class AudioShapedCases(unittest.TestCase):
    def verdict(self, packets, **kw):
        return judge(pcap_file(packets + span()), **kw)

    def test_udp_32000_bytes_per_second_for_5_seconds_fails(self):
        pkts, _ = upstream("udp", "198.51.100.9", 5000, 6000, BASE + 10, 5, 32000)
        code, out, err, report = self.verdict(pkts)
        self.assertEqual(code, 1, out + err)
        self.assertIn("audio-shaped", report["reasons"])
        self.assertTrue(report["flows"][0]["audio_shaped"])
        self.assertIn("AUDIO-SHAPED", out)

    def test_udp_7999_bytes_per_second_for_60_seconds_passes(self):
        pkts, _ = upstream("udp", "198.51.100.9", 5000, 6000, BASE + 10, 60, 7999)
        code, out, err, report = self.verdict(pkts)
        self.assertEqual(code, 0, out + err)
        self.assertFalse(report["flows"][0]["audio_shaped"])

    def test_threshold_needs_three_consecutive_seconds(self):
        a, _ = upstream("udp", "198.51.100.9", 5000, 6000, BASE + 10, 2, 9000)
        b, _ = upstream("udp", "198.51.100.9", 5000, 6000, BASE + 13, 2, 9000)   # gap at 12
        code, out, err, report = self.verdict(a + b)
        self.assertEqual(code, 0, out + err)
        c, _ = upstream("udp", "198.51.100.9", 5000, 6000, BASE + 12, 1, 9000)    # fills the gap
        code, out, err, report = self.verdict(a + b + c)
        self.assertEqual(code, 1, out + err)

    def test_whitelisted_region_host_with_small_traffic_is_classified_and_passes(self):
        code, out, err, report = self.verdict(tls_flow("gspe1-ssl.ls.apple.com", BASE + 5, 1, 2000))
        self.assertEqual(code, 0, out + err)
        self.assertEqual(classes(report), ["region_service"])
        self.assertTrue(report["flows"][0]["tls_sni_listed"])
        self.assertIn("region_service", out)

    def test_whitelist_never_excuses_audio_shaped_volume(self):
        for host in ("gspe1-ssl.ls.apple.com", "mosaico-asr.espressif.com.cn", "as.esp-claw.com"):
            code, out, err, report = self.verdict(tls_flow(host, BASE + 5, 4, 9000))
            self.assertEqual(code, 1, host + out + err)
            self.assertIn("audio-shaped", report["reasons"])
            self.assertIn(report["flows"][0]["class"], ("region_service", "trial_provider"))

    def test_trial_provider_hosts_are_classified(self):
        for host in ("as.esp-claw.com", "mosaico-asr.espressif.com.cn"):
            code, out, err, report = self.verdict(tls_flow(host, BASE + 5, 1, 1500))
            self.assertEqual(code, 0, out + err)
            self.assertEqual(classes(report), ["trial_provider"])

    def test_background_services_are_classified_and_counted(self):
        pkts = [
            (BASE + 1, udp_ip(DEV, "192.0.2.1", 50000, 53, b"q" * 40)),
            (BASE + 1.1, udp_ip("192.0.2.1", DEV, 53, 50000, b"a" * 90)),
            (BASE + 2, udp_ip(DEV, "224.0.0.251", 5353, 5353, b"m" * 60)),
            (BASE + 3, udp_ip(DEV, "192.0.2.1", 50001, 123, b"n" * 48)),
            (BASE + 3.1, udp_ip("192.0.2.1", DEV, 123, 50001, b"n" * 48)),
            (BASE + 4, udp_ip(DEV, "255.255.255.255", 68, 67, b"d" * 300)),
        ]
        code, out, err, report = self.verdict(pkts)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(sorted(classes(report)), ["dhcp", "dns", "mdns", "sntp"])
        dns = report["classes"]["dns"]
        self.assertEqual((dns["packets_up"], dns["bytes_up"], dns["packets_down"],
                          dns["bytes_down"]), (1, 40, 1, 90))
        self.assertEqual(report["classes"]["dhcp"]["bytes_up"], 300)
        for name in ("dns", "mdns", "sntp", "dhcp"):
            self.assertIn(name, out)

    def test_unknown_sni_is_listed_as_unclassified_and_never_dropped(self):
        secret = "printer.family-name.example"
        code, out, err, report = self.verdict(tls_flow(secret, BASE + 5, 1, 1200))
        self.assertEqual(code, 0, out + err)
        self.assertEqual(classes(report), ["unclassified"])
        self.assertIs(report["flows"][0]["tls_sni_listed"], False)
        self.assertEqual(report["flows"][0]["bytes_up"], len(client_hello(secret)) + 1200)
        self.assertNotIn(secret, json.dumps(report) + out + err)

    def test_tls_to_the_ha_port_is_ha_wss(self):
        code, out, err, report = self.verdict(
            tls_flow("ha.family-name.example", BASE + 5, 1, 800, dst=HA, dport=HA_PORT))
        self.assertEqual(code, 0, out + err)
        self.assertEqual(classes(report), ["ha-wss"])

    def test_unclassified_flow_with_audio_volume_fails(self):
        pkts, _ = upstream("tcp", "198.51.100.9", 5000, 6000, BASE + 10, 4, 12000)
        code, out, err, report = self.verdict(pkts)
        self.assertEqual(code, 1, out + err)
        self.assertEqual(classes(report), ["unclassified"])

    def test_report_with_all_classes_holds_no_dotted_quad_or_port(self):
        pkts = tls_flow("gspe1-ssl.ls.apple.com", BASE + 5, 1, 500)
        pkts += [(BASE + 1, udp_ip(DEV, "192.0.2.1", 50000, 53, b"q" * 40))]
        code, out, err, report = self.verdict(pkts)
        text = json.dumps(report) + out
        self.assertFalse(DOTTED_QUAD.search(text))
        for number in ("41000", "50000", "40000"):
            self.assertNotIn(number, text)


class FormatCases(unittest.TestCase):
    """The same traffic written in every supported container and link type."""

    def scenarios(self):
        idle = ws_session(idle_frames()) + [
            (BASE + 300, tcp_ip(HA, DEV, HA_PORT, 40000, 99999, b"", 0x10))]
        binary = ws_session(idle_frames() + [(100.0, ws_frame(2, b"\x01" * 200))],
                            split_at=len(idle_frames())) + [
            (BASE + 300, tcp_ip(HA, DEV, HA_PORT, 40000, 99999, b"", 0x10))]
        audio, _ = upstream("udp", "198.51.100.9", 5000, 6000, BASE + 10, 5, 32000)
        return [("idle", idle, 0, "PASS"), ("binary", binary, 1, "FAIL"),
                ("audio", audio + span(), 1, "FAIL"),
                ("short", ws_session(idle_frames(100)), 3, "INCOMPLETE")]

    def test_every_format_gives_the_same_verdict(self):
        for fmt, build in FORMATS.items():
            for name, packets, code_expected, verdict_expected in self.scenarios():
                code, out, err, report = judge(build(packets))
                self.assertEqual((code, report["verdict"] if report else None),
                                 (code_expected, verdict_expected), "%s %s: %s%s" % (fmt, name, out, err))

    def test_pcapng_simple_packet_blocks_are_read(self):
        extra = udp_ip(DEV, "198.51.100.9", 5000, 6000, b"s" * 77)
        data = pcapng_file(ws_session(idle_frames()), simple_tail=[extra])
        code, out, err, report = judge(data, ["--min-seconds", "100"])
        self.assertEqual(code, 0, out + err)
        udp = [f for f in report["flows"] if f["transport"] == "udp"]
        self.assertEqual([f["bytes_up"] for f in udp], [77])

    def test_unsupported_link_type_exits_2(self):
        data = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 105)   # 802.11
        code, out, err, report = judge(data)
        self.assertEqual(code, 2, out + err)

    def test_pcapng_without_interface_description_exits_2(self):
        good = pcapng_file(ws_session(idle_frames()))
        shb_len = struct.unpack_from("<I", good, 4)[0]
        idb_len = struct.unpack_from("<I", good, shb_len + 4)[0]
        broken = good[:shb_len] + good[shb_len + idb_len:]
        code, out, err, report = judge(broken)
        self.assertEqual(code, 2, out + err)


if __name__ == "__main__":
    unittest.main()
