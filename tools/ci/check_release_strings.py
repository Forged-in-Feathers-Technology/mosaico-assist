#!/usr/bin/env python3
"""SAFE-05: scan the files a release would attach for credentials, with `strings`.

    check_release_strings.py DIR [--engine gnu|python] [--board-json FILE] [--json-out FILE]

DIR is a release dist directory (tools/release/assemble_dist.py writes one). Only its top
level is read. Each file is scanned as it will be attached: a plain asset is scanned whole,
an .irisfw (a zip) is opened with zipfile and every member is scanned, never extracted.

Extraction. Engine gnu (default) pipes the bytes to `strings -a -n 8 -t d` through stdin,
which is the literal wording of the requirement. Engine python uses the same printable-run
rule (bytes 0x20-0x7e and tab, eight or more) so the logic can be tested without binutils.
A missing `strings` binary with engine gnu is exit 2: it never falls back silently.

Rules (each finding prints `rule: asset[!member]:offset`; the matched text is NEVER printed,
logged or written to --json-out):

  jwt          a three-segment eyJ... value (a Home Assistant long-lived token is one)
  bearer       `Bearer ` followed by 20 or more token characters (`Bearer <token>` and
               `Bearer %s` are documentation and formats, not findings)
  psk          psk / wifi_password / wpa_passphrase assigned a quoted literal (markers like
               [[x]], <x>, ${x}, %s and runs of x are not literals)
  pem-body     a PEM `-----BEGIN ... PRIVATE KEY-----` header followed, in the same run or
               in one of the next three runs, by 64 or more base64 characters. The mbedTLS
               parser constants (header and END lines with no body) are NOT findings
  cloud-key    AKIA + 16, ghp_/gho_/ghu_/ghs_/ghr_ + 36, sk- + 20, xox[baprs]- + 10
  build-path   /work/, /home/, /Users/ or a path starting at .local/ (a build machine path in a
               binary; a host name such as mosaico.local/ is not one)
  board        the MAC or USB serial recorded in board.json, in any spelling (no-op when the
               file is absent, as on the CI runner)
  asset-name   a name that is not on ALLOWED_ASSETS / IRISFW_RE, or a subdirectory
  asset-denied a name that must never be attached (.elf, .map, .pem, sdkconfig, .env,
               bootloader.bin, partition-table.bin, ota_data_initial.bin)
  empty-scan   an asset or member that yields zero runs, or a dist with no asset: a scanner
               that read nothing must never pass

Zip caps (exit 2): more than 16 members, more than 64 MiB uncompressed, or a member name
with a slash, a backslash or `..`.

Exit codes: 0 PASS, 1 findings, 2 cannot judge (no `strings`, unreadable asset or directory,
zip caps), 64 bad command line. Standard library only.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

EXIT_PASS, EXIT_FAIL, EXIT_CANNOT, EXIT_USAGE = 0, 1, 2, 64

ALLOWED_ASSETS = frozenset({
    "Mosaico-Claw.bin",
    "ui_apps.bin",
    "system.bin",
    "flasher_args.json",
    "build-manifest.json",
    "manifest-update.json",
    "SHA256SUMS",
})
IRISFW_RE = re.compile(r"^mosaico-assist-[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?\.irisfw$")
DENIED_SUFFIXES = (".elf", ".map", ".pem", "sdkconfig", ".env", "bootloader.bin",
                   "partition-table.bin", "ota_data_initial.bin")

MAX_MEMBERS = 16
MAX_UNCOMPRESSED = 64 * 1024 * 1024
MIN_RUN = 8

RUN_RE = re.compile(rb"[\x20-\x7e\t]{%d,}" % MIN_RUN)
GNU_LINE_RE = re.compile(r"^\s*(\d+) (.*)$")

JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")
BEARER_RE = re.compile(r"[Bb]earer[ \t]+[A-Za-z0-9._~+/=-]{20,}")
PSK_RE = re.compile(r"""(^|[^A-Za-z0-9_])(psk|wifi_?pass(word)?|wpa_?pass(phrase)?)["']?[ \t]*[:=][ \t]*["'][^"'\s][^"']{7,}["']""")
PSK_ALLOWED_RE = re.compile(r"""[:=][ \t]*["'](\[\[|<|\$\{|\$[A-Za-z_]|%|x{8,}|X{8,})""")
PEM_HEADER_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
BASE64_BODY_RE = re.compile(r"[A-Za-z0-9+/=]{64,}")
BASE64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
CLOUD_RES = (
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
)
BUILD_PATHS = ("/work/", "/home/", "/Users/")
# `.local/` counts as a path only when it starts one: `http://mosaico.local/...` is an mDNS host name.
LOCAL_DIR_RE = re.compile(r"(^|[/\s\"'=(])\.local/")
PEM_LOOKAHEAD = 3


class CannotJudge(Exception):
    """The scan cannot reach a verdict (exit 2). The message never holds scanned text."""


def usage_error(message):
    print("usage: check_release_strings.py DIR [--engine gnu|python] [--board-json FILE] "
          "[--json-out FILE]\n  %s" % message, file=sys.stderr)
    sys.exit(EXIT_USAGE)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        usage_error(message)


# ------------------------------------------------------------------------ extraction


def runs_python(data):
    """[(offset, text)] for every printable run of MIN_RUN or more."""
    return [(m.start(), m.group().decode("ascii")) for m in RUN_RE.finditer(data)]


def runs_gnu(data, strings_path):
    try:
        proc = subprocess.run([strings_path, "-a", "-n", str(MIN_RUN), "-t", "d"], input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    except OSError as err:
        raise CannotJudge("cannot run strings (%s)" % err.__class__.__name__)
    if proc.returncode != 0:
        raise CannotJudge("cannot judge: strings exited %d" % proc.returncode)
    out = []
    for line in proc.stdout.decode("latin-1").split("\n"):
        match = GNU_LINE_RE.match(line)
        if match:
            out.append((int(match.group(1)), match.group(2)))
    return out


# ------------------------------------------------------------------------ rules


def board_patterns(path):
    """Lower-case spellings of the board's MAC and USB serial (as check_no_secrets.sh builds them)."""
    if path is None or not Path(path).is_file():
        return []
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as err:
        print("check_release_strings: warning: board file unreadable (%s); the board check is skipped"
              % err.__class__.__name__, file=sys.stderr)
        return []
    out = set()
    mac = str(data.get("mac", "")).lower()
    if re.fullmatch(r"[0-9a-f]{12}", mac):
        pairs = [mac[i:i + 2] for i in range(0, 12, 2)]
        out.update([mac, ":".join(pairs), "-".join(pairs)])
    serial = str(data.get("usb_serial", "")).lower()
    if len(serial) >= 8:
        out.add(serial)
    return sorted(out)


def judge_runs(runs, board):
    """[(rule, offset)] for one blob's runs. No text leaves this function."""
    findings = []
    for index, (offset, text) in enumerate(runs):
        if JWT_RE.search(text):
            findings.append(("jwt", offset))
        if BEARER_RE.search(text):
            findings.append(("bearer", offset))
        match = PSK_RE.search(text)
        if match and not PSK_ALLOWED_RE.search(text):
            findings.append(("psk", offset))
        header = PEM_HEADER_RE.search(text)
        if header:
            tail = [text[header.end():]] + [t for _o, t in runs[index + 1:index + 1 + PEM_LOOKAHEAD]]
            for candidate in tail:
                body = BASE64_BODY_RE.fullmatch(candidate.strip()) if candidate.strip() else None
                if body and BASE64_ALPHABET not in candidate:
                    findings.append(("pem-body", offset))
                    break
        if any(rx.search(text) for rx in CLOUD_RES):
            findings.append(("cloud-key", offset))
        if any(p in text for p in BUILD_PATHS) or LOCAL_DIR_RE.search(text):
            findings.append(("build-path", offset))
        if board:
            lowered = text.lower()
            if any(p in lowered for p in board):
                findings.append(("board", offset))
    return findings


# ------------------------------------------------------------------------ walking


def is_denied(name):
    return name.startswith("sdkconfig") or any(name.endswith(s) for s in DENIED_SUFFIXES)


def zip_blobs(path):
    """[(member, bytes)] after the caps. Raises CannotJudge."""
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_MEMBERS:
                raise CannotJudge("cannot judge: %s has more than %d members" % (path.name, MAX_MEMBERS))
            for info in infos:
                name = info.filename
                if "/" in name or "\\" in name or ".." in name or not name:
                    raise CannotJudge("cannot judge: %s has a member name that is not a plain file name"
                                      % path.name)
            if sum(i.file_size for i in infos) > MAX_UNCOMPRESSED:
                raise CannotJudge("cannot judge: %s is larger than %d MiB uncompressed"
                                  % (path.name, MAX_UNCOMPRESSED >> 20))
            remaining = MAX_UNCOMPRESSED
            blobs = []
            for info in infos:
                with archive.open(info) as handle:
                    data = handle.read(remaining + 1)
                remaining -= len(data)
                if remaining < 0:
                    raise CannotJudge("cannot judge: %s is larger than %d MiB uncompressed"
                                      % (path.name, MAX_UNCOMPRESSED >> 20))
                blobs.append((info.filename, data))
            return blobs
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, EOFError) as err:
        raise CannotJudge("cannot judge: %s is not readable as a zip (%s)" % (path.name, err.__class__.__name__))


def scan(directory, engine, board):
    """Return (findings, per_asset, totals). findings = [(rule, asset, member|None, offset|None)]."""
    strings_path = None
    if engine == "gnu":
        strings_path = shutil.which("strings")
        if strings_path is None:
            raise CannotJudge("cannot judge: no `strings` binary on PATH (engine gnu does not fall back)")
    extract = (lambda data: runs_gnu(data, strings_path)) if engine == "gnu" else runs_python

    findings, per_asset = [], {}
    totals = {"assets": 0, "members": 0, "runs": 0}

    def judge(asset, member, data):
        runs = extract(data)
        totals["runs"] += len(runs)
        if not runs:
            findings.append(("empty-scan", asset, member, None))
        for rule, offset in judge_runs(runs, board):
            findings.append((rule, asset, member, offset))
        return len(runs)

    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name)
    except OSError as err:
        raise CannotJudge("cannot judge: %s is not readable (%s)" % (directory, err.__class__.__name__))
    if not entries:
        findings.append(("empty-scan", ".", None, None))
    for entry in entries:
        name = entry.name
        if entry.is_symlink() or not entry.is_file():
            findings.append(("asset-name", name, None, None))
            continue
        if is_denied(name):
            findings.append(("asset-denied", name, None, None))
            continue
        if name in ALLOWED_ASSETS:
            try:
                data = entry.read_bytes()
            except OSError as err:
                raise CannotJudge("cannot judge: %s is not readable (%s)" % (name, err.__class__.__name__))
            totals["assets"] += 1
            per_asset[name] = {"runs": judge(name, None, data)}
        elif IRISFW_RE.match(name):
            totals["assets"] += 1
            members = {}
            for member, data in zip_blobs(entry):
                totals["members"] += 1
                members[member] = judge(name, member, data)
            per_asset[name] = {"runs": sum(members.values()), "members": members}
        else:
            findings.append(("asset-name", name, None, None))
    return findings, per_asset, totals


