#!/usr/bin/env python3
"""Judge the resolved sdkconfig of a build for the Phase 3 safe-by-default guarantees (D-17).

The firmware must not contain an external messaging channel (SAFE-01), an image or camera
route to the cloud model (SAFE-04) or the arbitrary HTTP fetch capability (D-14). Those are
set off in sdkconfig.defaults; this tool proves on the RESOLVED sdkconfig (the file the build
wrote, after every Kconfig `depends on`, `select` and default was applied) that they stayed
off, because a rename or a new default on an upstream bump would otherwise undo them silently
(RESEARCH Pitfall 10, threat T-03-30).

Grammar of a resolved line:

  CONFIG_X=y              on
  CONFIG_X=n              off
  # CONFIG_X is not set   off
  (line missing)          unknown: a failure, unless the symbol is hidden by a `depends on`
                          whose symbol is itself off (HIDDEN_BY_DEPENDS below)

Rules (each failure prints `<sdkconfig>: [rule] message`):

  forbidden-on      a forbidden symbol is =y
  forbidden-absent  a forbidden symbol has no line and is not reasoned hidden-by-depends
  symbol-renamed    a forbidden or required symbol has no `config NAME` in the Kconfig file
                    (the guard would pass vacuously on a renamed symbol)
  required-off      a required symbol (D-14 keeps) is not =y

Exit codes: 0 PASS, 1 FAIL, 2 an input cannot be read, 64 bad command line.

  check_sdkconfig_safe.py --sdkconfig FILE --kconfig FILE [--json-out FILE]

Standard library only. Run it on the product's resolved sdkconfig; tools/ci/build_inside.sh
does so after every product build (exit 26).
"""
import argparse
import json
import re
import sys

EXIT_PASS, EXIT_FAIL, EXIT_BAD, EXIT_USAGE = 0, 1, 2, 64

# Symbols that must be off in the resolved config, with the requirement they serve.
FORBIDDEN = (
    ("CONFIG_APP_CLAW_CAP_IM_QQ", "SAFE-01"),
    ("CONFIG_APP_CLAW_CAP_IM_FEISHU", "SAFE-01"),
    ("CONFIG_APP_CLAW_CAP_IM_TG", "SAFE-01"),
    ("CONFIG_APP_CLAW_CAP_IM_WECHAT", "SAFE-01"),
    ("CONFIG_APP_CLAW_CAP_LLM_INSPECT", "SAFE-04"),
    ("CONFIG_APP_CLAW_LUA_MODULE_CAMERA", "SAFE-04"),
    ("CONFIG_APP_CLAW_LUA_MODULE_VISION", "SAFE-04"),
    ("CONFIG_APP_CLAW_LUA_MODULE_IMAGE", "SAFE-04"),
    ("CONFIG_APP_CLAW_CAP_HTTP_REQUEST", "D-14"),
)

# Symbols that must stay =y (D-14 keeps these capabilities).
REQUIRED = (
    ("CONFIG_APP_CLAW_CAP_LUA", "D-14"),
    ("CONFIG_APP_CLAW_CAP_SKILL_MGR", "D-14"),
    ("CONFIG_APP_CLAW_CAP_WEB_SEARCH", "D-14"),
)

# A forbidden symbol may have no line when Kconfig hides it. Each entry is reasoned: the symbol
# is declared `depends on <dependency>` in components/app_claw/Kconfig, so a build whose
# dependency is off never resolves it. The exemption holds only while the dependency is off
# (a missing or `is not set` line); with the dependency on, the symbol must have its own line.
HIDDEN_BY_DEPENDS = {
    "CONFIG_APP_CLAW_LUA_MODULE_VISION": (
        "CONFIG_ESP_BOARD_DEV_CAMERA_SUPPORT",
        "`config APP_CLAW_LUA_MODULE_VISION` has `depends on ESP_BOARD_DEV_CAMERA_SUPPORT`"),
}


class InputError(Exception):
    """An input file cannot be read."""


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError as exc:
        raise InputError("cannot read %s: %s" % (path, exc.strerror))


