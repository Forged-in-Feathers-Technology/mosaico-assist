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
    (reason audio-shaped); see AUDIO_BYTES_PER_S and AUDIO_WINDOWS. No flow is excused from
    this rule, whitelisted background traffic included.

Known background traffic is classified and reported with its packet and byte counts, never
hidden and never a failure on its own (PR-05): dns, mdns, sntp, dhcp, region_service and
trial_provider (by the TLS server name), ha-ws / ha-http (cleartext to the Home Assistant
port) and ha-wss (TLS to that port). Every other flow is listed as unclassified. Traffic
inside TLS cannot be read, so for ha-wss and the TLS classes the audio-shaped volume rule is
the only guard; capture over the cleartext ws:// connection for the binary-frame check.

Inputs: classic pcap (both byte orders, micro and nanosecond) and pcapng, with link types
Ethernet, Linux cooked v1 and v2, and raw IPv4. IPv4 only: IPv6 packets are counted in the
report (ipv6_packets_not_inspected) but cannot be attributed to the device address.

Exit codes: 0 PASS, 1 FAIL, 2 the file cannot be read or is not a usable capture,
3 INCOMPLETE (the capture is shorter than --min-seconds, a stream could not be inspected
completely, or with --require-ha-flow the capture holds no device flow of class ha-ws), 64 bad
command line.

--require-ha-flow (Phase 3 SC6, T-03-33): a configured device keeps one WebSocket open to Home
Assistant, so a capture taken where that flow is not visible cannot show that no audio left the
device. With the flag a capture with no device flow of class ha-ws on --ha-port is INCOMPLETE
with reason no-ha-ws-flow. A FAIL still outranks it. Without the flag nothing changes. Take the
capture on the local http address: behind HA Cloud the flow is TLS to 443, not ha-ws.

  check_no_audio_egress.py --device-ip ADDR [--ha-port 8123] [--min-seconds 270]
                           [--require-ha-flow] [--json-out FILE] CAPTURE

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

# D-21 leg (a): 16 kHz s16 mono audio is 32,000 B/s raw. A flow that carries at least
# AUDIO_BYTES_PER_S payload bytes upstream in each of AUDIO_WINDOWS consecutive whole seconds
# is audio-shaped. A planner threshold (assumption EDGE-VOX-02-unclassified): revisit it if a
# real capture shows a non-audio flow above it.
AUDIO_BYTES_PER_S = 8000
AUDIO_WINDOWS = 3

REGION_HOSTS = frozenset(["gspe1-ssl.ls.apple.com"])
TRIAL_HOSTS = frozenset(["as.esp-claw.com", "mosaico-asr.espressif.com.cn"])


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
    if head == b"\x0a\x0d\x0d\x0a":
        yield from _iter_pcapng(handle)
        return
    magics = {
        b"\xd4\xc3\xb2\xa1": ("<", 1e-6), b"\xa1\xb2\xc3\xd4": (">", 1e-6),
        b"\x4d\x3c\xb2\xa1": ("<", 1e-9), b"\xa1\xb2\x3c\x4d": (">", 1e-9),
    }
    if head not in magics:
        raise CaptureError("not a pcap or pcapng capture (unknown magic number)")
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


def _idb_resolution(options):
    """Seconds per timestamp tick from an interface description's options (default 1e-6)."""
    pos = 0
    while pos + 4 <= len(options):
        code, length = struct.unpack_from("<HH", options, pos)
        pos += 4
        if code == 0:
            break
        if code == 9 and length >= 1 and pos < len(options):
            value = options[pos]
            return 2.0 ** -(value & 0x7F) if value & 0x80 else 10.0 ** -(value & 0x7F)
        pos += (length + 3) & ~3
    return 1e-6


