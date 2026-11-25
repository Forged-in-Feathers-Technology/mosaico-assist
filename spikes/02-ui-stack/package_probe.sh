#!/usr/bin/env bash
# What does tools/package_irisfw.py do when the build has no ui_apps image, an empty one, or a
# minimal one? Runs the real script (unchanged) on three copies of a finished build's metadata.
# Host only: no board, no container, no package installs. Needs the system python3 and a
# finished product build directory (build-ci) for its project_description.json,
# flasher_args.json, application image, partition table and system.bin.
#
#   spikes/02-ui-stack/package_probe.sh BUILD_CI_DIR WORK_DIR > packaging.log
#
# Cases:
#   no-ui_apps-key   flasher_args.json without the "ui_apps" entry
#   zero-length      ui_apps.bin of 0 bytes
#   4096-bytes       ui_apps.bin of 4096 bytes (0xff)
# The last case passes the vendor prepare_system_update.py stage and stops at the vendor bundle
# builder because the host python lacks the Iris gateway packages (the container recipe
# installs them from tools/ci/requirements-iris.lock); the stage result is what is measured.
set -u
[[ $# -eq 2 ]] || { echo "usage: $0 BUILD_CI_DIR WORK_DIR" >&2; exit 2; }
SRC="$(cd "$1" && pwd)"
WORK="$2"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"

make_case() {
    local dir="$WORK/$1"
    rm -rf "$dir"
    mkdir -p "$dir/partition_table" "$dir/mmap_build/ui_apps/ui_apps"
    cp "$SRC/project_description.json" "$SRC/flasher_args.json" "$SRC/Mosaico-Claw.bin" "$SRC/system.bin" "$dir/"
    cp "$SRC/partition_table/partition-table.bin" "$dir/partition_table/"
}

run_case() {
    echo "== case: $1"
    python3 "$ROOT/tools/package_irisfw.py" --build-dir "$WORK/$1" --output "$WORK/$1/out.irisfw" 2>&1 \
        | grep -vE '^\s+(\^|~)' | sed -E "s#$WORK#WORK#g; s#$ROOT#ROOT#g" | tail -n 12
    echo "exit=${PIPESTATUS[0]}"
}

make_case no-ui_apps-key
python3 - "$WORK/no-ui_apps-key/flasher_args.json" <<'PY'
import json, sys
p = sys.argv[1]
d = json.load(open(p))
d.pop("ui_apps")
d["flash_files"].pop("0x9e0000", None)
json.dump(d, open(p, "w"), indent=2)
PY
run_case no-ui_apps-key

make_case zero-length
: > "$WORK/zero-length/mmap_build/ui_apps/ui_apps/ui_apps.bin"
run_case zero-length

make_case 4096-bytes
python3 -c "import sys; open(sys.argv[1],'wb').write(b'\xff'*4096)" "$WORK/4096-bytes/mmap_build/ui_apps/ui_apps/ui_apps.bin"
run_case 4096-bytes
