#!/usr/bin/env python3
"""Judge "no camera frame leaves the device" (Phase 4 SC4, PRES-01, D-16, SAFE-04).

--source (static leg, runs in the CI unittest suite against the real tree)

  The presence code (components/ma_presence) must have no path to the network, and the agent
  (components/ma_agent, components/ma_ha_tools) must have no path to the camera. It fails
  (exit 1, one `file: [rule] ...` line per finding, never the line content) when:

  [presence-dependency]  the ma_presence CMakeLists.txt or idf_component.yml names a network
                         capable component (lwip, esp_netif, esp_wifi, esp_http_client,
                         esp_http_server, esp_websocket_client, esp-tls, tcp_transport, mdns,
                         mqtt, ma_ha_link, ma_ha_proto, ma_agent, ma_wyoming, http_server, and
                         any component whose name starts with ma_ha_, ma_ha_cfg included) in
                         REQUIRES or PRIV_REQUIRES, as an idf:: link target, or as a manifest
                         dependency
  [presence-include]     a .c, .cpp or .h under components/ma_presence includes a socket, lwip,
                         HTTP, WebSocket, Wi-Fi or ma_ha_ header (ma_ha_cfg.h included: presence
                         gets plain settings from main.c as ma_presence_settings_t)
  [presence-flash]       a presence source calls mosaico_camera_flash_trigger,
                         mosaico_camera_strobe_trigger or mosaico_camera_prepare_flash_capture
                         (D-16: presence never lights the flash LED)
  [agent-camera]         a source or CMakeLists under components/ma_agent or
                         components/ma_ha_tools includes or requires ma_presence or a mosaico
                         camera header or component (SAFE-04 re-verified)
  [presence-cmake]       the ma_presence CMakeLists uses a variable in REQUIRES, which cannot be
                         judged

  Comments and string literals are removed first, so prose is not a call and a call cannot hide
  in a comment. Exit codes: 0 PASS, 1 FAIL, 2 the tree is incomplete (no components/ma_presence
  directory or CMakeLists.txt) so nothing can be judged, 64 bad command line.

  check_no_camera_egress.py --source [--root DIR]

capture leg (SC4, RESEARCH Validation Architecture)

  The user captures the device's traffic while presence runs (and, with --quiet-turns, marks the
  voice turns, which legitimately send audio). The reader, flow table and HA-flow requirement
  are those of check_no_audio_egress.py. Per device-originated flow, upstream payload bytes are
  counted per whole second; a second that holds more than 4,096 bytes on any flow (a raw or JPEG
  frame is tens of KB, the presence traffic is a few small WebSocket text frames) fails the
  verdict with reason upstream-burst:<flow class>. Seconds that overlap a window of the
  --quiet-turns file (one `start_s end_s` per line, `#` comments; values under 1e9 count from the
  first packet, larger values are epoch seconds) are not counted. With --require-ha-flow a
  capture with no device flow of class ha-ws is INCOMPLETE (no-ha-ws-flow), as is a capture
  shorter than --min-seconds (120). A FAIL outranks INCOMPLETE. The report holds no address.

  check_no_camera_egress.py CAPTURE --device-ip ADDR [--ha-port 8123] [--min-seconds 120]
                            [--require-ha-flow] [--quiet-turns FILE] [--json-out FILE]

  Exit codes: 0 PASS, 1 FAIL, 2 the file cannot be read or is not a usable capture,
  3 INCOMPLETE, 64 bad command line.

Standard library only.
"""
import argparse
import ipaddress
import json
import math
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_no_audio_egress as ea  # noqa: E402  (pcap reader, flow table, classes)
import check_token_callers as ctc  # noqa: E402  (its C comment and literal stripper)

EXIT_PASS, EXIT_FAIL, EXIT_INCOMPLETE_TREE, EXIT_USAGE = 0, 1, 2, 64
EXIT_BAD, EXIT_INCOMPLETE = 2, 3

# SC4 capture leg: upstream payload bytes per second per flow that count as a camera frame.
# A planner threshold (assumption frame-bin).
FRAME_BYTES_PER_S = 4096

PRESENCE_DIR = "components/ma_presence"
AGENT_DIRS = ("components/ma_agent", "components/ma_ha_tools")
SOURCE_SUFFIXES = (".c", ".cpp", ".cc", ".h", ".hpp")

