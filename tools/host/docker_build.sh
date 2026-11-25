#!/usr/bin/env bash
# Build from a fresh clone inside the digest-pinned ESP-IDF container, one build at a time.
#
# Why each part exists (all from the phase research):
#   - A fresh clone, not the working tree: the build sees only committed files, so a
#     build means "what is in git", and two clones can be compared for reproducibility.
#   - The image by digest, not by tag: espressif/idf:release-v6.2 can move. The IDF
#     commit inside is asserted by tools/ci/build_inside.sh (exit 20 on a mismatch).
#   - One build at a time (flock on .local/build.lock, exit 21 when held): two builds
#     rewrite managed_components/ and components/gen_bmgr_codes/ over each other.
#   - Root inside, caller's uid at the end: the container's IDF tree is presumed
#     root-owned and the SPI2 patch is applied by `git apply` into it, so the build must
#     run as root; a trap hands every file back to the caller afterwards.
#   - Least access: only the cloned source directory is mounted, no device, no host home
#     directory, no extra privileges.
#
#   tools/host/docker_build.sh LABEL [--ref REF] [--profile FILE] [--project DIR]
#                              [--replace] [--prepare-only] [-- extra idf.py args]
#
#   LABEL           names .local/build/LABEL/ (src/ holds the clone) and .local/build/LABEL.log
#   --ref REF       commit-ish to build (default HEAD of the checkout this script is in).
#                   Uncommitted changes are NOT part of the build.
#   --profile FILE  passes -DESP_MOSAICO_BUILD_PROFILE=FILE (relative to the tree root,
#                   the hook CMakeLists.txt offers)
#   --project DIR   build the standalone spike project DIR (relative to the tree root)
#                   instead of the product; artifacts are copied to .local/build/LABEL/
#   --replace       delete an existing .local/build/LABEL first (otherwise exit 23)
#   --prepare-only  clone and initialise submodules, then stop before docker (for tests
#                   and for looking at the tree)
#   -- ARGS         extra idf.py global options, for example -DFOO=bar
#
# .local/ is MA_LOCAL_DIR when set, otherwise the parent of
# `git rev-parse --path-format=absolute --git-common-dir`, plus /.local (the same rule as
# tools/common/local_paths.py, written out here so that this script stands alone).
#
# Exit: 0 built; 2 usage; 21 another build holds the lock; 23 LABEL exists; 24 clone,
# ref or submodule problem; otherwise the container's status (20 wrong IDF commit,
# 22 build directory not empty, 25 tree not at /work (cannot happen here: the clone is
# mounted at /work), anything else is a failed build step).
set -euo pipefail

IMAGE_REPO="espressif/idf"
IMAGE_DIGEST="sha256:0e714292d8b4e6e75cb42e25461716221448858e125d96dbfea09732964c412d"
IMAGE="$IMAGE_REPO@$IMAGE_DIGEST"
BUILD_DIR="build-ci"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

usage() {
    cat >&2 <<'USAGE'
usage: docker_build.sh LABEL [--ref REF] [--profile FILE] [--project DIR]
                       [--replace] [--prepare-only] [-- extra idf.py args]
USAGE
    exit 2
}
fail() {
    local code="$1"
    shift
    echo "::error::docker_build: $*" >&2
    exit "$code"
}