def _iter_pcapng(handle):
    order = "<"
    interfaces = []                     # (link type, seconds per tick)
    last_ts = 0.0
    first = True
    while True:
        if first:
            btype = 0x0A0D0D0A
            first = False
        else:
            raw = handle.read(4)
            if len(raw) < 4:
                return
            btype = struct.unpack(order + "I", raw)[0]
        if btype == 0x0A0D0D0A:
            head = handle.read(8)       # block length, byte-order magic (this one needs no order)
            if len(head) < 8:
                raise CaptureError("pcapng section header is truncated")
            if head[4:8] == b"\x4d\x3c\x2b\x1a":
                order = "<"
            elif head[4:8] == b"\x1a\x2b\x3c\x4d":
                order = ">"
            else:
                raise CaptureError("pcapng section header has no byte-order magic")
            length = struct.unpack(order + "I", head[:4])[0]
            if length < 28 or length > MAX_RECORD:
                raise CaptureError("pcapng section header length is not plausible")
            if len(handle.read(length - 12)) < length - 12:
                return
            interfaces = []
            continue
        raw_len = handle.read(4)
        if len(raw_len) < 4:
            return
        length = struct.unpack(order + "I", raw_len)[0]
        if length < 12 or length % 4 or length > MAX_RECORD:
            raise CaptureError("pcapng block length %d is not plausible" % length)
        body = handle.read(length - 8)
        if len(body) < length - 8:
            return
        body = body[:-4]                # drop the trailing block length
        if btype == 1:                  # interface description
            if len(body) < 8:
                raise CaptureError("pcapng interface block is truncated")
            link = struct.unpack_from(order + "H", body, 0)[0]
            options = body[8:]
            if order == ">":            # the options helper reads little endian
                options = _swap_options(options)
            interfaces.append((link, _idb_resolution(options)))
        elif btype == 6:                # enhanced packet
            if len(body) < 20:
                raise CaptureError("pcapng packet block is truncated")
            iface, hi, lo, cap, _orig = struct.unpack_from(order + "IIIII", body, 0)
            if iface >= len(interfaces):
                raise CaptureError("pcapng packet names an interface that was never described")
            link, scale = interfaces[iface]
            last_ts = ((hi << 32) | lo) * scale
            yield last_ts, _checked_link(link), body[20:20 + cap]
        elif btype == 3:                # simple packet: no timestamp, no interface number
            if not interfaces:
                raise CaptureError("pcapng simple packet before any interface")
            orig = struct.unpack_from(order + "I", body, 0)[0]
            link = interfaces[0][0]
            yield last_ts, _checked_link(link), body[4:4 + min(orig, len(body) - 4)]


def _swap_options(options):
    """Re-encode big-endian option headers as little endian so one parser serves both."""
    out = bytearray()
    pos = 0
    while pos + 4 <= len(options):
        code, length = struct.unpack_from(">HH", options, pos)
        padded = (length + 3) & ~3
        out += struct.pack("<HH", code, length) + options[pos + 4:pos + 4 + padded]
        pos += 4 + padded
        if code == 0:
            break
    return bytes(out)


def _checked_link(link):
    if link not in LINK_DECODERS:
        raise CaptureError("unsupported link type %d" % link)
    return link


# ---------------------------------------------------------------------------------------
# Link layers: return the IPv4 packet bytes or None

def _link_ethernet(data):
    if len(data) < 14:
        return 0, b""
    ethertype = struct.unpack_from(">H", data, 12)[0]
    offset = 14
    while ethertype in (0x8100, 0x88A8) and len(data) >= offset + 4:
        ethertype = struct.unpack_from(">H", data, offset + 2)[0]
        offset += 4
    return ethertype, data[offset:]


def _link_sll(data):
    if len(data) < 16:
        return 0, b""
    return struct.unpack_from(">H", data, 14)[0], data[16:]


def _link_sll2(data):
    if len(data) < 20:
        return 0, b""
    return struct.unpack_from(">H", data, 0)[0], data[20:]


def _link_raw(data):
    version = data[0] >> 4 if data else 0
    return {4: 0x0800, 6: 0x86DD}.get(version, 0), data


# Each decoder returns (ethertype, network layer bytes); 0x0800 is IPv4, 0x86DD is IPv6.
LINK_DECODERS = {1: _link_ethernet, 101: _link_raw, 113: _link_sll, 228: _link_raw,
                 276: _link_sll2}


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


