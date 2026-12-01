#!/usr/bin/env bash
# The one build recipe, run inside the pinned espressif/idf container. docker_build.sh
# runs it for a local build and the CI "build" job runs it unchanged, so a green CI build
# and a local build mean the same thing.
#
# What the recipe refuses to do silently (each one was a way for the research to find a
# build that "worked" and was wrong):
#   - build on another ESP-IDF commit than the pinned one              (exit 20)
#   - install a Python package that is not pinned by hash in requirements.lock
#   - build over a non-empty build directory: CMake would not configure again, the log
#     would not contain the patch lines and the patch check would prove nothing (exit 22)
#   - build anywhere but /work (exit 25; docker_build.sh already uses 23 for itself). The component manager writes the absolute path of
#     this tree into dependencies.lock's manifest_hash (components/gen_bmgr_codes/
#     idf_component.yml holds absolute `path:` entries), so the same commit built at
#     another path gets another hash and fails the lock check. Measured on 3882ce2: /work
#     gives 3c94cfe6..., /__w/mosaico-assist/mosaico-assist (the GitHub runner checkout)
#     gives 4d6a1348.... docker_build.sh mounts the clone at /work; the CI build job copies
#     its checkout to /work first.
#   - carry on after the SPI2 SCT-DMA patch was skipped (CMake only warns)
#     -> check_patch_applied.sh
#   - finish while dependencies.lock differs from the committed one
#     -> check_lock_unchanged.sh
#   - re-solve the registry versions during the build instead of honouring dependencies.lock
#     (the component manager does so in its first, config-less pass unless it is given the
#     sdkconfig seed tools/ci/cm_seed_sdkconfig.json) -> check_lock_honoured.sh, cm_seed.py
#   - ship an IM channel, an image route to the cloud model or the HTTP fetch capability: the
#     resolved sdkconfig of the product is judged by tools/ci/check_sdkconfig_safe.py after
#     the lock checks (D-17; exit 26)
#   - package the .irisfw with packages the build set does not pin: the vendor Iris tool's
#     runtime set is a second hash-locked file (tools/ci/requirements-iris.lock) installed
#     into an isolated directory for that one step -> package_iris.sh
#
#   tools/ci/build_inside.sh BUILD_DIR [PROJECT_DIR] [-- IDF_PY_GLOBAL_ARGS...]
#
# Run as root; it changes into the tree root (the directory above tools/), which must be
# /work (exit 25 otherwise; the variable MA_BUILD_ROOT_FOR_TESTS exists only so the unit
# tests can run the script in a temporary tree, and neither docker_build.sh nor the CI
# workflow may set it: tools/ci/test_ci_workflow.py checks that).
# BUILD_DIR is relative to the tree root. Without PROJECT_DIR it builds the product: the
# board manager step, the build and the .irisfw bundle. With PROJECT_DIR (relative to
# the tree root) it builds that standalone project only: no board manager step, no
# bundle; flasher_args.json and the app image are copied to BUILD_DIR/artifacts/.
# Extra arguments after `--` are idf.py global options (for example
# -DESP_MOSAICO_BUILD_PROFILE=FILE). They go before `idf.py build` (and before the standalone
# project's build), not before `idf.py bmgr`: on a fresh tree the board manager bootstrap
# refuses to run when idf.py was given any -D option ("esp_board_manager is missing or failed to
# load", measured in plans 01-12 and 01-23), and bmgr only generates board files, so no
# configure-time option is lost. Without extra arguments nothing changes.
#
# MOSAICO_APP_PROJECT_ID is deliberately not passed: it is not defined anywhere under
# third-party/esp-mosaico-utils at the pinned commit (searched when this was written),
# so the flag would do nothing. If an upstream bump adds it, add it here and pin a value.
#
# Output: BUILD_DIR/build.log, BUILD_DIR/build-manifest.json and, for the product,
# BUILD_DIR/Mosaico-Claw-system-update.irisfw and BUILD_DIR/iris-isolation.json.
set -euo pipefail

IDF_COMMIT_EXPECTED="2b10d1278a547f5dc92efbe516144b4ae85f80cb"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REQUIRED_ROOT="${MA_BUILD_ROOT_FOR_TESTS:-/work}"

usage() {
    echo "usage: $0 BUILD_DIR [PROJECT_DIR] [-- IDF_PY_GLOBAL_ARGS...]" >&2
    exit 2
}