[[ $# -ge 1 ]] || usage
LABEL="$1"
shift
REF="HEAD"
PROFILE=""
PROJECT=""
REPLACE=0
PREPARE_ONLY=0
EXTRA=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --ref) [[ $# -ge 2 ]] || usage; REF="$2"; shift 2 ;;
        --profile) [[ $# -ge 2 ]] || usage; PROFILE="$2"; shift 2 ;;
        --project) [[ $# -ge 2 ]] || usage; PROJECT="$2"; shift 2 ;;
        --replace) REPLACE=1; shift ;;
        --prepare-only) PREPARE_ONLY=1; shift ;;
        --) shift; EXTRA=("$@"); break ;;
        *) echo "docker_build: unknown argument: $1" >&2; usage ;;
    esac
done
if [[ ! "$LABEL" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
    fail 2 "LABEL must match [A-Za-z0-9][A-Za-z0-9._-]*: '$LABEL'"
fi
for pair in "--profile:$PROFILE" "--project:$PROJECT"; do
    value="${pair#*:}"
    case "$value" in
        /* | *..*) fail 2 "${pair%%:*} must be a path inside the repository (relative, no '..'): $value" ;;
    esac
done

# --- where .local/ is, then the lock: nothing else happens before the lock is held -------
if [[ -n "${MA_LOCAL_DIR:-}" ]]; then
    [[ "$MA_LOCAL_DIR" == /* ]] || fail 2 "MA_LOCAL_DIR must be an absolute path: $MA_LOCAL_DIR"
    LOCAL="$MA_LOCAL_DIR"
else
    common="$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)" \
        || fail 2 "not inside a git checkout"
    LOCAL="$(dirname "$common")/.local"
fi
mkdir -p -m 700 "$LOCAL"
exec 9> "$LOCAL/build.lock"
if ! flock -n 9; then
    fail 21 "another build holds $LOCAL/build.lock. Two builds rewrite managed_components/ over each other; wait for it to finish."
fi

LABEL_DIR="$LOCAL/build/$LABEL"
SRC="$LABEL_DIR/src"
LOG="$LOCAL/build/$LABEL.log"
mkdir -p -m 700 "$LOCAL/build"

if [[ -e "$LABEL_DIR" ]]; then
    if [[ $REPLACE -ne 1 ]]; then
        fail 23 "$LABEL_DIR already exists. Use another LABEL or --replace."
    fi
    # LABEL is validated above, so this can only be a direct child of $LOCAL/build.
    rm -rf -- "${LOCAL:?}/build/${LABEL:?}"
fi

# The container wrote the clone as root: always hand it back to the caller, also after a
# failure or Ctrl-C (it runs from an EXIT trap).
CHOWN_NEEDED=0
give_back() {
    if [[ $CHOWN_NEEDED -eq 1 ]]; then
        CHOWN_NEEDED=0
        docker run --rm --user 0:0 --entrypoint chown -v "$SRC:/work" "$IMAGE" \
            -R "$(id -u):$(id -g)" /work 9>&- \
            || echo "::warning::docker_build: could not give $SRC back to $(id -un); run: sudo chown -R $(id -u):$(id -g) $SRC" >&2
    fi
}

run_build() {
    local main sha name path subgit docker_rc=0

    main="$(dirname "$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)")"
    sha="$(git -C "$ROOT" rev-parse --verify --quiet "${REF}^{commit}")" \
        || fail 24 "cannot resolve --ref $REF to a commit"
    if [[ -n "$(git -C "$ROOT" status --porcelain --untracked-files=no)" ]]; then
        echo "docker_build: note: the working tree has uncommitted changes; they are NOT in this build (building $sha)"
    fi

    echo "==> Clone $main at $sha into $SRC"
    mkdir -p -m 700 "$LABEL_DIR"
    git clone --quiet --no-local --no-checkout "$main" "$SRC" || fail 24 "git clone failed"
    if ! git -C "$SRC" checkout --quiet --detach "$sha" 2> /dev/null; then
        git -C "$SRC" fetch --quiet --no-tags "$main" "$sha" || fail 24 "commit $sha is not available from $main"
        git -C "$SRC" checkout --quiet --detach "$sha" || fail 24 "cannot check out $sha"
    fi
    # The clone must not be able to push to, or fetch from, the working repository.
    git -C "$SRC" remote remove origin

    echo "==> Submodules (from the local copies in $main, no network)"
    while read -r key path; do
        name="${key#submodule.}"
        name="${name%.path}"
        if ! subgit="$(git -C "$main/$path" rev-parse --absolute-git-dir 2> /dev/null)"; then
            fail 24 "submodule $path is not initialised in $main; run 'git submodule update --init --recursive' there first"
        fi
        # init registers the submodule in the clone's config (so `submodule status` can
        # see it); the -c below makes this one update read the local copy, not the network.
        git -C "$SRC" submodule init -- "$path" > /dev/null
        git -C "$SRC" -c protocol.file.allow=always -c "submodule.$name.url=$subgit" \
            submodule update --init --recursive --dissociate --reference "$subgit" -- "$path" \
            || fail 24 "submodule $path is not available at the commit this ref pins; update the submodule in $main first"
    done < <(git -C "$SRC" config --file .gitmodules --get-regexp '\.path$')
    # Every gitlink must now match its recorded commit: no silent drift.
    if git -C "$SRC" submodule status --recursive | grep -q '^[-+U]'; then
        fail 24 "a submodule is missing or not at its recorded commit: $(git -C "$SRC" submodule status --recursive | grep '^[-+U]' | tr '\n' ';')"
    fi

    if [[ -n "$PROFILE" && ! -f "$SRC/$PROFILE" ]]; then
        fail 24 "--profile $PROFILE does not exist at $sha"
    fi
    if [[ -n "$PROJECT" && ! -f "$SRC/$PROJECT/CMakeLists.txt" ]]; then
        fail 24 "--project $PROJECT has no CMakeLists.txt at $sha"
    fi

    if [[ $PREPARE_ONLY -eq 1 ]]; then
        echo "docker_build: prepared $SRC at $sha (--prepare-only, no docker run)"
        return 0
    fi

    command -v docker > /dev/null || fail 2 "docker is not installed"
    docker info > /dev/null 2>&1 || fail 2 "docker does not answer (docker info failed)"

    # give_back (above run_build) hands the files back, also after a failure or Ctrl-C.
    trap give_back EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM

    inner=(bash tools/ci/build_inside.sh "$BUILD_DIR")
    [[ -z "$PROJECT" ]] || inner+=("$PROJECT")
    idf_args=("${EXTRA[@]}")
    [[ -z "$PROFILE" ]] || idf_args+=("-DESP_MOSAICO_BUILD_PROFILE=$PROFILE")
    if [[ ${#idf_args[@]} -gt 0 ]]; then
        inner+=(-- "${idf_args[@]}")
    fi

    echo "==> docker run $IMAGE"
    CHOWN_NEEDED=1
    docker run --rm \
        --user 0:0 \
        --security-opt no-new-privileges \
        --volume "$SRC:/work" --workdir /work \
        --volume ma-idf-component-cache:/cache \
        --env IDF_COMPONENT_CACHE_PATH=/cache/components \
        --env MA_IMAGE_DIGEST="$IMAGE_DIGEST" \
        --env GIT_CONFIG_COUNT=2 \
        --env GIT_CONFIG_KEY_0=safe.directory --env GIT_CONFIG_VALUE_0=/work \
        --env GIT_CONFIG_KEY_1=safe.directory --env GIT_CONFIG_VALUE_1='*' \
        "$IMAGE" "${inner[@]}" 9>&- || docker_rc=$?

    give_back
    if [[ $docker_rc -ne 0 ]]; then
        fail "$docker_rc" "the container build failed with status $docker_rc (20 = wrong IDF commit, 22 = build directory not empty)"
    fi

    echo "==> Collect results into $LABEL_DIR"
    for f in build.log build-manifest.json flasher_args.json iris-isolation.json; do
        [[ -f "$SRC/$BUILD_DIR/$f" ]] && cp "$SRC/$BUILD_DIR/$f" "$LABEL_DIR/"
    done
    if [[ -d "$SRC/$BUILD_DIR/artifacts" ]]; then
        cp -r "$SRC/$BUILD_DIR/artifacts/." "$LABEL_DIR/"
    fi
    echo "docker_build: OK ($LABEL at $sha; build directory $SRC/$BUILD_DIR)"
}

# Keep a log of everything, unless the caller already redirected stdout to that very file.
if [[ -e "$LOG" && "$(stat -L -c %d:%i /proc/self/fd/1 2> /dev/null)" == "$(stat -c %d:%i "$LOG")" ]]; then
    run_build
else
    set +e
    run_build 2>&1 | tee "$LOG"
    rc=${PIPESTATUS[0]}
    set -e
    exit "$rc"
fi
