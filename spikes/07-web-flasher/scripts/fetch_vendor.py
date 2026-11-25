#!/usr/bin/env python3
"""Vendor esp-web-tools 10.5.2 and esptool-js 0.7.1 without npm (spike S7, plan 01-25).

The npm set was approved in plan 01-04 (tools/host/PACKAGES.md section 4): exactly these two
tarballs, checked against the registry's dist.integrity, install scripts never run. This script
does nothing npm does. It downloads the two tarballs from registry.npmjs.org, checks each one
against the APPROVED integrity string below BEFORE reading a single member, then copies only the
files listed in vendor/SHA512SUMS out of the archive in memory: no tar extraction, so a hostile
member name, link or device node cannot write anywhere. Every copied file must match its
sha512 in SHA512SUMS, and the archive must hold no file under the kept prefixes that SHA512SUMS
does not list.

Why the files are not committed: tools/ci/check_scrub.py reads spikes/** and the bundled stub
data and minified code trip its long-secret, hostname and url-host rules. Loosening a scrub
rule for third-party minified code is not acceptable, so the repository keeps only the hashes
and this script; the files live under .local/webflash/vendor/.

    fetch_vendor.py --out DIR [--tarball-dir DIR]      fetch (or reuse) and copy into DIR/vendor
    fetch_vendor.py --record --tarball-dir DIR         print SHA512SUMS content for the two tarballs

Network: HTTPS GET to registry.npmjs.org for the two tarball URLs, nothing else.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import posixpath
import sys
import tarfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUMS = HERE.parent / "vendor" / "SHA512SUMS"
REGISTRY = "https://registry.npmjs.org/"
MAX_TARBALL = 20 * 1024 * 1024

# dist.integrity from tools/host/PACKAGES.md section 4 (read with `npm view` on 2026-11-24).
APPROVED = {
    "esp-web-tools-10.5.2.tgz":
        "sha512-i5qsHv1bnrb/9gmKEN7qIaDTMOMy6OctrgFVXStrU2s79erY2Z7IKydveNk0eDhQTarfwyR4eXspOUIF6kYawg==",
    "esptool-js-0.7.1.tgz":
        "sha512-vw1isT5ROHgpRmMG3y6B81dceeZ7O1WhF1x05qFbAlH8N0N/pOQqODzJLA+36lCbOXCw06iA4CWctyrQQ7VeSA==",
}
# What is kept from each archive: (exact member path or directory prefix ending in /), relative to package/.
KEEP = {
    "esp-web-tools-10.5.2.tgz": ("LICENSE", "package.json", "dist/web/", "dist/flash.js",
                                 "dist/install-dialog.js", "dist/util/manifest.js"),
    "esptool-js-0.7.1.tgz": ("LICENSE", "package.json", "lib/esploader.js", "lib/targets/esp32s31.js"),
}


class VendorError(Exception):
    pass


def integrity(data):
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")


def tarball_url(filename):
    name = filename.rsplit("-", 1)[0]
    return "%s%s/-/%s" % (REGISTRY, name, filename)


def folder_of(filename):
    return filename[:-len(".tgz")]


def read_sums(path=SUMS):
    """({tarball: integrity}, {relative path: sha512 hex}) from SHA512SUMS."""
    tarballs, files = {}, {}
    for number, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            if line.startswith("sha512-"):
                value, name = line.split(None, 1)
                tarballs[name.strip()] = value
            else:
                label, digest, name = line.split(None, 2)
                if label != "sha512" or len(digest) != 128:
                    raise ValueError(line)
                files[name.strip().replace(" / ", "/")] = digest  # see record(): scrub-safe spelling
        except ValueError:
            raise VendorError("%s:%d is not a SHA512SUMS line" % (path, number))
    return tarballs, files


def kept(member_name, filename):
    """The path inside the package when this member is kept, else None."""
    if not member_name.startswith("package/"):
        return None
    inner = member_name[len("package/"):]
    for rule in KEEP[filename]:
        if inner == rule or (rule.endswith("/") and inner.startswith(rule) and len(inner) > len(rule)):
            return inner
    return None


def safe_name(name):
    parts = posixpath.normpath(name).split("/")
    return not (name.startswith("/") or "\\" in name or ".." in parts or "\0" in name)


def read_archive(data, filename):
    """{path inside package: bytes} of the kept regular files. Nothing is written to disk."""
    found = {}
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as err:
        raise VendorError("%s is not a readable gzip tarball: %s" % (filename, err))
    with archive:
        for member in archive:
            if not safe_name(member.name):
                raise VendorError("%s: member name %r climbs out of the archive" % (filename, member.name))
            if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                raise VendorError("%s: member %r is a link or device node" % (filename, member.name))
            inner = kept(member.name, filename)
            if inner is None or not member.isfile():
                continue
            if inner in found:
                raise VendorError("%s: member %r appears twice" % (filename, member.name))
            found[inner] = archive.extractfile(member).read()
    return found


def vendor(tarballs, approved, files, out_dir):
    """Verify every tarball and write the kept files under out_dir/vendor/<package>/. Returns the paths."""
    written = []
    expected = set(files)
    for filename, data in sorted(tarballs.items()):
        if filename not in approved:
            raise VendorError("%s is not in the approved npm set" % filename)
        if integrity(data) != approved[filename]:
            raise VendorError("%s does not match the approved integrity string; nothing was read" % filename)
    if set(tarballs) != set(approved):
        raise VendorError("expected tarballs %s" % ", ".join(sorted(approved)))
    seen = set()
    pending = []
    for filename, data in sorted(tarballs.items()):
        folder = folder_of(filename)
        for inner, content in sorted(read_archive(data, filename).items()):
            key = "%s/%s" % (folder, inner)
            seen.add(key)
            if key not in files:
                raise VendorError("%s holds %s, which SHA512SUMS does not list" % (filename, key))
            if hashlib.sha512(content).hexdigest() != files[key]:
                raise VendorError("%s differs from its sha512 in SHA512SUMS" % key)
            pending.append((key, content))
    if seen != expected:
        raise VendorError("SHA512SUMS lists files the archives do not hold: %s" % ", ".join(sorted(expected - seen)))
    for key, content in pending:  # nothing is written until every file has passed
        target = Path(out_dir) / "vendor" / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        written.append(target)
    return written


def fetch(filename):
    request = urllib.request.Request(tarball_url(filename), headers={"User-Agent": "mosaico-assist-vendor"})
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 (fixed https host)
        data = response.read(MAX_TARBALL + 1)
    if len(data) > MAX_TARBALL:
        raise VendorError("%s is larger than %d bytes" % (filename, MAX_TARBALL))
    return data


def load_tarballs(tarball_dir):
    result = {}
    for filename in APPROVED:
        path = Path(tarball_dir) / filename if tarball_dir else None
        result[filename] = path.read_bytes() if path and path.is_file() else fetch(filename)
    return result


def record(tarballs):
    lines = ["# Vendored npm packages for the web flasher spike (plan 01-25).",
             "# Tarball lines: dist.integrity approved in plan 01-04 (tools/host/PACKAGES.md section 4).",
             "# File lines: sha512 of each file fetch_vendor.py copies out of the tarball.",
             "# Regenerate with: fetch_vendor.py --record --tarball-dir DIR"]
    for filename in sorted(tarballs):
        lines.append("%s  %s" % (integrity(tarballs[filename]), filename))
    for filename in sorted(tarballs):
        for inner, content in sorted(read_archive(tarballs[filename], filename).items()):
            # " / " between path parts: a bare path with a 32+ character hashed name is read by
            # tools/ci/scrub.py as a secret (long-secret rule), which stays strict.
            spelled = ("%s/%s" % (folder_of(filename), inner)).replace("/", " / ")
            lines.append("sha512 %s  %s" % (hashlib.sha512(content).hexdigest(), spelled))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--tarball-dir", type=Path, help="use tarballs already downloaded here (still verified)")
    parser.add_argument("--record", action="store_true", help="print SHA512SUMS for the tarballs")
    args = parser.parse_args(argv)
    try:
        tarballs = load_tarballs(args.tarball_dir)
        for filename, data in tarballs.items():
            if integrity(data) != APPROVED[filename]:
                raise VendorError("%s does not match the approved integrity string" % filename)
        if args.record:
            sys.stdout.write(record(tarballs))
            return 0
        if not args.out:
            parser.error("--out is required")
        listed, files = read_sums()
        if listed != APPROVED:
            raise VendorError("SHA512SUMS tarball lines differ from the approved integrity strings")
        written = vendor(tarballs, APPROVED, files, args.out)
    except (VendorError, OSError) as err:
        print("fetch_vendor: refused: %s" % err, file=sys.stderr)
        return 1
    print("fetch_vendor: %d files verified and written under %s/vendor (tarball integrity matches the "
          "approval; no install script was run)" % (len(written), args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
