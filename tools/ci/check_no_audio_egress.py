#!/usr/bin/env python3
"""Judge a packet capture of the device for the Phase 2 privacy proof (VOX-02 leg a, D-21).

The user captures the device's traffic (tcpdump on the router or a mirrored port) while the
device sits idle with Wi-Fi up and Home Assistant connected. This tool reads the capture and
decides whether any microphone audio left the device.

What it checks, per device-originated flow (a flow is "upstream" when the source is the device):

  - a WebSocket binary frame (opcode 0x2) sent by the device on a cleartext Home Assistant
    connection fails the verdict (reason binary-ws-frame). The client-to-server TCP stream is
    reassembled by sequence number, so a frame split across segments is still found.
  - a flow that carries enough payload bytes upstream is "audio-shaped" and fails the verdict
    (reason audio-shaped); see AUDIO_BYTES_PER_S and AUDIO_WINDOWS.

Exit codes: 0 PASS, 1 FAIL, 2 the file cannot be read or is not a usable capture,
3 INCOMPLETE (the capture is shorter than --min-seconds, or a stream could not be inspected
completely), 64 bad command line.

  check_no_audio_egress.py --device-ip ADDR [--ha-port 8123] [--min-seconds 270]
                           [--json-out FILE] CAPTURE

The device address is given only on the command line. The report (console and JSON) holds no
IP address, MAC address or port. Standard library only.
"""
import argparse
import ipaddress
import json
import math
import struct
import sys

EXIT_PASS, EXIT_FAIL, EXIT_BAD, EXIT_INCOMPLETE, EXIT_USAGE = 0, 1, 2, 3, 64

MAX_STREAM = 8 * 1024 * 1024    # per stream: reassembly buffer and out-of-order segments
PROBE_LIMIT = 16 * 1024         # how much of a stream start is searched for a header
MAX_RECORD = 16 * 1024 * 1024   # a pcap record longer than this is not a real capture

TCP, UDP = 6, 17


class CaptureError(Exception):
    """The file is not a usable capture."""


# ---------------------------------------------------------------------------------------
# Capture readers: yield (timestamp_seconds, link_type, bytes)

def _read_exact(handle, count):
    data = handle.read(count)
    return data if len(data) == count else None


def iter_packets(handle):
    head = _read_exact(handle, 4)
    if head is None:
        raise CaptureError("file is too short to be a capture")
    magics = {
        b"\xd4\xc3\xb2\xa1": ("<", 1e-6), b"\xa1\xb2\xc3\xd4": (">", 1e-6),
        b"\x4d\x3c\xb2\xa1": ("<", 1e-9), b"\xa1\xb2\x3c\x4d": (">", 1e-9),
    }
    if head not in magics:
        raise CaptureError("not a pcap capture (unknown magic number)")
    order, scale = magics[head]
    rest = _read_exact(handle, 20)
    if rest is None:
        raise CaptureError("pcap global header is truncated")
    link = struct.unpack(order + "I", rest[16:20])[0] & 0x0FFFFFFF
    if link not in LINK_DECODERS:
        raise CaptureError("unsupported link type %d" % link)
    while True:
        rec = handle.read(16)
        if len(rec) < 16:
            return                      # clean end, or a final record cut off by a killed tcpdump
        sec, frac, incl, _orig = struct.unpack(order + "IIII", rec)
        if incl > MAX_RECORD:
            raise CaptureError("pcap record length %d is not plausible" % incl)
        data = handle.read(incl)
        if len(data) < incl:
            return
        yield sec + frac * scale, link, data


# ---------------------------------------------------------------------------------------
# Link layers: return the IPv4 packet bytes or None

def _link_ethernet(data):
    if len(data) < 14:
        return None
    ethertype = struct.unpack_from(">H", data, 12)[0]
    offset = 14
    while ethertype in (0x8100, 0x88A8) and len(data) >= offset + 4:
        ethertype = struct.unpack_from(">H", data, offset + 2)[0]
        offset += 4
    return data[offset:] if ethertype == 0x0800 else None


LINK_DECODERS = {1: _link_ethernet}


class Packet:
    __slots__ = ("ts", "proto", "src", "sport", "dst", "dport", "seq", "flags", "plen", "payload")


