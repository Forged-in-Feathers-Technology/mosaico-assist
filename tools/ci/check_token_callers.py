#!/usr/bin/env python3
"""Who may read the Home Assistant token (CFG-01 extended, RTR-05, RESEARCH Pitfall 8).

ma_ha_cfg_copy_token is the only function that hands out the stored HA token. A new capability,
Lua binding or service that calls it would widen who holds the credential, so this gate fails
(exit 1, one `file: [token-reader] ...` line per file, never the line content) when any tracked
.c, .h or .lua file under components/ or main/ mentions it outside the allowlist:

  components/ma_ha_cfg/                     the declaration and the definition
  components/ma_ha_link/ma_ha_link.c        the link opens the HA socket with it
  components/ma_ha_link/ma_ha_link_test.c   the link's on-device test
  components/ma_ha_tools/ma_ha_mcp_client.c the one capability-side reader (plan 03-06); allowed
                                            before the file exists so the gate is green on the
                                            wave-1 tree and stays green when the client lands

Comments and string literals are removed first (C: // and /* */, "..." and '...'; Lua: --, --[[ ]],
"...", '...', [[ ]]), so a mention in prose is not a call and a call cannot hide behind a
comment. Any other occurrence of the identifier, including taking its address, is reported.

Exit codes: 0 clean, 1 a reader outside the allowlist, 64 usage error.

  check_token_callers.py [--root DIR]

Without --root the file list is `git ls-files` of the repository this script lives in; with --root
DIR the tree under DIR is walked (tests use this). Standard library only.
"""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

EXIT_OK, EXIT_FINDING, EXIT_USAGE = 0, 1, 64

SYMBOL = "ma_ha_cfg_copy_token"
SYMBOL_RE = re.compile(r"(?<![A-Za-z0-9_])" + SYMBOL + r"(?![A-Za-z0-9_])")
SCAN_DIRS = ("components", "main")
SUFFIXES = (".c", ".h", ".lua")

ALLOWED_PREFIXES = ("components/ma_ha_cfg/",)
ALLOWED_FILES = (
    "components/ma_ha_link/ma_ha_link.c",
    "components/ma_ha_link/ma_ha_link_test.c",
    "components/ma_ha_tools/ma_ha_mcp_client.c",
)


def strip_c(text):
    """Replace C comments and string/char literals by spaces, keeping the newlines."""
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        two = text[i:i + 2]
        if two == "//":
            while i < n:
                if text[i] == "\n":
                    if i > 0 and text[i - 1] == "\\":
                        out.append("\n")
                        i += 1
                        continue
                    break
                out.append(" ")
                i += 1
        elif two == "/*":
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out.append("".join("\n" if ch == "\n" else " " for ch in text[i:end]))
            i = end
        elif c in "\"'":
            quote = c
            out.append(" ")
            i += 1
            while i < n and text[i] != quote:
                if text[i] == "\\" and i + 1 < n:
                    out.append("\n" if text[i + 1] == "\n" else " ")
                    out.append(" ")
                    i += 2
                    continue
                if text[i] == "\n":
                    break  # unterminated: stop at the line end rather than swallow the file
                out.append(" ")
                i += 1
            if i < n and text[i] == quote:
                out.append(" ")
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


LUA_LONG_OPEN = re.compile(r"\[(=*)\[")


def _blank(segment):
    return "".join("\n" if ch == "\n" else " " for ch in segment)


def strip_lua(text):
    """Replace Lua comments and string literals (short and long forms) by spaces."""
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("--", i):
            m = LUA_LONG_OPEN.match(text, i + 2)
            if m:
                close = "]" + m.group(1) + "]"
                end = text.find(close, m.end())
                end = n if end < 0 else end + len(close)
                out.append(_blank(text[i:end]))
                i = end
            else:
                end = text.find("\n", i)
                end = n if end < 0 else end
                out.append(" " * (end - i))
                i = end
        elif c == "[" and LUA_LONG_OPEN.match(text, i):
            m = LUA_LONG_OPEN.match(text, i)
            close = "]" + m.group(1) + "]"
            end = text.find(close, m.end())
            end = n if end < 0 else end + len(close)
            out.append(_blank(text[i:end]))
            i = end
        elif c in "\"'":
            quote = c
            out.append(" ")
            i += 1
            while i < n and text[i] != quote:
                if text[i] == "\\" and i + 1 < n:
                    out.append("\n" if text[i + 1] == "\n" else " ")
                    out.append(" ")
                    i += 2
                    continue
                if text[i] == "\n":
                    break
                out.append(" ")
                i += 1
            if i < n and text[i] == quote:
                out.append(" ")
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def is_allowed(rel):
    return rel in ALLOWED_FILES or any(rel.startswith(p) for p in ALLOWED_PREFIXES)


def in_scope(rel):
    return rel.endswith(SUFFIXES) and rel.split("/", 1)[0] in SCAN_DIRS


def list_tracked(repo):
    res = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--"] + list(SCAN_DIRS),
                         capture_output=True, check=False)
    if res.returncode != 0:
        raise OSError("git ls-files failed")
    return sorted(p for p in res.stdout.decode("utf-8", "replace").split("\0") if p and in_scope(p))


def list_walked(root):
    found = []
    for top in SCAN_DIRS:
        base = Path(root) / top
        for dirpath, _dirs, files in os.walk(base):
            for name in files:
                rel = Path(dirpath, name).relative_to(root).as_posix()
                if in_scope(rel):
                    found.append(rel)
    return sorted(found)


def mentions(path):
    """True when the file holds the symbol outside comments and string literals."""
    raw = Path(path).read_bytes().decode("utf-8", "replace")
    if SYMBOL not in raw:
        return False
    code = strip_lua(raw) if path.endswith(".lua") else strip_c(raw)
    return bool(SYMBOL_RE.search(code))


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("check_token_callers: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def scan(root, use_git):
    files = list_tracked(root) if use_git else list_walked(root)
    allowed_seen, findings = [], []
    for rel in files:
        try:
            hit = mentions(str(Path(root) / rel))
        except OSError:
            continue
        if not hit:
            continue
        (allowed_seen if is_allowed(rel) else findings).append(rel)
    return allowed_seen, findings


def main(argv=None):
    ap = _Parser(prog="check_token_callers.py",
                 description="Fail when ma_ha_cfg_copy_token is read outside the allowed files.")
    ap.add_argument("--root", metavar="DIR",
                    help="walk this directory instead of the tracked files (tests)")
    args = ap.parse_args(argv)

    if args.root:
        root, use_git = Path(args.root), False
        if not root.is_dir():
            ap.error("--root is not a directory")
    else:
        root, use_git = Path(__file__).resolve().parent.parent.parent, True
    try:
        allowed_seen, findings = scan(root, use_git)
    except OSError as exc:
        sys.stderr.write("check_token_callers: %s\n" % exc)
        return EXIT_USAGE

    for rel in findings:
        print("%s: [token-reader] %s called outside the allowed files" % (rel, SYMBOL))
    if findings:
        return EXIT_FINDING
    print("ok: %s is read only by the allowed files; found in: %s"
          % (SYMBOL, ", ".join(allowed_seen) if allowed_seen else "none"))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
