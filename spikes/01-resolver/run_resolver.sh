#!/usr/bin/env bash
# One real `idf.py reconfigure` of a named esp-sr / human_face_detect pair, inside the
# digest-pinned espressif/idf container (spike 01-resolver, FND-04). Nothing here is part
# of the product build (D-12).
#
#   spikes/01-resolver/run_resolver.sh N [--esp-sr X.Y.Z] [--hfd X.Y.Z] [--product [--control]]
#
#   N           run number; output is $LOCAL/resolver/solver-N.log (or product-N.log)
#   --esp-sr    esp-sr version for this run (default 2.6.1, the version in the committed manifest)
#   --hfd       human_face_detect version for this run (default 0.5.2)
#   --product   instead of the throwaway project, run bmgr + reconfigure in the product tree
#               with the probe component added by a build profile (the product manifests are
#               not edited); the generated dependencies.lock is compared with the committed one
#   --control   with --product: the same run without the probe, to show what the product lock
#               does by itself in this container
#
# Same rules as tools/host/docker_build.sh: a clone of HEAD (uncommitted changes are NOT in
# the run), the image by digest from UPSTREAM.md, one build at a time (flock on
# $LOCAL/build.lock), only the clone mounted, no device, root inside and a chown back at the
# end. The component manager already in the image is the locked version; the script records
# the version and refuses to run on a different one.
#
# Exit: 0 reconfigure exit 0; 2 usage; 20 wrong IDF commit or component manager; 21 build
# lock held; 23 work directory exists; 24 clone problem; otherwise the container status
# (the reconfigure exit status). The solver log is saved in every case.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
fail() { local c="$1"; shift; echo "::error::run_resolver: $*" >&2; exit "$c"; }
usage() { sed -n '2,24p' "${BASH_SOURCE[0]}" >&2; exit 2; }