NETWORK_COMPONENTS = frozenset([
    "lwip", "esp_netif", "esp_wifi", "esp_http_client", "esp_http_server", "esp_https_server",
    "esp_https_ota", "esp_websocket_client", "esp-tls", "tcp_transport", "mdns", "mqtt",
    "esp_eth", "esp_modem", "esp_hosted", "wpa_supplicant",
    "ma_ha_link", "ma_ha_proto", "ma_agent", "ma_wyoming", "http_server",
])
NETWORK_PREFIXES = ("ma_ha_",)

# Header paths (lower case) that give code a way to open a connection.
NETWORK_INCLUDE_PREFIXES = (
    "lwip/", "sys/socket", "netdb.h", "arpa/inet", "netinet/", "esp_http_client", "esp_http_server",
    "esp_https_server", "esp_https_ota", "esp_websocket_client", "esp_wifi", "esp_netif", "esp_tls",
    "esp_transport", "mdns", "mqtt_client", "ma_ha_", "ma_wyoming", "ma_agent", "http_server",
    "esp_eth", "esp_modem", "esp_now", "tcpip_adapter",
)
CAMERA_COMPONENTS = frozenset(["ma_presence", "mosaico_camera", "mosaico_module_camera"])
CAMERA_INCLUDE_PREFIXES = ("ma_presence", "mosaico_camera", "mosaico_module_camera")
FLASH_FUNCTIONS = ("mosaico_camera_flash_trigger", "mosaico_camera_strobe_trigger",
                   "mosaico_camera_prepare_flash_capture")
FLASH_RE = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(FLASH_FUNCTIONS) + r")(?![A-Za-z0-9_])")

INCLUDE_RE = re.compile(r"#[ \t]*include")
INCLUDE_PATH_RE = re.compile(r"[ \t]*[<\"]([^>\"\n]+)[>\"]")
CMAKE_COMMENT_RE = re.compile(r"#[^\n]*")
CMAKE_BLOCK_RE = re.compile(r"idf_component_register\s*\(", re.IGNORECASE)
CMAKE_KEYWORDS = frozenset([
    "SRCS", "SRC_DIRS", "EXCLUDE_SRCS", "INCLUDE_DIRS", "PRIV_INCLUDE_DIRS", "LDFRAGMENTS",
    "REQUIRES", "PRIV_REQUIRES", "REQUIRED_IDF_TARGETS", "EMBED_FILES", "EMBED_TXTFILES",
    "KCONFIG", "KCONFIG_PROJBUILD", "WHOLE_ARCHIVE",
])


def component_name(token):
    """Registry-style names (espressif__foo, espressif/foo) reduce to the component name."""
    token = token.strip().strip("\"'")
    for sep in ("__", "/"):
        if sep in token:
            token = token.rsplit(sep, 1)[1]
    return token.lower()


def is_network_component(token):
    name = component_name(token)
    return name in NETWORK_COMPONENTS or name.startswith(NETWORK_PREFIXES)


def cmake_requires(text):
    """(requires tokens, True when a token is an unresolved variable) of idf_component_register."""
    text = CMAKE_COMMENT_RE.sub("", text)
    tokens = []
    for match in CMAKE_BLOCK_RE.finditer(text):
        depth, i = 1, match.end()
        while i < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            i += 1
        body = text[match.end():i - 1]
        active = False
        for word in re.findall(r"\"[^\"]*\"|[^\s()]+", body):
            if word in CMAKE_KEYWORDS:
                active = word in ("REQUIRES", "PRIV_REQUIRES")
            elif active:
                tokens.append(word.strip("\""))
    return tokens, any("$" in t for t in tokens)


def read(path, findings, root):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        findings.append("%s: [unreadable] file exists but cannot be read" % rel(path, root))
        return None


def rel(path, root):
    return Path(path).relative_to(root).as_posix()


def source_files(directory):
    for base, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in ("build", "__pycache__", "test_host"))
        for name in sorted(files):
            if name.endswith(SOURCE_SUFFIXES):
                yield Path(base) / name


def includes_of(text):
    """Header paths named by #include lines outside comments and string literals."""
    stripped = ctc.strip_c(text)
    if len(stripped) != len(text):
        stripped = text
    for match in INCLUDE_RE.finditer(stripped):
        found = INCLUDE_PATH_RE.match(text, match.end())
        if found:
            yield found.group(1).strip().lower()