_SET = re.compile(r"^(CONFIG_[A-Za-z0-9_]+)=(.*)$")
_UNSET = re.compile(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$")


def parse_sdkconfig(text):
    """Map symbol to 'y', 'n' or the raw value. A symbol with no line is absent from the map."""
    state = {}
    for line in text.splitlines():
        line = line.strip()
        m = _SET.match(line)
        if m:
            state[m.group(1)] = m.group(2)
            continue
        m = _UNSET.match(line)
        if m:
            state[m.group(1)] = "n"
    return state


def kconfig_symbols(text):
    """The symbol names (with the CONFIG_ prefix) declared by `config NAME` or `menuconfig NAME`."""
    found = set()
    for m in re.finditer(r"^\s*(?:menu)?config\s+([A-Za-z0-9_]+)\b", text, re.MULTILINE):
        found.add("CONFIG_" + m.group(1))
    return found


def is_on(state, symbol):
    return state.get(symbol) == "y"


def judge(sdkconfig_path, state, declared):
    """Return a list of (rule, symbol, message) failures."""
    failures = []
    for symbol, why in FORBIDDEN + REQUIRED:
        if symbol not in declared:
            failures.append(("symbol-renamed", symbol,
                             "%s is not declared in the Kconfig file (%s); a rename on an "
                             "upstream bump would make this guard pass vacuously" % (symbol, why)))
    for symbol, why in FORBIDDEN:
        value = state.get(symbol)
        if value == "y":
            failures.append(("forbidden-on", symbol, "%s=y (%s)" % (symbol, why)))
        elif value is None:
            hidden = HIDDEN_BY_DEPENDS.get(symbol)
            if hidden and not is_on(state, hidden[0]):
                continue
            detail = "%s has no line in the resolved config (%s); it must be an explicit off line" % (
                symbol, why)
            if hidden:
                detail += "; the hidden-by-depends exemption does not apply because %s is on" % hidden[0]
            failures.append(("forbidden-absent", symbol, detail))
        elif value != "n":
            failures.append(("forbidden-on", symbol, "%s=%s (%s)" % (symbol, value, why)))
    for symbol, why in REQUIRED:
        if not is_on(state, symbol):
            shown = state.get(symbol)
            failures.append(("required-off", symbol,
                             "%s is %s, it must be =y (%s)" % (
                                 symbol, "missing" if shown is None else "=" + shown, why)))
    return failures


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("check_sdkconfig_safe: %s\n" % message)
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    ap = _Parser(prog="check_sdkconfig_safe.py",
                 description="Check a resolved sdkconfig for the safe-by-default guarantees.")
    ap.add_argument("--sdkconfig", required=True, metavar="FILE", help="the resolved sdkconfig")
    ap.add_argument("--kconfig", required=True, metavar="FILE",
                    help="components/app_claw/Kconfig (the symbols must still exist there)")
    ap.add_argument("--json-out", metavar="FILE", help="also write the JSON report to FILE")
    args = ap.parse_args(argv)

    try:
        state = parse_sdkconfig(read_text(args.sdkconfig))
        declared = kconfig_symbols(read_text(args.kconfig))
    except InputError as exc:
        sys.stderr.write("check_sdkconfig_safe: %s\n" % exc)
        return EXIT_BAD
    if not state:
        sys.stderr.write("check_sdkconfig_safe: %s holds no CONFIG_ lines\n" % args.sdkconfig)
        return EXIT_BAD

    failures = judge(args.sdkconfig, state, declared)
    report = {
        "verdict": "FAIL" if failures else "PASS",
        "forbidden": {s: state.get(s, "missing") for s, _ in FORBIDDEN},
        "required": {s: state.get(s, "missing") for s, _ in REQUIRED},
        "failures": [{"rule": r, "symbol": s, "message": m} for r, s, m in failures],
    }
    if args.json_out:
        try:
            with open(args.json_out, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
        except OSError as exc:
            sys.stderr.write("check_sdkconfig_safe: cannot write %s: %s\n"
                             % (args.json_out, exc.strerror))
            return EXIT_BAD
    for rule, _symbol, message in failures:
        sys.stdout.write("%s: [%s] %s\n" % (args.sdkconfig, rule, message))
    if failures:
        sys.stdout.write("check_sdkconfig_safe: FAIL (%d)\n" % len(failures))
        return EXIT_FAIL
    sys.stdout.write("check_sdkconfig_safe: PASS (%d symbols off, %d required on)\n"
                     % (len(FORBIDDEN), len(REQUIRED)))
    return EXIT_PASS


if __name__ == "__main__":
    sys.exit(main())
