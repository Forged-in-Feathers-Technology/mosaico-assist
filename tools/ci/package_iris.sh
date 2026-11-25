#!/usr/bin/env bash
# The .irisfw packaging step of the build recipe, with the vendor Iris tool's own packages.
#
# `esp_iris.py bundle build` imports the whole Iris gateway (aiohttp, zeroconf, ...). Those
# packages are not part of the container's hash-locked build set (requirements.lock), so they
# come from a second hash-locked set, tools/ci/requirements-iris.lock, installed with
# --require-hashes --only-binary into an isolated --target directory. Only this step puts that
# directory on PYTHONPATH; the build steps before it never see it. Before and after, the
# build environment is snapshotted (tools/ci/iris_isolation.py) and must be identical, and no
# package of the set may resolve into the isolated directory in the build's own view.
#
#   tools/ci/package_iris.sh BUILD_DIR_ABSOLUTE
#
# MA_IRIS_DEPS_DIR (absolute, default /tmp/ma-iris-deps) is the target directory; it must not
# exist yet or must be empty. Needs `python` (the IDF environment) on PATH.
# Exit: 0 bundle built; 2 usage; 22 target directory in use; any other status is the failing
# step's own (install, isolation check, packaging). A failure here is a failed build.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOCK="$ROOT/tools/ci/requirements-iris.lock"
DEPS="${MA_IRIS_DEPS_DIR:-/tmp/ma-iris-deps}"

[[ $# -eq 1 && "$1" == /* ]] || { echo "usage: $0 BUILD_DIR_ABSOLUTE" >&2; exit 2; }
BUILD="$1"
[[ "$DEPS" == /* && "$DEPS" != "$ROOT" && "$DEPS" != "$ROOT"/* && "$DEPS" != / ]] \
    || { echo "::error::package_iris: MA_IRIS_DEPS_DIR must be an absolute path outside the source tree: $DEPS" >&2; exit 2; }
if [[ -e "$DEPS" && -n "$(ls -A "$DEPS" 2> /dev/null || true)" ]]; then
    echo "::error::package_iris: $DEPS is not empty" >&2
    exit 22
fi

iso() { python "$ROOT/tools/ci/iris_isolation.py" "$@"; }
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

echo "==> Iris packaging dependencies: environment before the install"
env -u PYTHONPATH python "$ROOT/tools/ci/iris_isolation.py" snapshot "$LOCK" "$DEPS" --view main > "$work/before.json"

echo "==> Iris packaging dependencies: hash-locked install into $DEPS"
env -u PYTHONPATH python -m pip install --disable-pip-version-check --no-input --no-deps \
    --require-hashes --only-binary :all: --target "$DEPS" -r "$LOCK"

echo "==> Iris packaging dependencies: the build's own view is unchanged and not shadowed"
env -u PYTHONPATH python "$ROOT/tools/ci/iris_isolation.py" snapshot "$LOCK" "$DEPS" --view main > "$work/after-install.json"
iso same "$work/before.json" "$work/after-install.json"

echo "==> Iris packaging dependencies: the packaging step sees the vendor pins"
PYTHONPATH="$DEPS${PYTHONPATH:+:$PYTHONPATH}" python "$ROOT/tools/ci/iris_isolation.py" snapshot "$LOCK" "$DEPS" --view vendor > "$work/vendor-view.json"

echo "==> Iris firmware bundle"
PYTHONPATH="$DEPS${PYTHONPATH:+:$PYTHONPATH}" python "$ROOT/tools/package_irisfw.py" --build-dir "$BUILD"

echo "==> Iris packaging dependencies: the build's own view after packaging"
env -u PYTHONPATH python "$ROOT/tools/ci/iris_isolation.py" snapshot "$LOCK" "$DEPS" --view main > "$work/after-package.json"
iso same "$work/before.json" "$work/after-package.json"

python - "$work" "$BUILD/iris-isolation.json" <<'PY'
import json, sys
work, out = sys.argv[1:3]
load = lambda name: json.load(open("%s/%s.json" % (work, name)))
json.dump({"build_environment_before": load("before"), "build_environment_after_install": load("after-install"),
           "packaging_step_view": load("vendor-view"), "build_environment_after_packaging": load("after-package"),
           "build_environment_unchanged": True, "none_resolves_into_isolated_directory": True},
          open(out, "w"), indent=2, sort_keys=True)
PY
echo "package_iris: OK"