def check_presence(root, findings):
    base = Path(root) / PRESENCE_DIR
    cmake = base / "CMakeLists.txt"
    text = read(cmake, findings, root)
    if text is not None:
        tokens, has_var = cmake_requires(text)
        if has_var:
            findings.append("%s: [presence-cmake] a REQUIRES entry is a variable; list the "
                            "components by name" % rel(cmake, root))
        bad = sorted({component_name(t) for t in tokens if is_network_component(t)})
        for match in re.finditer(r"idf::([A-Za-z0-9_\-]+)", CMAKE_COMMENT_RE.sub("", text)):
            if is_network_component(match.group(1)):
                bad.append(component_name(match.group(1)))
        for name in sorted(set(bad)):
            findings.append("%s: [presence-dependency] names network-capable component %s"
                            % (rel(cmake, root), name))
    manifest = base / "idf_component.yml"
    if manifest.is_file():
        yml = read(manifest, findings, root)
        for line in (yml or "").splitlines():
            line = line.split("#", 1)[0]
            for word in re.findall(r"[A-Za-z0-9_\-/]+", line):
                if is_network_component(word):
                    findings.append("%s: [presence-dependency] manifest names "
                                    "network-capable component %s"
                                    % (rel(manifest, root), component_name(word)))
    for path in source_files(base):
        src = read(path, findings, root)
        if src is None:
            continue
        for inc in sorted(set(includes_of(src))):
            if inc.startswith(NETWORK_INCLUDE_PREFIXES):
                findings.append("%s: [presence-include] includes %s" % (rel(path, root), inc))
        for name in sorted(set(FLASH_RE.findall(ctc.strip_c(src)))):
            findings.append("%s: [presence-flash] mentions %s (D-16)" % (rel(path, root), name))


def check_agent(root, findings):
    for directory in AGENT_DIRS:
        base = Path(root) / directory
        if not base.is_dir():
            continue
        cmake = base / "CMakeLists.txt"
        if cmake.is_file():
            text = read(cmake, findings, root)
            tokens, _ = cmake_requires(text or "")
            for name in sorted({component_name(t) for t in tokens} & CAMERA_COMPONENTS):
                findings.append("%s: [agent-camera] requires %s (SAFE-04)" % (rel(cmake, root), name))
        for path in source_files(base):
            src = read(path, findings, root)
            if src is None:
                continue
            for inc in sorted(set(includes_of(src))):
                if inc.startswith(CAMERA_INCLUDE_PREFIXES):
                    findings.append("%s: [agent-camera] includes %s (SAFE-04)" % (rel(path, root), inc))


def run_source(root):
    root = Path(root)
    if not (root / PRESENCE_DIR / "CMakeLists.txt").is_file():
        sys.stderr.write("check_no_camera_egress: %s/CMakeLists.txt is missing: the tree is "
                         "incomplete and cannot be judged\n" % PRESENCE_DIR)
        return EXIT_INCOMPLETE_TREE
    findings = []
    check_presence(root, findings)
    check_agent(root, findings)
    if findings:
        sys.stdout.write("FAIL\n" + "\n".join(findings) + "\n")
        return EXIT_FAIL
    sys.stdout.write("PASS\n")
    return EXIT_PASS


# ---------------------------------------------------------------------------------------
# Capture leg

def parse_quiet(text):
    """[(start, end)] from `start_s end_s` lines. Raises ValueError on a line that is not two
    numbers with end >= start."""
    windows = []
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        try:
            start, end = float(parts[0]), float(parts[1])
            if len(parts) != 2 or not (math.isfinite(start) and math.isfinite(end)) or end < start:
                raise ValueError
        except (ValueError, IndexError):
            raise ValueError("quiet-turns line %d is not `start_s end_s`" % number)
        windows.append((start, end))
    return windows


