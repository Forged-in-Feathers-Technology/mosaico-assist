#!/usr/bin/env bash
# Fail if the shape of a credential appears in a tracked file. This is a cheap, local,
# dependency-free second line behind gitleaks (tools/ci/run_gitleaks.sh): it knows this
# project's own shapes (a Home Assistant long-lived token, a Bearer header, a Wi-Fi
# pre-shared key, the board's own MAC address) and it runs before a push (plan 01-07) and
# on every CI run.
#
#   tools/ci/check_no_secrets.sh            check tracked files in the working tree
#   tools/ci/check_no_secrets.sh --staged   check what is staged for the next commit
#
# What it looks for:
#   jwt      a three-segment eyJ... value (a Home Assistant long-lived access token is one)
#   bearer   `Authorization: Bearer <20 or more token characters>`
#   psk      psk / wifi_password / wpa_passphrase assigned a quoted literal
#   board    the MAC address or USB serial recorded in .local/board.json (when that file
#            exists), in any of its spellings; the value is never printed, only the file
#   private  a tracked path under .local/ or .planning/, or .env
#
# Allowed on purpose: the redaction markers tools/ci/scrub.py writes ([[token]], [[host:1]],
# [[redacted:24]], ...), <placeholders>, ${variables}, printf formats (%s) and runs of x.
# None of those has the shape of a secret, so nothing is allow-listed by path.
#
# Exit 0 clean, 1 findings (each is `rule: file:line`, never the matched text), 2 usage.
set -euo pipefail

cd "$(dirname "$0")/../.."

staged=0
case "${1:-}" in
    "") ;;
    --staged) staged=1 ;;
    *) echo "usage: $0 [--staged]" >&2; exit 2 ;;
esac

# -I skips binary files; --cached searches the index instead of the working tree.
grep_args=(-I -n)
if [[ $staged -eq 1 ]]; then
    grep_args+=(--cached)
fi
# Generated or binary-ish files that hold hashes, not secrets, are not special-cased: the
# patterns below do not match a hash.
status=0

report() {
    local rule="$1" hits="$2"
    [[ -n "$hits" ]] || return 0
    status=1
    echo "error: $rule shape in tracked files:" >&2
    # file:line only. The text after the second colon is the matched line and is dropped.
    echo "$hits" | cut -d: -f1,2 | sed 's/^/  /' >&2
}

scan() {
    # scan RULE EXTENDED_REGEX [FILTER_REGEX_FOR_ALLOWED_LINES]
    local rule="$1" regex="$2" allowed="${3:-}" hits
    hits="$(git grep "${grep_args[@]}" -E -e "$regex" -- . || true)"
    if [[ -n "$allowed" && -n "$hits" ]]; then
        hits="$(echo "$hits" | grep -vE "$allowed" || true)"
    fi
    report "$rule" "$hits"
}

scan jwt 'eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}'

scan bearer '[Aa]uthorization["'"'"']?[[:space:]]*[:=][[:space:]]*["'"'"']?[Bb]earer[[:space:]]+[A-Za-z0-9._~+/=-]{20,}'

# A literal on the right-hand side: not a marker, placeholder, variable, format or run of x.
scan psk '(^|[^A-Za-z0-9_])(psk|wifi_?pass(word)?|wpa_?pass(phrase)?)["'"'"']?[[:space:]]*[:=][[:space:]]*["'"'"'][^"'"'"'[:space:]][^"'"'"']{7,}["'"'"']' \
    '[:=][[:space:]]*["'"'"'](\[\[|<|\$\{|\$[A-Za-z_]|%|x{8,}|X{8,})'

# The board's own identifiers, when this machine knows them. The CI runner does not have
# .local/board.json, so there the check is a no-op by design.
board_json=""
if [[ -n "${MA_LOCAL_DIR:-}" && -f "$MA_LOCAL_DIR/board.json" ]]; then
    board_json="$MA_LOCAL_DIR/board.json"
elif [[ -f .local/board.json ]]; then
    board_json=".local/board.json"
fi
if [[ -n "$board_json" ]]; then
    patterns="$(python3 -I - "$board_json" <<'PY'
import json, re, sys
try:
    data = json.load(open(sys.argv[1]))
    if not isinstance(data, dict):
        raise ValueError("not an object")
except (OSError, ValueError) as err:
    print("check_no_secrets: warning: %s is unreadable (%s); the board identifier check is skipped"
          % (sys.argv[1], err), file=sys.stderr)
    sys.exit(0)
out = []
mac = str(data.get("mac", "")).lower()
if re.fullmatch(r"[0-9a-f]{12}", mac):
    pairs = [mac[i:i + 2] for i in range(0, 12, 2)]
    out += [mac, ":".join(pairs), "-".join(pairs)]
serial = str(data.get("usb_serial", "")).lower()
if len(serial) >= 8:
    out.append(serial)
print("\n".join(sorted(set(out))))
PY
)"
    if [[ -n "$patterns" ]]; then
        hits="$(git grep "${grep_args[@]}" -i -F -f <(echo "$patterns") -- . || true)"
        report board "$hits"
    fi
fi

# Private working files that must never be tracked.
if [[ $staged -eq 1 ]]; then
    tracked="$(git diff --cached --name-only --diff-filter=ACM)"
else
    tracked="$(git ls-files)"
fi
private="$(echo "$tracked" | grep -E '^(\.local|\.planning)/|(^|/)\.env$' || true)"
if [[ -n "$private" ]]; then
    status=1
    echo "error: private paths are tracked:" >&2
    echo "$private" | sed 's/^/  /' >&2
fi

if [[ $status -eq 0 ]]; then
    echo "check_no_secrets: OK (no credential shapes in tracked files)"
else
    echo "::error::check_no_secrets: a credential-shaped value or a private path is tracked; see the lines above (values are not printed)" >&2
fi
exit $status