def parse_sni(record):
    """The server_name from a TLS ClientHello record (lower case), or None."""
    try:
        if len(record) < 9 or record[0] != 0x16 or record[5] != 1:
            return None
        pos = 5 + 4 + 2 + 32
        pos += 1 + record[pos]                                  # session id
        pos += 2 + struct.unpack_from(">H", record, pos)[0]     # cipher suites
        pos += 1 + record[pos]                                  # compression methods
        end = min(len(record), pos + 2 + struct.unpack_from(">H", record, pos)[0])
        pos += 2
        while pos + 4 <= end:
            ext_type, ext_len = struct.unpack_from(">HH", record, pos)
            pos += 4
            if ext_type == 0:
                at, stop = pos + 2, min(end, pos + ext_len)
                while at + 3 <= stop:
                    name_len = struct.unpack_from(">H", record, at + 1)[0]
                    if record[at] == 0:
                        return record[at + 3:at + 3 + name_len].decode("ascii").lower().rstrip(".")
                    at += 3 + name_len
                return None
            pos += ext_len
    except (IndexError, struct.error, UnicodeDecodeError):
        return None
    return None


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
            elif buf[0] == 0x16 and buf[1] == 3:
                s.mode = "tls"
            else:
                s.go_other()
                return
        elif s.mode == "tls":
            if len(buf) < 5:
                return
            record = 5 + struct.unpack_from(">H", buf, 3)[0]
            if len(buf) < record and len(buf) <= PROBE_LIMIT:
                return
            flow.tls = True
            flow.sni = parse_sni(bytes(buf[:record]))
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
        self.tls = False
        self.sni = None                 # used only to classify; never written to a report
        self.ws = {"text": 0, "binary": 0, "ping": 0, "pong": 0, "close": 0}


class Analysis:
    def __init__(self, device_ip, ha_port):
        self.device = ipaddress.IPv4Address(device_ip).packed
        self.ha_port = ha_port
        self.flows = {}
        self.order = []
        self.t_first = None
        self.t_last = None
        self.ipv6 = 0

    def feed(self, ts, link, data):
        if self.t_first is None or ts < self.t_first:
            self.t_first = ts
        if self.t_last is None or ts > self.t_last:
            self.t_last = ts
        ethertype, ip = LINK_DECODERS[link](data)
        if ethertype == 0x86DD:
            self.ipv6 += 1
        pkt = decode_ipv4(ts, ip) if ethertype == 0x0800 else None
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
    ports = (flow.dev_port, flow.peer_port)
    if flow.peer_port == 53:
        return "dns"
    if flow.proto == UDP:
        if 5353 in ports:
            return "mdns"
        if flow.peer_port == 123:
            return "sntp"
        if ports in ((68, 67), (67, 68)):
            return "dhcp"
    if flow.proto == TCP:
        if flow.sni in REGION_HOSTS:
            return "region_service"
        if flow.sni in TRIAL_HOSTS:
            return "trial_provider"
        if flow.peer_port == ha_port:
            if flow.tls:
                return "ha-wss"
            return "ha-ws" if flow.ws_upgrade else "ha-http"
    return "unclassified"


def audio_shaped(bins):
    """(is audio-shaped, peak bytes in one second). Needs AUDIO_WINDOWS consecutive whole
    seconds that each carry at least AUDIO_BYTES_PER_S."""
    run, last_ok, peak, hit = 0, None, 0, False
    for second in sorted(bins):
        count = bins[second]
        peak = max(peak, count)
        if count >= AUDIO_BYTES_PER_S:
            run = run + 1 if last_ok == second - 1 else 1
            last_ok = second
            hit = hit or run >= AUDIO_WINDOWS
        else:
            run, last_ok = 0, None
    return hit, peak


def peer_scope(raw):
    ip = ipaddress.IPv4Address(raw)
    if ip == ipaddress.IPv4Address("255.255.255.255"):
        return "broadcast"
    if ip.is_multicast:
        return "multicast"
    return "lan" if (ip.is_private or ip.is_link_local) else "public"