def analyse_capture(handle, device_ip, ha_port, min_seconds, require_ha_flow=False, quiet=()):
    state = ea.Analysis(device_ip, ha_port)
    for ts, link, data in ea.iter_packets(handle):
        state.feed(ts, link, data)
    origin = state.t_first or 0.0
    windows = [(a, b) if a >= 1e9 else (origin + a, origin + b) for a, b in quiet]

    def quiet_second(second):
        return any(second + 1 > a and second <= b for a, b in windows)

    fail, incomplete, flows = set(), set(), []
    for flow in state.order:
        cls = ea.classify(flow, ha_port)
        counted = {s: n for s, n in flow.bins.items() if not quiet_second(s)}
        peak = max(counted.values()) if counted else 0
        burst = peak > FRAME_BYTES_PER_S
        flows.append({"class": cls, "transport": "tcp" if flow.proto == ea.TCP else "udp",
                      "bytes_up": flow.bytes_up, "bytes_up_counted": sum(counted.values()),
                      "peak_bytes_per_s_up": peak, "burst": burst})
        if burst:
            fail.add("upstream-burst:%s" % cls)
    duration = state.duration()
    if duration < min_seconds:
        incomplete.add("capture-too-short")
    if require_ha_flow and not any(f["class"] == "ha-ws" for f in flows):
        incomplete.add("no-ha-ws-flow")
    verdict = "FAIL" if fail else ("INCOMPLETE" if incomplete else "PASS")
    return {"verdict": verdict, "reasons": sorted(fail | incomplete),
            "limit_bytes_per_s": FRAME_BYTES_PER_S, "duration_s": round(duration, 3),
            "quiet_windows": len(windows), "ipv6_packets_not_inspected": state.ipv6,
            "flows": flows}


def format_console(report):
    out = ["verdict: %s" % report["verdict"],
           "capture length: %.1f s, %d flows, %d quiet windows"
           % (report["duration_s"], len(report["flows"]), report["quiet_windows"])]
    out += ["reason: %s" % r for r in report["reasons"]]
    for f in report["flows"]:
        out.append("%-15s %s up %d B (counted %d), peak %d B/s%s" % (
            f["class"], f["transport"], f["bytes_up"], f["bytes_up_counted"],
            f["peak_bytes_per_s_up"], "  BURST" if f["burst"] else ""))
    return "\n".join(out) + "\n"


EXIT_FOR = {"PASS": EXIT_PASS, "FAIL": EXIT_FAIL, "INCOMPLETE": EXIT_INCOMPLETE}


def run_capture(args, ap):
    try:
        ipaddress.IPv4Address(args.device_ip)
    except ValueError:
        ap.error("--device-ip is not an IPv4 address")
    if not 0 < args.ha_port < 65536:
        ap.error("--ha-port must be 1-65535")
    try:
        quiet = []
        if args.quiet_turns:
            with open(args.quiet_turns, "r", encoding="utf-8") as handle:
                quiet = parse_quiet(handle.read())
        with open(args.capture, "rb") as handle:
            report = analyse_capture(handle, args.device_ip, args.ha_port, args.min_seconds,
                                     args.require_ha_flow, quiet)
    except (OSError, ValueError, ea.CaptureError) as exc:
        sys.stderr.write("check_no_camera_egress: %s\n" % (getattr(exc, "strerror", None) or exc))
        return EXIT_BAD
    if args.json_out:
        try:
            with open(args.json_out, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
        except OSError as exc:
            sys.stderr.write("check_no_camera_egress: cannot write %s: %s\n"
                             % (args.json_out, exc.strerror))
            return EXIT_BAD
    sys.stdout.write(format_console(report))
    return EXIT_FOR[report["verdict"]]


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("check_no_camera_egress: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    ap = _Parser(prog="check_no_camera_egress.py",
                 description="Judge that no camera frame can leave the device.")
    ap.add_argument("capture", nargs="?", help="classic pcap or pcapng file (capture leg)")
    ap.add_argument("--source", action="store_true", help="static source leg")
    ap.add_argument("--root", metavar="DIR", default=str(HERE.parent.parent),
                    help="tree to judge with --source (default: this repository)")
    ap.add_argument("--device-ip", metavar="ADDR", help="the device's IPv4 address (not reported)")
    ap.add_argument("--ha-port", type=int, default=8123, help="Home Assistant port (8123)")
    ap.add_argument("--min-seconds", type=float, default=120.0,
                    help="shortest capture that can pass (120)")
    ap.add_argument("--require-ha-flow", action="store_true",
                    help="require at least one device flow of class ha-ws on --ha-port")
    ap.add_argument("--quiet-turns", metavar="FILE",
                    help="`start_s end_s` lines: voice turns whose upstream is not counted")
    ap.add_argument("--json-out", metavar="FILE", help="also write the JSON report to FILE")
    args = ap.parse_args(argv)
    if args.source:
        if args.capture:
            ap.error("--source takes no capture file")
        return run_source(args.root)
    if not args.capture or not args.device_ip:
        ap.error("give --source, or a CAPTURE file with --device-ip")
    return run_capture(args, ap)


if __name__ == "__main__":
    sys.exit(main())
