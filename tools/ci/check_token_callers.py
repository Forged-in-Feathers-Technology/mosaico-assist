#!/usr/bin/env python3
"""Who may read the Home Assistant token (CFG-01 extended, RTR-05, RESEARCH Pitfall 8).

ma_ha_cfg_copy_token is the only function that hands out the stored HA token. A new capability,
Lua binding or service that calls it would widen who holds the credential, so this gate fails
(exit 1, one `file: [rule] ...` line per file, never the line content) when any .c, .h, .cpp, .cc,
.hpp or .lua file under components/ or main/ mentions it outside the allowlist:

  components/ma_ha_cfg/                     the declaration and the definition
  components/ma_ha_link/ma_ha_link.c        the link opens the HA socket with it
  components/ma_ha_link/ma_ha_link_test.c   the link's on-device test
  components/ma_ha_tools/ma_ha_mcp_client.c the one capability-side reader (plan 03-06)

Rules (review WR-01: the gate must not pass vacuously):

  [token-reader]     the symbol outside the allowlist
  [token-namespace]  the NVS namespace string literal "ma_ha" outside components/ma_ha_cfg/: a direct
                     nvs_open("ma_ha") + nvs_get_str(.., "token", ..) reads the token without the
                     function, so only ma_ha_cfg may name the namespace
  [symbol-missing]   a required reader does not mention the symbol (the function was renamed or the
                     file moved), or no file under components/ma_ha_cfg/ does (the definition is
                     gone): either way the allowlist no longer describes the tree, so the gate fails
                     rather than report "clean"
  [unreadable]       a file in scope that exists but cannot be read is a finding, never skipped

Comments and string literals are removed first (C: // and /* */, "..." and '...'; Lua: --, --[[ ]],
"...", '...', [[ ]]), so a mention in prose is not a call and a call cannot hide behind a
comment. Any other occurrence of the identifier, including taking its address, is reported. The
namespace rule looks at string literals with the comments removed, so a comment naming "ma_ha" is
not a finding.

Exit codes: 0 clean, 1 a finding, 64 usage error.

  check_token_callers.py [--root DIR]

Without --root the file list is `git ls-files` (tracked plus untracked, not ignored) of the
repository this script lives in, so a new reader is seen before it is added; with --root DIR the
tree under DIR is walked (tests use this). Standard library only.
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
SUFFIXES = (".c", ".h", ".cpp", ".cc", ".hpp", ".lua")
NAMESPACE = "ma_ha"   # the NVS namespace of ma_ha_cfg (components/ma_ha_cfg/ma_ha_cfg.c, D-16)
# A literal whose whole content is the namespace: "ma_ha" (C, Lua), 'ma_ha' and [[ma_ha]] / [=[ma_ha]=] (Lua).
NAMESPACE_LITERAL_RE = re.compile(r'^(?:"' + NAMESPACE + r'"|\'' + NAMESPACE + r'\'|\[(=*)\[' + NAMESPACE + r'\]\1\])$')

CFG_PREFIX = "components/ma_ha_cfg/"
ALLOWED_PREFIXES = (CFG_PREFIX,)
ALLOWED_FILES = (
    "components/ma_ha_link/ma_ha_link.c",
    "components/ma_ha_link/ma_ha_link_test.c",
    "components/ma_ha_tools/ma_ha_mcp_client.c",
)
# The readers that must exist: if one stops mentioning the symbol, the function was renamed or the
# file moved, and an allowlist that no longer matches the tree proves nothing.
REQUIRED_READERS = (
    "components/ma_ha_link/ma_ha_link.c",
    "components/ma_ha_tools/ma_ha_mcp_client.c",
)


def strip_c(text, literals=None):
    """Replace C comments and string/char literals by spaces, keeping the newlines. When literals
    is a list, the raw text of every string/char literal (quotes included) is appended to it."""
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
            start = i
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
            if literals is not None:
                literals.append(text[start:i])
        else:
            out.append(c)
            i += 1
    return "".join(out)


LUA_LONG_OPEN = re.compile(r"\[(=*)\[")


def _blank(segment):
    return "".join("\n" if ch == "\n" else " " for ch in segment)


def strip_lua(text, literals=None):
    """Replace Lua comments and string literals (short and long forms) by spaces. When literals
    is a list, the raw text of every string literal (delimiters included) is appended to it."""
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
            if literals is not None:
                literals.append(text[i:end])
            out.append(_blank(text[i:end]))
            i = end
        elif c in "\"'":
            start = i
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
            if literals is not None:
                literals.append(text[start:i])
        else:
            out.append(c)
            i += 1
    return "".join(out)


def is_allowed(rel):
    return rel in ALLOWED_FILES or any(rel.startswith(p) for p in ALLOWED_PREFIXES)


def in_scope(rel):
    return rel.endswith(SUFFIXES) and rel.split("/", 1)[0] in SCAN_DIRS


def list_tracked(repo):
    res = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others",
                          "--exclude-standard", "--"] + list(SCAN_DIRS),
                         capture_output=True, check=False)
    if res.returncode != 0:
        raise OSError("git ls-files failed")
    return sorted({p for p in res.stdout.decode("utf-8", "replace").split("\0") if p and in_scope(p)})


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


def classify(path):
    """(mentions the symbol outside comments and strings, names the namespace in a string literal)."""
    raw = Path(path).read_bytes().decode("utf-8", "replace")
    lua = path.endswith(".lua")
    hit = False
    if SYMBOL in raw:
        code = strip_lua(raw) if lua else strip_c(raw)
        hit = bool(SYMBOL_RE.search(code))
    ns = False
    if NAMESPACE in raw:
        literals = []
        (strip_lua if lua else strip_c)(raw, literals)
        ns = any(NAMESPACE_LITERAL_RE.match(lit) for lit in literals)
    return hit, ns


def mentions(path):
    """True when the file holds the symbol outside comments and string literals."""
    return classify(path)[0]


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("check_token_callers: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def scan(root, use_git):
    """(allowed files that mention the symbol, findings as (file, rule, message))."""
    files = list_tracked(root) if use_git else list_walked(root)
    allowed_seen, findings = [], []
    for rel in files:
        path = Path(root) / rel
        try:
            hit, ns = classify(str(path))
        except OSError:
            if not path.exists():
                continue   # tracked but deleted in the work tree: nothing there reads anything
            findings.append((rel, "unreadable", "file in scope could not be read"))
            continue
        if hit:
            if is_allowed(rel):
                allowed_seen.append(rel)
            else:
                findings.append((rel, "token-reader", "%s called outside the allowed files" % SYMBOL))
        if ns and not rel.startswith(CFG_PREFIX):
            findings.append((rel, "token-namespace",
                             'NVS namespace "%s" named outside %s' % (NAMESPACE, CFG_PREFIX)))
    for rel in REQUIRED_READERS:
        if rel not in allowed_seen:
            findings.append((rel, "symbol-missing",
                             "expected reader of %s not found (symbol renamed or file moved)" % SYMBOL))
    if not any(rel.startswith(CFG_PREFIX) for rel in allowed_seen):
        findings.append((CFG_PREFIX, "symbol-missing",
                         "%s is not declared or defined here (symbol renamed?)" % SYMBOL))
    return allowed_seen, findings


def main(argv=None):
    ap = _Parser(prog="check_token_callers.py",
                 description="Fail when the HA token can be read outside the allowed files.")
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

    for rel, rule, message in findings:
        print("%s: [%s] %s" % (rel, rule, message))
    if findings:
        return EXIT_FINDING
    print("ok: %s is read only by the allowed files; found in: %s" % (SYMBOL, ", ".join(allowed_seen)))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