def analyse(handle, device_ip, ha_port, min_seconds, require_ha_flow=False):
    state = Analysis(device_ip, ha_port)
    for ts, link, data in iter_packets(handle):
        state.feed(ts, link, data)
    fail, incomplete = set(), set()
    flows = []
    for flow in state.order:
        cls = classify(flow, ha_port)
        shaped, peak = audio_shaped(flow.bins)
        record = {"class": cls, "transport": "tcp" if flow.proto == TCP else "udp",
                  "peer": peer_scope(flow.peer), "packets_up": flow.packets_up,
                  "bytes_up": flow.bytes_up, "packets_down": flow.packets_down,
                  "bytes_down": flow.bytes_down, "peak_bytes_per_s_up": peak,
                  "audio_shaped": shaped, "ws": dict(flow.ws)}
        if flow.tls or cls == "unclassified":
            # An unknown host name may identify the network, so it is never recorded.
            record["tls_sni_listed"] = cls in ("region_service", "trial_provider")
        flows.append(record)
        if flow.ws["binary"]:
            fail.add("binary-ws-frame")
        if shaped:
            fail.add("audio-shaped")
        if flow.up is not None and (flow.up.truncated or flow.desync or
                                    (flow.up.mode == "ws" and flow.up.has_gap)):
            incomplete.add("stream-truncated")
    duration = state.duration()
    if duration < min_seconds:
        incomplete.add("capture-too-short")
    if require_ha_flow and not any(f["class"] == "ha-ws" for f in flows):
        incomplete.add("no-ha-ws-flow")
    verdict = "FAIL" if fail else ("INCOMPLETE" if incomplete else "PASS")
    classes = {}
    for record in flows:
        entry = classes.setdefault(record["class"], {
            "flows": 0, "packets_up": 0, "bytes_up": 0, "packets_down": 0, "bytes_down": 0,
            "audio_shaped_flows": 0, "ws": {k: 0 for k in record["ws"]}})
        entry["flows"] += 1
        for key in ("packets_up", "bytes_up", "packets_down", "bytes_down"):
            entry[key] += record[key]
        entry["audio_shaped_flows"] += record["audio_shaped"]
        for key, value in record["ws"].items():
            entry["ws"][key] += value
    return {"verdict": verdict, "reasons": sorted(fail | incomplete),
            "duration_s": round(duration, 3), "ipv6_packets_not_inspected": state.ipv6,
            "classes": classes, "flows": flows}


EXIT_FOR = {"PASS": EXIT_PASS, "FAIL": EXIT_FAIL, "INCOMPLETE": EXIT_INCOMPLETE}


def format_console(report):
    out = ["verdict: %s" % report["verdict"],
           "capture length: %.1f s, %d flows" % (report["duration_s"], len(report["flows"]))]
    for reason in report["reasons"]:
        out.append("reason: %s" % reason)
    for name in sorted(report["classes"]):
        c = report["classes"][name]
        line = "%-15s %d flow%s, up %d pkts %d B, down %d pkts %d B" % (
            name, c["flows"], "" if c["flows"] == 1 else "s", c["packets_up"], c["bytes_up"],
            c["packets_down"], c["bytes_down"])
        ws = c["ws"]
        if any(ws.values()):
            line += ", ws text=%d binary=%d ping=%d pong=%d close=%d" % (
                ws["text"], ws["binary"], ws["ping"], ws["pong"], ws["close"])
        if c["audio_shaped_flows"]:
            line += ", AUDIO-SHAPED flows=%d" % c["audio_shaped_flows"]
        out.append(line)
    if report["ipv6_packets_not_inspected"]:
        out.append("note: %d IPv6 packets were not inspected (the device is identified by "
                   "IPv4 address)" % report["ipv6_packets_not_inspected"])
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
    ap.add_argument("--require-ha-flow", action="store_true",
                    help="require at least one device flow of class ha-ws on --ha-port")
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
            report = analyse(handle, args.device_ip, args.ha_port, args.min_seconds,
                             args.require_ha_flow)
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