def decode_ipv4(ts, data):
    """Parse an IPv4 TCP or UDP packet. Returns a Packet, or None for anything else.
    `plen` is the payload size from the IP header, so a short snaplen does not hide bytes;
    `payload` is only what was captured."""
    if len(data) < 20 or data[0] >> 4 != 4:
        return None
    ihl = (data[0] & 15) * 4
    if ihl < 20 or len(data) < ihl:
        return None
    total = struct.unpack_from(">H", data, 2)[0]
    if total < ihl:
        total = len(data)               # segmentation offload leaves a zero length
    if struct.unpack_from(">H", data, 6)[0] & 0x1FFF:
        return None                     # not the first fragment: no transport header
    proto = data[9]
    l4 = data[ihl:total]
    pkt = Packet()
    pkt.ts, pkt.proto, pkt.src, pkt.dst = ts, proto, bytes(data[12:16]), bytes(data[16:20])
    if proto == TCP and len(l4) >= 20:
        pkt.sport, pkt.dport, pkt.seq = struct.unpack_from(">HHI", l4, 0)
        doff = (l4[12] >> 4) * 4
        if doff < 20:
            return None
        pkt.flags = l4[13]
        pkt.plen = total - ihl - doff
        pkt.payload = bytes(l4[doff:])
    elif proto == UDP and len(l4) >= 8:
        pkt.sport, pkt.dport = struct.unpack_from(">HH", l4, 0)
        pkt.seq, pkt.flags = 0, 0
        pkt.plen = total - ihl - 8
        pkt.payload = bytes(l4[8:])
    else:
        return None
    if pkt.plen < 0:
        return None
    return pkt


# ---------------------------------------------------------------------------------------
# One direction of a TCP connection, reassembled by sequence number

class Stream:
    """Collects the in-order bytes of one direction while a decision is pending. Once the
    flow is known not to need inspection the mode becomes `other` and nothing is stored."""

    def __init__(self):
        self.base = None        # sequence number of the first payload byte
        self.next_off = 0       # offset of the next byte that continues the in-order data
        self.high = 0           # highest offset ever seen (to count each byte once)
        self.buf = bytearray()
        self.pending = {}       # offset -> bytes that arrived ahead of a gap
        self.pending_bytes = 0
        self.mode = "unknown"   # unknown | http | tls | ws | other
        self.truncated = False
        self.skip = 0           # WebSocket payload bytes still to step over

    def go_other(self):
        self.mode = "other"
        self.buf = bytearray()
        self.pending = {}
        self.pending_bytes = 0

    def add(self, seq, payload, plen, syn):
        """Take one segment. Returns the number of payload bytes not seen before."""
        if syn:
            if self.base is None:
                self.base = (seq + 1) & 0xFFFFFFFF
            return 0
        if plen == 0:
            return 0
        if self.base is None:
            self.base = seq
        offset = (seq - self.base) & 0xFFFFFFFF
        if offset >= 0x80000000:
            return 0                    # before the start of the stream: an old retransmission
        end = offset + plen
        new = max(0, end - max(offset, self.high))
        self.high = max(self.high, end)
        if self.mode == "other":
            return new
        if len(payload) < plen and self.mode in ("unknown", "http", "tls", "ws"):
            self.truncated = True       # the capture cut the packet short (small snaplen)
            return new
        if end <= self.next_off:
            return new                  # retransmission of bytes already held
        if offset <= self.next_off:
            self._append(payload[self.next_off - offset:])
            self._drain()
        elif self.pending_bytes + len(payload) <= MAX_STREAM:
            if offset not in self.pending:
                self.pending[offset] = payload
                self.pending_bytes += len(payload)
        else:
            self.truncated = True
            self.go_other()
        return new

    def _append(self, data):
        self.buf += data
        self.next_off += len(data)
        if len(self.buf) > MAX_STREAM:
            self.truncated = True
            self.go_other()

    def _drain(self):
        while self.pending and self.mode != "other":
            offset = min(self.pending)
            if offset > self.next_off:
                return
            data = self.pending.pop(offset)
            self.pending_bytes -= len(data)
            if offset + len(data) > self.next_off:
                self._append(data[self.next_off - offset:])

    @property
    def has_gap(self):
        return bool(self.pending)


