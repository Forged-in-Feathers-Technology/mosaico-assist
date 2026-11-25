#!/usr/bin/env bash
# Run gitleaks over the history and over the tracked tree, the same way in CI and locally.
#
#   tools/ci/run_gitleaks.sh GITLEAKS_BINARY [git|dir|both]     (default: both)
#
#   git   `gitleaks git`: every commit reachable from every ref of this clone (CI checks
#         out with fetch-depth 0 so that is the whole history)
#   dir   `gitleaks dir` over an export of HEAD (`git archive`): exactly the tracked files,
#         without submodule contents and without anything ignored by git. Scanning the live
#         working tree instead would also read .local/ (build trees, dumps) and the
#         submodule checkouts, which are neither pushed nor ours to review.
#
# Both modes use .gitleaks.toml (default rules plus ours, nothing allow-listed) with
# --redact, so a finding prints the rule, file and line but never the value. The reviewed
# baseline .gitleaks-baseline.json is passed when it exists; it is created only after a
# human has looked at specific findings (plan 01-07), never to silence a scan.
#
# Exit 0 no leaks, 1 leaks found, 2 usage.
set -euo pipefail

[[ $# -ge 1 && $# -le 2 ]] || { echo "usage: $0 GITLEAKS_BINARY [git|dir|both]" >&2; exit 2; }
BIN="$1"
MODE="${2:-both}"
case "$MODE" in git | dir | both) ;; *) echo "usage: $0 GITLEAKS_BINARY [git|dir|both]" >&2; exit 2 ;; esac
[[ -x "$BIN" ]] || { echo "::error::run_gitleaks: $BIN is not an executable file" >&2; exit 2; }

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
[[ -f .gitleaks.toml ]] || { echo "::error::run_gitleaks: .gitleaks.toml is missing; refusing to scan with a different rule set" >&2; exit 2; }

common=(--no-banner --redact -v --exit-code 1 --config "$ROOT/.gitleaks.toml")
if [[ -f .gitleaks-baseline.json ]]; then
    common+=(--baseline-path "$ROOT/.gitleaks-baseline.json")
    echo "run_gitleaks: using the reviewed baseline .gitleaks-baseline.json"
fi

status=0
if [[ "$MODE" == git || "$MODE" == both ]]; then
    echo "run_gitleaks: history ($(git rev-list --all --count) commits reachable)"
    "$BIN" git "${common[@]}" "$ROOT" || status=1
fi
if [[ "$MODE" == dir || "$MODE" == both ]]; then
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    git archive HEAD | tar -x -C "$tmp"
    echo "run_gitleaks: tracked tree at $(git rev-parse --short HEAD) ($(find "$tmp" -type f | wc -l) files)"
    "$BIN" dir "${common[@]}" "$tmp" || status=1
fi

if [[ $status -ne 0 ]]; then
    echo "::error::run_gitleaks: gitleaks reported leaks (rule, file and line are above; values are redacted). Review them with the owner; do not allow-list wholesale." >&2
fi
exit $status