def main(argv=None):
    parser = Parser(description=__doc__.split("\n\n")[0], add_help=True)
    parser.add_argument("dir")
    parser.add_argument("--engine", choices=("gnu", "python"), default="gnu")
    parser.add_argument("--board-json")
    parser.add_argument("--json-out")
    args = parser.parse_args(argv)

    directory = Path(args.dir)
    if not directory.is_dir():
        print("check_release_strings: cannot judge: %s is not a directory" % args.dir, file=sys.stderr)
        return EXIT_CANNOT

    board_path = args.board_json
    if board_path is None:
        local = os.environ.get("MA_LOCAL_DIR")
        candidate = Path(local) / "board.json" if local else Path(__file__).resolve().parents[2] / ".local" / "board.json"
        board_path = candidate if candidate.is_file() else None
    board = board_patterns(board_path)

    try:
        findings, per_asset, totals = scan(directory, args.engine, board)
    except CannotJudge as err:
        print("check_release_strings: %s" % err, file=sys.stderr)
        return EXIT_CANNOT

    for rule, asset, member, offset in findings:
        where = asset + ("!" + member if member else "")
        print("%s: %s%s" % (rule, where, ":%d" % offset if offset is not None else ""))
    verdict = "FAIL" if findings else "PASS"
    if args.json_out:
        report = {
            "verdict": verdict,
            "engine": args.engine,
            "assets": per_asset,
            "totals": totals,
            "findings": [{"rule": r, "asset": a, "member": m, "offset": o} for r, a, m, o in findings],
        }
        try:
            Path(args.json_out).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except OSError as err:
            print("check_release_strings: cannot judge: cannot write the report (%s)" % err.__class__.__name__,
                  file=sys.stderr)
            return EXIT_CANNOT
    if findings:
        print("check_release_strings: FAIL (%d)" % len(findings))
        return EXIT_FAIL
    print("check_release_strings: PASS (%d assets, %d members, %d runs)"
          % (totals["assets"], totals["members"], totals["runs"]))
    return EXIT_PASS


if __name__ == "__main__":
    sys.exit(main())