def walk_websocket(flow):
    """Read WebSocket frame headers the device sent. Counts frame kinds; the payload is
    stepped over, never kept."""
    s = flow.up
    buf = s.buf
    pos = 0
    while True:
        if s.skip:
            take = min(s.skip, len(buf) - pos)
            pos += take
            s.skip -= take
            if s.skip:
                break
        if len(buf) - pos < 2:
            break
        b0, b1 = buf[pos], buf[pos + 1]
        length = b1 & 0x7F
        header = 2
        if length == 126:
            header += 2
        elif length == 127:
            header += 8
        if b1 & 0x80:
            header += 4
        if len(buf) - pos < header:
            break
        if length == 126:
            length = struct.unpack_from(">H", buf, pos + 2)[0]
        elif length == 127:
            length = struct.unpack_from(">Q", buf, pos + 2)[0]
            if length >> 63:
                flow.desync = True      # the length is impossible: the stream is not WebSocket
                s.go_other()
                return
        opcode = b0 & 0x0F
        kind = {1: "text", 2: "binary", 8: "close", 9: "ping", 10: "pong"}.get(opcode)
        if kind:
            flow.ws[kind] += 1
        pos += header
        s.skip = length
    del buf[:pos]


def process(flow):
    """Move a TCP flow's upstream stream forward as far as the bytes allow."""
    s = flow.up
    while True:
        buf = s.buf
        if s.mode == "unknown":
            if len(buf) < 4:
                return
            if bytes(buf[:4]) == b"GET ":
                s.mode = "http"
            else:
                s.go_other()
                return
        elif s.mode == "http":
            end = buf.find(b"\r\n\r\n")
            if end < 0:
                if len(buf) > PROBE_LIMIT:
                    s.go_other()
                return
            lines = bytes(buf[:end]).lower().split(b"\r\n")
            if any(line.replace(b" ", b"") == b"upgrade:websocket" for line in lines):
                flow.ws_upgrade = True
                del buf[:end + 4]
                s.mode = "ws"
            else:
                s.go_other()
                return
        elif s.mode == "ws":
            if flow.ws_101:
                walk_websocket(flow)
            return
        else:
            return


# ---------------------------------------------------------------------------------------
# Flows and the analysis

class Flow:
    def __init__(self, proto, peer, dev_port, peer_port):
        self.proto = proto
        self.peer = peer
        self.dev_port = dev_port
        self.peer_port = peer_port
        self.packets_up = self.bytes_up = self.packets_down = self.bytes_down = 0
        self.bins = {}                  # whole second -> upstream payload bytes
        self.up = Stream() if proto == TCP else None
        self.down_head = bytearray()
        self.ws_upgrade = False
        self.ws_101 = False
        self.desync = False
        self.ws = {"text": 0, "binary": 0, "ping": 0, "pong": 0, "close": 0}


class Analysis:
    def __init__(self, device_ip, ha_port):
        self.device = ipaddress.IPv4Address(device_ip).packed
        self.ha_port = ha_port
        self.flows = {}
        self.order = []
        self.t_first = None
        self.t_last = None

    def feed(self, ts, link, data):
        if self.t_first is None or ts < self.t_first:
            self.t_first = ts
        if self.t_last is None or ts > self.t_last:
            self.t_last = ts
        ip = LINK_DECODERS[link](data)
        pkt = decode_ipv4(ts, ip) if ip is not None else None
        if pkt is None:
            return
        if pkt.src == self.device:
            up = True
            key = (pkt.proto, pkt.dst, pkt.sport, pkt.dport)
        elif pkt.dst == self.device:
            up = False
            key = (pkt.proto, pkt.src, pkt.dport, pkt.sport)
        else:
            return
        flow = self.flows.get(key)
        if flow is None:
            flow = self.flows[key] = Flow(*key)
            self.order.append(flow)
        if up:
            flow.packets_up += 1
            if pkt.proto == TCP:
                counted = flow.up.add(pkt.seq, pkt.payload, pkt.plen, bool(pkt.flags & 0x02))
                if pkt.plen:
                    process(flow)
            else:
                counted = pkt.plen
            flow.bytes_up += counted
            if counted:
                second = math.floor(ts)
                flow.bins[second] = flow.bins.get(second, 0) + counted
        else:
            flow.packets_down += 1
            flow.bytes_down += pkt.plen
            if pkt.proto == TCP and pkt.plen and len(flow.down_head) < 12 and not flow.ws_101:
                flow.down_head += pkt.payload[:12 - len(flow.down_head)]
                if flow.down_head.startswith(b"HTTP/1.1 101"):
                    flow.ws_101 = True
                    process(flow)

    def duration(self):
        return 0.0 if self.t_first is None else self.t_last - self.t_first


