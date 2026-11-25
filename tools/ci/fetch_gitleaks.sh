#!/usr/bin/env bash
# Download gitleaks as a checksum-verified binary (never the gitleaks-action, which needs a
# licence key for organisations: Pitfall 10) and put it at DEST/gitleaks.
#
#   tools/ci/fetch_gitleaks.sh DEST
#
# The tarball must match BOTH the release's own checksums file and the digest pinned below.
# The first check catches a corrupted or truncated download. The second one is the real
# protection: a checksums file served from the same place as the tarball proves nothing
# against a replaced release, a digest committed here does. Only the member `gitleaks` is
# extracted; the tarball's other files are never written. A mismatch exits 1 and leaves
# nothing at DEST.
#
# GITLEAKS_BASE_URL overrides the release download URL prefix. It exists for the tests
# (a file:// directory); the pinned digest still applies, so it cannot be used to install
# anything other than the pinned release.
set -euo pipefail

VERSION="8.30.1"
ARCHIVE="gitleaks_${VERSION}_linux_x64.tar.gz"
PINNED_SHA256="551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
BASE_URL="${GITLEAKS_BASE_URL:-https://github.com/gitleaks/gitleaks/releases/download/v${VERSION}}"

fail() {
    echo "::error::fetch_gitleaks: $*" >&2
    exit 1
}

[[ $# -eq 1 && -n "$1" ]] || { echo "usage: $0 DEST" >&2; exit 2; }
DEST="$1"
case "$DEST" in
    *..*) fail "DEST must not contain '..': $DEST" ;;
esac

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

curl --proto '=https,file' -sSfL -o "$WORK/$ARCHIVE" "$BASE_URL/$ARCHIVE" \
    || fail "could not download $ARCHIVE from $BASE_URL"
curl --proto '=https,file' -sSfL -o "$WORK/checksums.txt" "$BASE_URL/gitleaks_${VERSION}_checksums.txt" \
    || fail "could not download the checksums file from $BASE_URL"

actual="$(sha256sum "$WORK/$ARCHIVE" | cut -d' ' -f1)"
listed="$(awk -v f="$ARCHIVE" '$2 == f { print $1 }' "$WORK/checksums.txt")"
[[ -n "$listed" ]] || fail "the checksums file has no entry for $ARCHIVE"
[[ "$actual" == "$listed" ]] \
    || fail "sha256 of $ARCHIVE is $actual but the release checksums file says $listed; refusing"
[[ "$actual" == "$PINNED_SHA256" ]] \
    || fail "sha256 of $ARCHIVE is $actual, not the digest pinned in this script ($PINNED_SHA256); refusing"

mkdir "$WORK/x"
tar -xzf "$WORK/$ARCHIVE" --no-same-owner -C "$WORK/x" gitleaks \
    || fail "the archive has no member named gitleaks"
[[ -f "$WORK/x/gitleaks" && ! -L "$WORK/x/gitleaks" ]] || fail "gitleaks in the archive is not a regular file"

mkdir -p "$DEST"
install -m 0755 "$WORK/x/gitleaks" "$DEST/gitleaks"
reported="$("$DEST/gitleaks" version 2>&1 | tail -n 1)"
[[ "$reported" == "$VERSION" ]] || { rm -f "$DEST/gitleaks"; fail "the binary reports version '$reported', expected $VERSION"; }
echo "gitleaks $VERSION installed at $DEST/gitleaks (sha256 of the archive verified twice)"
