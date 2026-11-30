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

Standard library only.
"""
import argparse
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_token_callers as ctc  # noqa: E402  (its C comment and literal stripper)

EXIT_PASS, EXIT_FAIL, EXIT_INCOMPLETE_TREE, EXIT_USAGE = 0, 1, 2, 64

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


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("check_no_camera_egress: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    ap = _Parser(prog="check_no_camera_egress.py",
                 description="Judge that no camera frame can leave the device.")
    ap.add_argument("--source", action="store_true", help="static source leg")
    ap.add_argument("--root", metavar="DIR", default=str(HERE.parent.parent),
                    help="tree to judge (default: the repository this script lives in)")
    args = ap.parse_args(argv)
    if not args.source:
        ap.error("choose --source")
    return run_source(args.root)


if __name__ == "__main__":
    sys.exit(main())