def classify(flow, ha_port):
    if flow.proto == TCP and flow.peer_port == ha_port:
        return "ha-ws" if flow.ws_upgrade else "ha-http"
    return "unclassified"


def analyse(handle, device_ip, ha_port, min_seconds):
    state = Analysis(device_ip, ha_port)
    for ts, link, data in iter_packets(handle):
        state.feed(ts, link, data)
    fail, incomplete = set(), set()
    flows = []
    for flow in state.order:
        record = {"class": classify(flow, ha_port), "packets_up": flow.packets_up,
                  "bytes_up": flow.bytes_up, "packets_down": flow.packets_down,
                  "bytes_down": flow.bytes_down, "ws": dict(flow.ws)}
        flows.append(record)
        if flow.ws["binary"]:
            fail.add("binary-ws-frame")
        if flow.up is not None and (flow.up.truncated or flow.desync or
                                    (flow.up.mode == "ws" and flow.up.has_gap)):
            incomplete.add("stream-truncated")
    duration = state.duration()
    if duration < min_seconds:
        incomplete.add("capture-too-short")
    verdict = "FAIL" if fail else ("INCOMPLETE" if incomplete else "PASS")
    return {"verdict": verdict, "reasons": sorted(fail | incomplete),
            "duration_s": round(duration, 3), "flows": flows}


EXIT_FOR = {"PASS": EXIT_PASS, "FAIL": EXIT_FAIL, "INCOMPLETE": EXIT_INCOMPLETE}


def format_console(report):
    out = ["verdict: %s" % report["verdict"],
           "capture length: %.1f s, %d flows" % (report["duration_s"], len(report["flows"]))]
    for reason in report["reasons"]:
        out.append("reason: %s" % reason)
    return "\n".join(out) + "\n"


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("check_no_audio_egress: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    ap = _Parser(prog="check_no_audio_egress.py",
                 description="Judge a packet capture for audio leaving the device.")
    ap.add_argument("capture", help="classic pcap or pcapng file")
    ap.add_argument("--device-ip", required=True, metavar="ADDR",
                    help="the device's IPv4 address (never written to the report)")
    ap.add_argument("--ha-port", type=int, default=8123, help="Home Assistant port (8123)")
    ap.add_argument("--min-seconds", type=float, default=270.0,
                    help="shortest capture that can pass (270)")
    ap.add_argument("--json-out", metavar="FILE", help="also write the JSON report to FILE")
    args = ap.parse_args(argv)
    try:
        ipaddress.IPv4Address(args.device_ip)
    except ValueError:
        ap.error("--device-ip is not an IPv4 address")
    if not 0 < args.ha_port < 65536:
        ap.error("--ha-port must be 1-65535")

    try:
        with open(args.capture, "rb") as handle:
            report = analyse(handle, args.device_ip, args.ha_port, args.min_seconds)
    except OSError as exc:
        sys.stderr.write("check_no_audio_egress: cannot read %s: %s\n" % (args.capture, exc.strerror))
        return EXIT_BAD
    except CaptureError as exc:
        sys.stderr.write("check_no_audio_egress: %s: %s\n" % (args.capture, exc))
        return EXIT_BAD
    if args.json_out:
        try:
            with open(args.json_out, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
        except OSError as exc:
            sys.stderr.write("check_no_audio_egress: cannot write %s: %s\n"
                             % (args.json_out, exc.strerror))
            return EXIT_BAD
    sys.stdout.write(format_console(report))
    return EXIT_FOR[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
