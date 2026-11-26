#!/usr/bin/env bash
# Fail when the component manager re-solved dependencies during the build.
#
# The incident this prevents (plan 01-18): every build printed "Direct dependencies have
# changed, solving dependencies." and re-resolved the registry versions, so the committed
# dependencies.lock was never honoured and a new registry release (esp_display_present
# 1.2.3) reached the lock of an otherwise identical commit. tools/ci/check_lock_unchanged.sh
# sees the changed lock afterwards; this check names the cause as it happens, and also
# catches a re-solve that happened to land on the same versions.
#
# Every notice of the manager that precedes a solve contains "solving dependencies"
# (lock missing, manifests changed, direct dependencies changed, optional dependency not in
# the lock, version changed). Only the part of the log written by `idf.py build` counts: the
# board manager step solves its own temporary project ("Dependencies lock doesn't exist").
#
#   tools/ci/check_lock_honoured.sh BUILD_LOG [START_BYTE]
#
# START_BYTE is the size of BUILD_LOG before the build step started (default 0).
# Exit 0: no re-solve. Exit 1: re-solved. Exit 2: usage.
set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "usage: $0 BUILD_LOG [START_BYTE]" >&2
    exit 2
fi
LOG="$1"
START="${2:-0}"
[[ -f "$LOG" ]] || { echo "::error::check_lock_honoured: $LOG does not exist" >&2; exit 2; }
[[ "$START" =~ ^[0-9]+$ ]] || { echo "::error::check_lock_honoured: START_BYTE must be a number: $START" >&2; exit 2; }

hits="$(tail -c "+$((START + 1))" "$LOG" | grep -i 'solving dependencies' || true)"
if [[ -n "$hits" ]]; then
    echo "::error::check_lock_honoured: the component manager re-solved dependencies instead of honouring dependencies.lock:" >&2
    echo "$hits" | head -5 >&2
    echo "::error::check_lock_honoured: a stale tools/ci/cm_seed_sdkconfig.json (a \$CONFIG key a manifest uses changed value or is new; refresh it with tools/ci/cm_seed.py after a build) or a manifest change not yet locked" >&2
    exit 1
fi
echo "check_lock_honoured: OK (no re-solve during the build)"