[[ $# -ge 1 ]] || usage
N="$1"; shift
ESP_SR="2.6.1"; HFD="0.5.2"; PRODUCT=0; CONTROL=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --esp-sr) [[ $# -ge 2 ]] || usage; ESP_SR="$2"; shift 2 ;;
        --hfd) [[ $# -ge 2 ]] || usage; HFD="$2"; shift 2 ;;
        --product) PRODUCT=1; shift ;;
        --control) CONTROL=1; shift ;;
        *) usage ;;
    esac
done
[[ "$N" =~ ^[0-9a-z]+$ ]] || fail 2 "N must match [0-9a-z]+: $N"
[[ "$ESP_SR" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail 2 "--esp-sr must be X.Y.Z: $ESP_SR"
[[ "$HFD" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail 2 "--hfd must be X.Y.Z: $HFD"
[[ $CONTROL -eq 0 || $PRODUCT -eq 1 ]] || fail 2 "--control needs --product"

# --- pins, read from UPSTREAM.md (the single record) -----------------------------------------
IMAGE_DIGEST="$(sed -n 's/^| container | \(sha256:[0-9a-f]\{64\}\) |.*/\1/p' "$ROOT/UPSTREAM.md")"
IDF_COMMIT="$(sed -n 's/^| esp-idf | \([0-9a-f]\{40\}\) |.*/\1/p' "$ROOT/UPSTREAM.md")"
[[ -n "$IMAGE_DIGEST" && -n "$IDF_COMMIT" ]] || fail 2 "cannot read the container digest and the esp-idf commit from UPSTREAM.md"
grep -q "IMAGE_DIGEST=\"$IMAGE_DIGEST\"" "$ROOT/tools/host/docker_build.sh" \
    || fail 2 "UPSTREAM.md and tools/host/docker_build.sh name different container digests"
IMAGE="espressif/idf@$IMAGE_DIGEST"
CM_EXPECTED="$(sed -n 's/^idf-component-manager==\([0-9.]*\) .*/\1/p' "$ROOT/requirements.lock")"
[[ -n "$CM_EXPECTED" ]] || fail 2 "cannot read the idf-component-manager pin from requirements.lock"

common="$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)" || fail 2 "not a git checkout"
LOCAL="${MA_LOCAL_DIR:-$(dirname "$common")/.local}"
OUT="$LOCAL/resolver"
mkdir -p -m 700 "$LOCAL" "$OUT"
SHA="$(git -C "$ROOT" rev-parse --verify HEAD)"

if [[ $PRODUCT -eq 1 ]]; then
    PREFIX="product"
    [[ $CONTROL -eq 1 ]] && PREFIX="product-control"
else
    PREFIX="solver"
fi
LOG="$OUT/$PREFIX-$N.log"
LABEL="resolver-$PREFIX-$N"
SRC="$LOCAL/build/$LABEL/src"
[[ ! -e "$LOCAL/build/$LABEL" && ! -e "$LOG" ]] || fail 23 "$LABEL or $LOG exists; use another N"

# The product tree needs its submodules: let docker_build.sh prepare it (it takes and
# releases the build lock itself, so this happens before our own lock).
if [[ $PRODUCT -eq 1 ]]; then
    "$ROOT/tools/host/docker_build.sh" "$LABEL" --ref "$SHA" --prepare-only > "$OUT/$PREFIX-$N.prepare.log" 2>&1 \
        || fail 24 "docker_build.sh --prepare-only failed, see $OUT/$PREFIX-$N.prepare.log"
fi

exec 9> "$LOCAL/build.lock"
flock -n 9 || fail 21 "another build holds $LOCAL/build.lock"

if [[ $PRODUCT -eq 0 ]]; then
    mkdir -p -m 700 "$LOCAL/build/$LABEL"
    git clone --quiet --no-local --no-checkout "$(dirname "$common")" "$SRC" || fail 24 "git clone failed"
    git -C "$SRC" checkout --quiet --detach "$SHA" || fail 24 "cannot check out $SHA"
    git -C "$SRC" remote remove origin
fi

CHOWN_NEEDED=1
give_back() {
    if [[ $CHOWN_NEEDED -eq 1 ]]; then
        CHOWN_NEEDED=0
        docker run --rm --user 0:0 --entrypoint chown -v "$SRC:/work" "$IMAGE" \
            -R "$(id -u):$(id -g)" /work 9>&- \
            || echo "::warning::run_resolver: could not give $SRC back; run: sudo chown -R $(id -u):$(id -g) $SRC" >&2
    fi
}
trap give_back EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# --- the pair under test: rewrite exactly the two version lines, then show the file ----------
if [[ $PRODUCT -eq 1 ]]; then
    MANIFEST="$SRC/spikes/01-resolver/product_probe/idf_component.yml"
else
    MANIFEST="$SRC/spikes/01-resolver/main/idf_component.yml"
fi
sed -i \
    -e "s|^  espressif/esp-sr: \".*\"\$|  espressif/esp-sr: \"$ESP_SR\"|" \
    -e "s|^  espressif/human_face_detect: \".*\"\$|  espressif/human_face_detect: \"$HFD\"|" "$MANIFEST"
grep -qx "  espressif/esp-sr: \"$ESP_SR\"" "$MANIFEST" && grep -qx "  espressif/human_face_detect: \"$HFD\"" "$MANIFEST" \
    || fail 2 "manifest rewrite did not produce the requested pair in $MANIFEST"

if [[ $PRODUCT -eq 1 ]]; then
    PROFILE_ARG=""
    [[ $CONTROL -eq 1 ]] || PROFILE_ARG="-DESP_MOSAICO_BUILD_PROFILE=spikes/01-resolver/product_probe_profile.cmake"
    INNER='
cd /work
echo "== idf.py bmgr -c ./boards -b esp_mosaico"
idf.py bmgr -c ./boards -b esp_mosaico; echo "RESOLVER_EXIT bmgr=$?"
echo "== idf.py -B build-ci '"$PROFILE_ARG"' reconfigure"
idf.py -B build-ci '"$PROFILE_ARG"' reconfigure; rc=$?
echo "RESOLVER_EXIT reconfigure=$rc"
exit $rc'
else
    INNER='
cd /work/spikes/01-resolver
echo "== idf.py set-target esp32s31"
idf.py set-target esp32s31; echo "RESOLVER_EXIT set-target=$?"
echo "== idf.py reconfigure"
idf.py reconfigure; rc=$?
echo "RESOLVER_EXIT reconfigure=$rc"
exit $rc'
fi

PREAMBLE='
set +eu
. "$IDF_PATH/export.sh" > /dev/null; export_rc=$?
set -u
[ "$export_rc" -eq 0 ] || { echo "export.sh failed: $export_rc"; exit 1; }
idf_commit="$(git -C "$IDF_PATH" rev-parse HEAD)"
echo "== ESP-IDF $idf_commit"
[ "$idf_commit" = "'"$IDF_COMMIT"'" ] || { echo "::error::wrong IDF commit"; exit 20; }
cm="$(python -c "import importlib.metadata as m; print(m.version(\"idf-component-manager\"))")"
echo "== idf-component-manager $cm"
[ "$cm" = "'"$CM_EXPECTED"'" ] || { echo "::error::component manager $cm, expected '"$CM_EXPECTED"'"; exit 20; }
echo "== registry: ${IDF_COMPONENT_REGISTRY_URL:-default}"
echo "== manifest under test ('"$([[ $PRODUCT -eq 1 ]] && echo product_probe || echo main)"'/idf_component.yml)"
cat /work/spikes/01-resolver/'"$([[ $PRODUCT -eq 1 ]] && echo product_probe || echo main)"'/idf_component.yml
'

{
    echo "== run_resolver $PREFIX-$N: esp-sr $ESP_SR + human_face_detect $HFD, tree $SHA, image $IMAGE_DIGEST"
    echo "== started $(date -u +%Y-%m-%dT%H:%M:%SZ)"
} | tee "$LOG"

set +e
docker run --rm \
    --user 0:0 \
    --security-opt no-new-privileges \
    --volume "$SRC:/work" --workdir /work \
    --volume ma-idf-component-cache:/cache \
    --env IDF_COMPONENT_CACHE_PATH=/cache/components \
    --env GIT_CONFIG_COUNT=2 \
    --env GIT_CONFIG_KEY_0=safe.directory --env GIT_CONFIG_VALUE_0=/work \
    --env GIT_CONFIG_KEY_1=safe.directory --env GIT_CONFIG_VALUE_1='*' \
    "$IMAGE" bash -c "$PREAMBLE$INNER" 2>&1 9>&- | tee -a "$LOG"
rc=${PIPESTATUS[0]}
set -e
CHOWN_NEEDED=1
give_back

echo "== finished $(date -u +%Y-%m-%dT%H:%M:%SZ), container status $rc" | tee -a "$LOG"
echo "$rc" > "$OUT/$PREFIX-$N.exit"

if [[ $PRODUCT -eq 1 ]]; then
    lock="$SRC/dependencies.lock"
else
    lock="$SRC/spikes/01-resolver/dependencies.lock"
fi
if [[ -f "$lock" ]]; then
    cp "$lock" "$OUT/$PREFIX-$N.dependencies.lock"
    echo "lock saved: $OUT/$PREFIX-$N.dependencies.lock" | tee -a "$LOG"
else
    echo "no dependencies.lock was written" | tee -a "$LOG"
fi
exit "$rc"