[[ $# -ge 1 ]] || usage
BUILD_DIR="$1"
shift
PROJECT_DIR=""
if [[ $# -gt 0 && "$1" != "--" ]]; then
    PROJECT_DIR="$1"
    shift
fi
IDF_ARGS=()
if [[ $# -gt 0 ]]; then
    [[ "$1" == "--" ]] || usage
    shift
    IDF_ARGS=("$@")
fi
case "$BUILD_DIR" in
    /* | *..*) echo "::error::build_inside: BUILD_DIR must be a relative path without '..': $BUILD_DIR" >&2; exit 2 ;;
esac
case "$PROJECT_DIR" in
    /* | *..*) echo "::error::build_inside: PROJECT_DIR must be a relative path without '..': $PROJECT_DIR" >&2; exit 2 ;;
esac

# Before anything is created or run: a tree at another path resolves another manifest_hash.
if [[ "$ROOT" != "$REQUIRED_ROOT" ]]; then
    echo "::error::build_inside: this tree is at $ROOT, not at $REQUIRED_ROOT. The build must run at $REQUIRED_ROOT because the component manager writes the absolute path of the tree into dependencies.lock (manifest_hash, via the absolute path: entries of components/gen_bmgr_codes/idf_component.yml); the same commit built at another path gets another hash and fails the lock check. Use tools/host/docker_build.sh, or in CI copy the checkout to $REQUIRED_ROOT first (see the build job in .github/workflows/ci.yml)." >&2
    exit 25
fi

cd "$ROOT"

# Before anything is installed or run: a used build directory makes the rest meaningless.
build_abs="$ROOT/$BUILD_DIR"
if [[ -e "$build_abs" ]] && [[ -n "$(ls -A "$build_abs" 2> /dev/null || true)" ]]; then
    echo "::error::build_inside: $BUILD_DIR already exists and is not empty. CMake would not configure again, so the log would lack the patch lines and the patch check would prove nothing. Build in a fresh clone." >&2
    exit 22
fi

if [[ -z "${IDF_PATH:-}" ]]; then
    echo "::error::build_inside: IDF_PATH is not set; run this inside the espressif/idf container" >&2
    exit 2
fi

# The tree and the IDF checkout are owned by other users than root (the clone by the
# caller). Trust exactly those two directories, unless the caller already configured it.
if [[ -z "${GIT_CONFIG_COUNT:-}" ]]; then
    export GIT_CONFIG_COUNT=2
    export GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$ROOT"
    export GIT_CONFIG_KEY_1=safe.directory GIT_CONFIG_VALUE_1="$IDF_PATH"
fi

echo "==> ESP-IDF commit"
idf_commit="$(git -C "$IDF_PATH" rev-parse HEAD)"
if [[ "$idf_commit" != "$IDF_COMMIT_EXPECTED" ]]; then
    echo "::error::build_inside: ESP-IDF at $IDF_PATH is $idf_commit, expected $IDF_COMMIT_EXPECTED. The SPI2 patch and the pinned components were verified only on the expected commit." >&2
    exit 20
fi
echo "ESP-IDF $idf_commit"

echo "==> Environment"
set +eu
# shellcheck disable=SC1091
. "$IDF_PATH/export.sh" > /dev/null
export_rc=$?
set -eu
if [[ $export_rc -ne 0 ]]; then
    echo "::error::build_inside: $IDF_PATH/export.sh failed with status $export_rc" >&2
    exit 1
fi

echo "==> Python packages (hashes required, wheels only)"
python -m pip install --disable-pip-version-check --no-input --no-deps \
    --require-hashes --only-binary :all: -r requirements.lock
python -m pip check
component_manager="$(python -c 'import importlib.metadata as m; print(m.version("idf-component-manager"))')"
echo "idf-component-manager $component_manager"

mkdir -p "$build_abs"
log="$build_abs/build.log"
: > "$log"

# Run a command, show its output and keep it in the log. The pipe's status is the
# command's (pipefail), so a failed build is a failed script.
logged() {
    "$@" 2>&1 | tee -a "$log"
}

if [[ -n "$PROJECT_DIR" ]]; then
    [[ -f "$PROJECT_DIR/CMakeLists.txt" ]] || { echo "::error::build_inside: no CMakeLists.txt in $PROJECT_DIR" >&2; exit 2; }
    idf=(idf.py -C "$ROOT/$PROJECT_DIR" -B "$build_abs" "${IDF_ARGS[@]}")
    lock_file="$ROOT/$PROJECT_DIR/dependencies.lock"
    echo "==> Standalone project $PROJECT_DIR: build"
    logged "${idf[@]}" build
else
    idf=(idf.py -B "$build_abs" "${IDF_ARGS[@]}")
    lock_file="$ROOT/dependencies.lock"
    echo "==> Board manager"
    logged idf.py -B "$build_abs" bmgr -c ./boards -b esp_mosaico
    # The component manager's first pass of a configure runs before any sdkconfig exists and
    # drops every `rules: if $CONFIG{...}` dependency, so it re-solves the registry versions
    # and never honours dependencies.lock (plan 01-18). It reads <build dir>/config/sdkconfig.json
    # when that file exists, so give it the values the manifests ask for; ESP-IDF's kconfig
    # step overwrites the file. Why and how to refresh: tools/ci/cm_seed.py. Only for the
    # product, whose lock is committed and checked.
    mkdir -p "$build_abs/config"
    cp "$ROOT/tools/ci/cm_seed_sdkconfig.json" "$build_abs/config/sdkconfig.json"
    build_log_start="$(wc -c < "$log")"
    echo "==> Build"
    logged "${idf[@]}" build
fi

echo "==> Check: SPI2 patch applied"
if [[ -z "$PROJECT_DIR" ]] || grep -q 'esp_idf_patch.cmake' "$PROJECT_DIR/CMakeLists.txt"; then
    "$ROOT/tools/ci/check_patch_applied.sh" "$log"
else
    echo "build_inside: $PROJECT_DIR does not include esp_idf_patch.cmake, so the SPI2 patch is not part of this build; check skipped"
fi

echo "==> Check: dependencies.lock unchanged"
if [[ -n "$PROJECT_DIR" ]]; then
    echo "build_inside: standalone project; its lock ($PROJECT_DIR/dependencies.lock) is not checked here"
elif git cat-file -e HEAD:dependencies.lock 2> /dev/null; then
    "$ROOT/tools/ci/check_lock_unchanged.sh"
    echo "==> Check: dependencies.lock honoured (no re-solve)"
    "$ROOT/tools/ci/check_lock_honoured.sh" "$log" "$build_log_start"
else
    echo "::warning::build_inside: no committed dependencies.lock yet; this build wrote one. Commit it before any build is compared (FND-02)."
fi

echo "==> Check: safe-by-default resolved sdkconfig"
if [[ -n "$PROJECT_DIR" ]]; then
    echo "build_inside: standalone project; the product's safe-by-default check does not apply"
else
    # The resolved file, not sdkconfig.defaults: it is what the build used after every
    # `depends on` and default (RESEARCH Pitfall 10). Its own exit code is not passed on: 26.
    safe_rc=0
    logged python "$ROOT/tools/ci/check_sdkconfig_safe.py" --sdkconfig "$ROOT/sdkconfig" \
        --kconfig "$ROOT/components/app_claw/Kconfig" \
        --kconfig "$ROOT/components/ma_memprobe/Kconfig" \
        --kconfig "$ROOT/components/ma_face/Kconfig" \
        --kconfig "$ROOT/components/ma_presence/Kconfig" \
        --json-out "$build_abs/sdkconfig-safe.json" || safe_rc=$?
    if [[ $safe_rc -ne 0 ]]; then
        echo "::error::build_inside: check_sdkconfig_safe.py failed with status $safe_rc (output above): the resolved sdkconfig no longer has every IM, image and HTTP fetch symbol off, a bench diagnostic is on without CONFIG_MA_BENCH_BUILD (D-15), or a guarded symbol was renamed. Fix sdkconfig.defaults or the checker's symbol list; never relax the check to pass a build." >&2
        exit 26
    fi
fi

irisfw_args=()
if [[ -z "$PROJECT_DIR" ]]; then
    # The vendor Iris tool needs its own hash-locked packages, installed into an isolated
    # directory and used by this step only (tools/ci/package_iris.sh). No `|| true`: a
    # packaging failure is a failed build (tools/ci/test_build_checks.py checks this).
    "$ROOT/tools/ci/package_iris.sh" "$build_abs"
    irisfw_args=(--irisfw "$build_abs/Mosaico-Claw-system-update.irisfw")
    [[ -f "${irisfw_args[1]}" ]] || { echo "::error::build_inside: package_irisfw.py did not write ${irisfw_args[1]}" >&2; exit 1; }
else
    echo "==> Artifacts"
    mkdir -p "$build_abs/artifacts"
    cp "$build_abs/flasher_args.json" "$build_abs/artifacts/"
    app_image="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["app"]["file"])' "$build_abs/flasher_args.json")"
    cp "$build_abs/$app_image" "$build_abs/artifacts/"
fi

echo "==> Manifest"
python "$ROOT/tools/ci/build_manifest.py" "$build_abs" --out "$build_abs/build-manifest.json" \
    --image-digest "${MA_IMAGE_DIGEST:-}" --idf-commit "$idf_commit" \
    --component-manager "$component_manager" --lock "$lock_file" "${irisfw_args[@]}"
if [[ -n "$PROJECT_DIR" ]]; then
    cp "$build_abs/build-manifest.json" "$build_abs/artifacts/"
fi
echo "build_inside: OK ($BUILD_DIR)"
