#!/usr/bin/env python3
"""CI wrapper around `scrub.py --check` for the tracked evidence (D-08, T-01-18).

Runs scrub.py's own checker, unchanged, over the files that hold captured or generated
evidence and fails on any finding. Default scope, all tracked files:

  docs/evidence/**   spikes/**   dependencies.lock

or the files named on the command line. Only the rules of scrub.py decide what is a
finding; this wrapper never weakens one. It skips exactly two kinds of line, because
the hex-secret rule cannot tell a public digest from a secret by shape:

  1. dependencies.lock, rule hex-secret: a whole line `version: <40 hex>` (any indentation) whose value
     is one of the full commit SHAs in the Pins table of UPSTREAM.md (git dependencies
     are locked to the esp-mosaico-bsp commit).
  2. docs/evidence/build/reproducibility.json, rule hex-secret: a whole line
     `"sha256_a": "<64 hex>"` (or sha256_b) whose digest is listed for that path in
     tools/ci/scrub_public_digests.txt.

Everything else on those two files is still checked: other rules, other lines, other
values, other keys. A token, a Bearer header, a password, a host or an address planted in
dependencies.lock or reproducibility.json is a finding, and so is a hex value that is not
one of the listed public ones. The skipped lines are counted and printed.

Exit codes: 0 clean, 1 findings, 2 usage or unreadable input.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scrub  # noqa: E402

ROOT = HERE.parent.parent
SCOPE_PREFIXES = ("docs/evidence/", "spikes/")
SCOPE_FILES = ("dependencies.lock",)
DIGEST_FILE = "tools/ci/scrub_public_digests.txt"

LOCK_LINE = re.compile(r"^\s+version: ([0-9a-f]{40})$")
DIGEST_LINE = re.compile(r'^\s*"sha256_[ab]": "([0-9a-f]{64})",?$')
PIN_ROW = re.compile(r"^\|[^|]*\|\s*([0-9a-f]{40})\s*\|", re.MULTILINE)


def pinned_shas(root):
    """Full 40-hex commit SHAs in the Pins table of UPSTREAM.md."""
    path = Path(root) / "UPSTREAM.md"
    return set(PIN_ROW.findall(path.read_text())) if path.is_file() else set()


def listed_digests(root):
    """{path: {digest}} from tools/ci/scrub_public_digests.txt."""
    result = {}
    path = Path(root) / DIGEST_FILE
    if not path.is_file():
        return result
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[1]):
            result.setdefault(parts[0], set()).add(parts[1])
    return result


def exemptions(root):
    """[(path, rule, line regex, allowed values)] for this tree."""
    return [
        ("dependencies.lock", "hex-secret", LOCK_LINE, pinned_shas(root)),
        ("docs/evidence/build/reproducibility.json", "hex-secret", DIGEST_LINE,
         listed_digests(root).get("docs/evidence/build/reproducibility.json", set())),
    ]


def default_files(root):
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True)
    names = [n for n in out.stdout.decode().split("\0") if n]
    return sorted(n for n in names if n in SCOPE_FILES or n.startswith(SCOPE_PREFIXES))


def check(root, files):
    """Return (finding lines, number of skipped public-digest lines)."""
    root = Path(root)
    rules = exemptions(root)
    findings = []
    skipped = 0
    for name in files:
        path = root / name
        findings_for_file = scrub.check_file(path)
        lines = path.read_text(errors="replace").split("\n")
        for line_no, rule, detail in findings_for_file:
            text = lines[line_no - 1] if 0 < line_no <= len(lines) else ""
            if any(name == p and rule == r and (m := rx.match(text)) and m.group(1) in allowed
                   for p, r, rx, allowed in rules):
                skipped += 1
                continue
            findings.append("%s:%d: [%s] %s" % (name, line_no, rule, detail))
    return findings, skipped


def main(argv=None):
    parser = argparse.ArgumentParser(prog="check_scrub.py", description=__doc__.split("\n")[0])
    parser.add_argument("files", nargs="*", help="files relative to --root (default: the tracked evidence)")
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    try:
        files = args.files or default_files(args.root)
        findings, skipped = check(args.root, files)
    except (OSError, subprocess.CalledProcessError) as err:
        print("check_scrub: %s" % err, file=sys.stderr)
        return 2
    if not files:
        print("check_scrub: nothing in scope; refusing to report a clean result", file=sys.stderr)
        return 2
    for line in findings:
        print(line)
    if findings:
        print("check_scrub: FAILED (%d finding%s; %d files checked)" % (len(findings), "" if len(findings) == 1 else "s", len(files)),
              file=sys.stderr)
        return 1
    print("check_scrub: OK (%d files clean, %d public digest line%s skipped by path, rule and value)"
          % (len(files), skipped, "" if skipped == 1 else "s"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
