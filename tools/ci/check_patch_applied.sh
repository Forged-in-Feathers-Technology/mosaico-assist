#!/usr/bin/env bash
# Fail the build when the SPI2 SCT-DMA patch to ESP-IDF did not really get applied.
#
# The incident this prevents: tools/cmake/esp_idf_patch.cmake applies
# tools/esp-idf-release-v6.2-spi2-sct-fix.patch with `git apply`, and when that fails
# it only calls message(WARNING ...). On any other ESP-IDF commit the build still
# configures, compiles and links, and the firmware drives the AMOLED with the
# unpatched SPI driver: 460800-byte QSPI frames from PSRAM come out corrupted. Nothing
# in the build output says "error". This script turns the warning into a failure.
#
# Two independent proofs are required, because each can be wrong alone:
#   1. the configure log says the patch was applied (or was already applied), and has
#      no line saying it was skipped or failed;
#   2. the patch reverses cleanly on the IDF tree, i.e. its changes are really there.
# When IDF_PATH is unset only proof 1 is available and the script says so.
#
#   tools/ci/check_patch_applied.sh BUILD_LOG
#
# Exit 0: patch applied. Exit 1: not proven applied. Exit 2: usage.
set -euo pipefail

NAME="spi2_sct_fix"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PATCH="$ROOT/tools/esp-idf-release-v6.2-spi2-sct-fix.patch"

if [[ $# -ne 1 ]]; then
    echo "usage: $0 BUILD_LOG" >&2
    exit 2
fi
LOG="$1"

fail=0
err() {
    echo "::error::check_patch_applied: $*"
    fail=1
}

if [[ ! -f "$LOG" ]]; then
    err "build log not found: $LOG"
    exit 1
fi

# CMake wraps long WARNING text onto several lines, so a message can be split in the
# middle. Join the log into one line with single spaces before matching. A temporary
# file, not a pipe: with pipefail, `printf | grep -q` fails when grep exits early.
flat="$(mktemp)"
trap 'rm -f "$flat"' EXIT
tr '\r\n\t' '   ' < "$LOG" | tr -s ' ' > "$flat"

applied=0
if grep -qF "Applied ESP-IDF patch '$NAME'" "$flat" \
    || grep -qF "ESP-IDF patch '$NAME' already applied" "$flat"; then
    applied=1
fi
if [[ $applied -eq 0 ]]; then
    err "the log has neither \"Applied ESP-IDF patch '$NAME'\" nor \"ESP-IDF patch '$NAME' already applied\": the patch step did not run, or ran on another log"
fi
if grep -qF "ESP-IDF patch '$NAME' skipped" "$flat"; then
    err "the log says ESP-IDF patch '$NAME' was skipped (CMake only warned): the display would show corrupted frames"
fi
if grep -qF "ESP-IDF patch '$NAME' failed to apply" "$flat"; then
    err "the log says ESP-IDF patch '$NAME' failed to apply (CMake only warned): the display would show corrupted frames"
fi

if [[ -z "${IDF_PATH:-}" ]]; then
    echo "check_patch_applied: IDF_PATH is not set, so the ESP-IDF tree was not checked; the log alone was checked"
else
    if [[ ! -f "$PATCH" ]]; then
        err "patch file not found: $PATCH"
    elif tree_msg="$(git -C "$IDF_PATH" apply --reverse --check --whitespace=nowarn "$PATCH" 2>&1)"; then
        echo "check_patch_applied: the patch reverses cleanly on $IDF_PATH, so its changes are in the tree"
    else
        err "the patch does not reverse cleanly on IDF_PATH=$IDF_PATH, so its changes are not in the tree (git said: ${tree_msg//$'\n'/ })"
    fi
fi

if [[ $fail -ne 0 ]]; then
    exit 1
fi
echo "check_patch_applied: OK (patch '$NAME' applied)"
