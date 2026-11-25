#!/usr/bin/env bash
# One real `idf.py set-target esp32s31` + `idf.py reconfigure` of a named esp-sr /
# human_face_detect pair, inside the digest-pinned espressif/idf container (spike
# 01-resolver, FND-04). Nothing here is part of the product build (D-12).
#
#   spikes/01-resolver/run_resolver.sh N [--esp-sr X.Y.Z] [--hfd X.Y.Z]
#
#   N           run number; output is $LOCAL/resolver/solver-N.log and solver-N.dependencies.lock
#   --esp-sr    esp-sr version for this run (default 2.6.1, the version in the committed manifest)
#   --hfd       human_face_detect version for this run (default 0.5.2)
#
# Same rules as tools/host/docker_build.sh: a clone of HEAD (uncommitted changes are NOT in
# the run), the image by digest from UPSTREAM.md, one build at a time (flock on
# $LOCAL/build.lock), only the clone mounted, no device, root inside and a chown back at the
# end. The component manager already in the image is the locked version; the script records
# the version and refuses to run on a different one. No package is installed: the run needs
# only the registry (component downloads).
#
# Exit: 0 reconfigure exit 0; 2 usage; 20 wrong IDF commit or component manager; 21 build
# lock held; 23 work directory exists; 24 clone problem; otherwise the container status
# (the reconfigure exit status). The solver log is saved in every case.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
fail() { local c="$1"; shift; echo "::error::run_resolver: $*" >&2; exit "$c"; }
usage() { sed -n '2,20p' "${BASH_SOURCE[0]}" >&2; exit 2; }

[[ $# -ge 1 ]] || usage
N="$1"; shift
ESP_SR="2.6.1"; HFD="0.5.2"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --esp-sr) [[ $# -ge 2 ]] || usage; ESP_SR="$2"; shift 2 ;;
        --hfd) [[ $# -ge 2 ]] || usage; HFD="$2"; shift 2 ;;
        *) usage ;;
    esac
done
[[ "$N" =~ ^[0-9a-z]+$ ]] || fail 2 "N must match [0-9a-z]+: $N"
[[ "$ESP_SR" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail 2 "--esp-sr must be X.Y.Z: $ESP_SR"
[[ "$HFD" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail 2 "--hfd must be X.Y.Z: $HFD"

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

LOG="$OUT/solver-$N.log"
LABEL="resolver-solver-$N"
SRC="$LOCAL/build/$LABEL/src"
[[ ! -e "$LOCAL/build/$LABEL" && ! -e "$LOG" ]] || fail 23 "$LABEL or $LOG exists; use another N"

exec 9> "$LOCAL/build.lock"
flock -n 9 || fail 21 "another build holds $LOCAL/build.lock"

mkdir -p -m 700 "$LOCAL/build/$LABEL"
git clone --quiet --no-local --no-checkout "$(dirname "$common")" "$SRC" || fail 24 "git clone failed"
git -C "$SRC" checkout --quiet --detach "$SHA" || fail 24 "cannot check out $SHA"
git -C "$SRC" remote remove origin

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

# --- the pair under test: rewrite exactly the two version lines, then check them -------------
MANIFEST="$SRC/spikes/01-resolver/main/idf_component.yml"
sed -i \
    -e "s|^  espressif/esp-sr: \".*\"\$|  espressif/esp-sr: \"$ESP_SR\"|" \
    -e "s|^  espressif/human_face_detect: \".*\"\$|  espressif/human_face_detect: \"$HFD\"|" "$MANIFEST"
grep -qx "  espressif/esp-sr: \"$ESP_SR\"" "$MANIFEST" && grep -qx "  espressif/human_face_detect: \"$HFD\"" "$MANIFEST" \
    || fail 2 "manifest rewrite did not produce the requested pair in $MANIFEST"

SCRIPT='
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
echo "== manifest under test (main/idf_component.yml)"
cat /work/spikes/01-resolver/main/idf_component.yml
cd /work/spikes/01-resolver
echo "== idf.py set-target esp32s31"
idf.py set-target esp32s31; echo "RESOLVER_EXIT set-target=$?"
echo "== idf.py reconfigure"
idf.py reconfigure; rc=$?
echo "RESOLVER_EXIT reconfigure=$rc"
exit $rc'

echo "== run_resolver solver-$N: esp-sr $ESP_SR + human_face_detect $HFD, tree $SHA, image $IMAGE_DIGEST" | tee "$LOG"
echo "== started $(date -u +%Y-%m-%dT%H:%M:%SZ)" | tee -a "$LOG"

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
    "$IMAGE" bash -c "$SCRIPT" 2>&1 9>&- | tee -a "$LOG"
rc=${PIPESTATUS[0]}
set -e
give_back

echo "== finished $(date -u +%Y-%m-%dT%H:%M:%SZ), container status $rc" | tee -a "$LOG"
echo "$rc" > "$OUT/solver-$N.exit"

lock="$SRC/spikes/01-resolver/dependencies.lock"
if [[ -f "$lock" ]]; then
    cp "$lock" "$OUT/solver-$N.dependencies.lock"
    echo "lock written by the run: solver-$N.dependencies.lock" | tee -a "$LOG"
else
    echo "no dependencies.lock was written" | tee -a "$LOG"
fi
exit "$rc"
