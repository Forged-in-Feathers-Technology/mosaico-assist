#!/usr/bin/env bash
# Fail when a build changed, emptied or never committed dependencies.lock.
#
# The incident this prevents: upstream ignored dependencies.lock in .gitignore, so
# every build re-resolved floating versions (esp_board_manager ^0.6, the registry
# components behind them) and nobody saw the result change. FND-02 needs the lock
# committed and the build to prove it left the lock alone. A lock the build had to
# rewrite means the committed one no longer describes what was built.
#
# Fails (exit 1) when dependencies.lock is
#   - untracked, missing or not in HEAD (nothing was ever committed),
#   - empty, in HEAD or in the working tree,
#   - different from HEAD, staged or not. The error lines name the component and the
#     changed lines.
#
#   tools/ci/check_lock_unchanged.sh      # run from anywhere, checks this tree
set -euo pipefail

LOCK="dependencies.lock"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

err() {
    echo "::error::check_lock_unchanged: $*"
}

if ! git ls-files --error-unmatch -- "$LOCK" > /dev/null 2>&1; then
    err "$LOCK is not tracked (untracked or missing): the build resolved dependencies that nobody committed"
    exit 1
fi
if ! git cat-file -e "HEAD:$LOCK" 2> /dev/null; then
    err "$LOCK is not in HEAD (added to the index only): commit it before building"
    exit 1
fi

bad=0
if [[ "$(git cat-file -s "HEAD:$LOCK")" -eq 0 ]]; then
    err "$LOCK is empty in HEAD"
    bad=1
fi
if [[ ! -s "$LOCK" ]]; then
    err "$LOCK is empty or missing in the working tree"
    bad=1
fi
if [[ $bad -ne 0 ]]; then
    exit 1
fi

set +e
git diff --exit-code HEAD -- "$LOCK" > /dev/null
rc=$?
set -e
if [[ $rc -eq 0 ]]; then
    echo "check_lock_unchanged: OK ($LOCK equals HEAD)"
    exit 0
fi
if [[ $rc -ne 1 ]]; then
    err "git diff failed with status $rc"
    exit 1
fi

# Name every changed line with its component. The lock is YAML: components are the
# two-space keys under `dependencies:`; every other top-level key is reported by name.
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
git show "HEAD:$LOCK" > "$tmp/old"
cp "$LOCK" "$tmp/new"
git diff -U0 HEAD -- "$LOCK" > "$tmp/diff"

count="$(grep -cE '^[-+]' "$tmp/diff" || true)"
err "$LOCK differs from HEAD: the build changed resolved dependencies. Commit an intended bump on its own; an unintended one is floating versions"
awk -v lock="$LOCK" -v max=30 '
    function track(line) {
        if (line ~ /^[^ #-]/) {
            top = line; sub(/:.*/, "", top)
            cur = "(" top ")"
        } else if (line ~ /^  [^ ]/ && top == "dependencies") {
            cur = line; sub(/^  /, "", cur); sub(/:.*/, "", cur)
        }
        return cur
    }
    FNR == 1 { top = ""; cur = "(top level)"; file++ }
    file == 1 { oldc[FNR] = track($0); next }
    file == 2 { newc[FNR] = track($0); next }
    /^@@ / {
        split($2, o, ","); split($3, n, ",")
        old = substr(o[1], 2) + 0; new = substr(n[1], 2) + 0; inhunk = 1; next
    }
    !inhunk { next }
    /^\\/ { next }
    /^-/ {
        shown++
        if (shown <= max) printf "::error file=%s,line=%d::component %s: %s\n", lock, old, oldc[old], $0
        old++; next
    }
    /^\+/ {
        shown++
        if (shown <= max) printf "::error file=%s,line=%d::component %s: %s\n", lock, new, newc[new], $0
        new++; next
    }
    END { if (shown > max) printf "::error::... and %d more changed lines\n", shown - max }
' "$tmp/old" "$tmp/new" "$tmp/diff" | tr -d '\r'
echo "check_lock_unchanged: FAILED ($count changed lines)"
exit 1
