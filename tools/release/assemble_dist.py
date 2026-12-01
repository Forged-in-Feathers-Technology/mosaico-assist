#!/usr/bin/env python3
"""Turn one pinned build into exactly what a release attaches (SAFE-05, REL-02, D-09, D-10).

    assemble_dist.py --build-dir DIR --tag vX.Y.Z[-rc.N] --out DIR [--force]

DIR is a build-ci directory (it holds flasher_args.json, build-manifest.json and
Mosaico-Claw-system-update.irisfw). The tag is the only source of the version; the build must
agree with it in three places or nothing is written:

    tag version  ==  build-manifest.json project_version  ==  the .irisfw manifest `release`

(a build made with -DPROJECT_VER=<version>, see tools/cmake/profiles/release.cmake).

The output directory holds exactly eight files, nothing else:

    mosaico-assist-<version>.irisfw   the System Update bundle (Iris route)
    Mosaico-Claw.bin ui_apps.bin system.bin
                                      the three flasher parts (offsets 0x210000, 0x9e0000,
                                      0xd00000 of flasher_args.json; never the bootloader,
                                      partition table or otadata)
    flasher_args.json build-manifest.json
                                      the build records
    manifest-update.json              the ESP Web Tools update manifest, parts at
                                      firmware/v<version>/<name>, judged by
                                      tools/board/policy.check_web_manifest before it is written
    SHA256SUMS                        `<hex>  <name>` for the seven other files, sorted by name

The finished directory is scanned by tools/ci/check_release_strings.py; if the scan fails the
directory is removed, so no unscanned dist is left to attach. Reruns are byte-identical (sorted
keys, sorted sums, copies) so --force can regenerate without changing SHA256SUMS. Without
--force a non-empty --out is refused.

Environment MA_RELEASE_STRINGS_ENGINE (gnu|python): TEST-ONLY. It is forwarded to the scanner
as --engine so unit tests can run where GNU strings is absent. The release workflow must never
set it (plan 05-10 tests that); unset means GNU strings.

Prints the version, file names and sizes only. Exit codes: 0 written and scanned; 1 refused
(version mismatch, missing part, policy refusal, scan finding, non-empty --out); 2 an input
cannot be read; 64 bad command line. Standard library plus tools/board/policy.py.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(REPO_ROOT / "tools" / "board"))

import policy  # noqa: E402
from policy import Refusal  # noqa: E402

EXIT_OK, EXIT_REFUSED, EXIT_INPUT, EXIT_USAGE = 0, 1, 2, 64

TAG_RE = re.compile(r"^v([0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?)$")
IRISFW_NAME = "Mosaico-Claw-system-update.irisfw"
PARTS_DIR = "firmware"
MANIFEST_NAME = "mosaico-assist update"
# offset -> (region, name the part must have in the dist)
PARTS = {
    0x210000: ("main_app", "Mosaico-Claw.bin"),
    0x9E0000: ("ui_apps", "ui_apps.bin"),
    0xD00000: ("system", "system.bin"),
}
SCANNER = REPO_ROOT / "tools" / "ci" / "check_release_strings.py"


class InputError(Exception):
    """An input cannot be read (exit 2)."""


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    try:
        return policy.loads_strict(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, Refusal) as err:
        raise InputError("cannot read %s (%s)" % (path, err.__class__.__name__))


def irisfw_release(path):
    try:
        with zipfile.ZipFile(path) as archive:
            data = archive.read("manifest.json")
    except (OSError, KeyError, zipfile.BadZipFile, RuntimeError) as err:
        raise InputError("cannot read manifest.json inside %s (%s)" % (path, err.__class__.__name__))
    try:
        manifest = json.loads(data.decode("utf-8"))
    except ValueError:
        raise InputError("%s: manifest.json is not JSON" % path)
    release = manifest.get("release") if isinstance(manifest, dict) else None
    if not isinstance(release, str) or not release:
        raise Refusal("the .irisfw manifest has no release")
    return release


def find_irisfw(build_dir, build_record):
    entry = build_record.get("irisfw")
    name = entry.get("file") if isinstance(entry, dict) else None
    candidates = [name] if isinstance(name, str) and name == Path(name).name else []
    candidates.append(IRISFW_NAME)
    for candidate in candidates:
        path = build_dir / candidate
        if path.is_file() and not path.is_symlink():
            return path, entry if isinstance(entry, dict) else None
    raise Refusal("no .irisfw in %s (looked for %s)" % (build_dir, " and ".join(candidates)))


def check_versions(tag_version, project_version, release):
    """Refuse unless all three agree; the message names which pair differs."""
    problems = []
    if project_version != tag_version:
        problems.append("tag %s != build-manifest.json project_version %s" % (tag_version, project_version))
    if release != tag_version:
        problems.append("tag %s != .irisfw manifest release %s" % (tag_version, release))
    if problems:
        raise Refusal("version mismatch: " + "; ".join(problems))


def select_parts(flasher_args, build_dir):
    """[(offset, source Path, dist name)] for the three flasher parts. Raises Refusal."""
    flash_files = flasher_args.get("flash_files") if isinstance(flasher_args, dict) else None
    if not isinstance(flash_files, dict):
        raise Refusal("flasher_args.json has no flash_files")
    by_offset = {}
    for offset_text, path in flash_files.items():
        try:
            by_offset[int(offset_text, 0)] = path
        except (TypeError, ValueError):
            raise Refusal("flasher_args.json offset %r is not a number" % (offset_text,))
    chosen = []
    for offset in sorted(PARTS):
        region, name = PARTS[offset]
        path = by_offset.get(offset)
        if not isinstance(path, str) or not path:
            raise Refusal("flasher_args.json has no part at 0x%x (%s)" % (offset, region))
        if Path(path).name != name:
            raise Refusal("the part at 0x%x (%s) is named %s, not %s" % (offset, region, Path(path).name, name))
        source = build_dir / path
        if not source.is_file() or source.is_symlink() or ".." in Path(path).parts:
            raise Refusal("part %s for %s is not a regular file under the build directory" % (path, region))
        chosen.append((offset, source, name))
    return chosen


def check_against_record(build_record, parts, irisfw_path, irisfw_entry):
    """The build's own record of each file's sha256 must still match what is about to be shipped."""
    recorded = {Path(v["file"]).name: v["sha256"]
                for v in (build_record.get("flash_files") or {}).values()
                if isinstance(v, dict) and "file" in v and "sha256" in v}
    for _offset, source, name in parts:
        expected = recorded.get(name)
        if expected is not None and expected != sha256_file(source):
            raise Refusal("%s does not match the sha256 recorded in build-manifest.json" % name)
    if irisfw_entry and irisfw_entry.get("sha256") and irisfw_entry["sha256"] != sha256_file(irisfw_path):
        raise Refusal("the .irisfw does not match the sha256 recorded in build-manifest.json")


def build_update_manifest(version, parts):
    return {
        "name": MANIFEST_NAME,
        "version": version,
        # true is the SAFE value: absent makes ESP Web Tools erase a new install without asking
        # (spikes/07-web-flasher/scripts/make_manifest.py). Never an erase key.
        "new_install_prompt_erase": True,
        "new_install_improv_wait_time": 0,
        "builds": [{
            "chipFamily": policy.CHIP_NAME,
            "parts": [{"path": "%s/v%s/%s" % (PARTS_DIR, version, name), "offset": offset}
                      for offset, _source, name in parts],
        }],
    }


def prepare_out(out, build_dir, force):
    out = Path(out)
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise Refusal("--out %s is not a plain directory" % out)
    if out.is_dir() and any(out.iterdir()):
        if not force:
            raise Refusal("--out %s is not empty (use --force to replace it)" % out)
        resolved, build = out.resolve(), build_dir.resolve()
        if resolved == Path(resolved.anchor) or resolved == build or resolved in build.parents \
                or resolved == REPO_ROOT or resolved in REPO_ROOT.parents:
            raise Refusal("--force will not delete %s" % out)
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    return out


def write_sums(out):
    lines = ["%s  %s\n" % (sha256_file(p), p.name) for p in sorted(out.iterdir(), key=lambda p: p.name)
             if p.name != "SHA256SUMS"]
    (out / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")


def run_scanner(out):
    command = [sys.executable, str(SCANNER), str(out)]
    engine = os.environ.get("MA_RELEASE_STRINGS_ENGINE")
    if engine:
        command += ["--engine", engine]
    return subprocess.run(command, check=False).returncode


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--build-dir", required=True, type=Path)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--force", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit as err:
        return EXIT_USAGE if err.code not in (0, None) else EXIT_OK
    match = TAG_RE.match(args.tag)
    if not match:
        print("assemble_dist: usage: the tag %r is not vX.Y.Z or vX.Y.Z-rc.N" % args.tag, file=sys.stderr)
        return EXIT_USAGE
    version = match.group(1)
    engine = os.environ.get("MA_RELEASE_STRINGS_ENGINE")
    if engine not in (None, "", "gnu", "python"):
        print("assemble_dist: usage: MA_RELEASE_STRINGS_ENGINE must be gnu or python", file=sys.stderr)
        return EXIT_USAGE

    build_dir = args.build_dir
    out = None
    try:
        flasher_args = read_json(build_dir / "flasher_args.json")
        build_record = read_json(build_dir / "build-manifest.json")
        irisfw_path, irisfw_entry = find_irisfw(build_dir, build_record)
        check_versions(version, build_record.get("project_version"), irisfw_release(irisfw_path))
        parts = select_parts(flasher_args, build_dir)
        check_against_record(build_record, parts, irisfw_path, irisfw_entry)

        manifest = build_update_manifest(version, parts)
        sizes = {"%s/v%s/%s" % (PARTS_DIR, version, name): source.stat().st_size for _o, source, name in parts}
        policy.check_web_manifest(manifest, flasher_args, sizes, policy.load_layout())

        out = prepare_out(args.out, build_dir, args.force)
        for _offset, source, name in parts:
            shutil.copyfile(source, out / name)
        shutil.copyfile(build_dir / "flasher_args.json", out / "flasher_args.json")
        shutil.copyfile(build_dir / "build-manifest.json", out / "build-manifest.json")
        shutil.copyfile(irisfw_path, out / ("mosaico-assist-%s.irisfw" % version))
        (out / "manifest-update.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        write_sums(out)
        scan_status = run_scanner(out)
        if scan_status != 0:
            shutil.rmtree(out, ignore_errors=True)
            print("assemble_dist: refused: the strings scan did not pass (check_release_strings exit %d); "
                  "the dist was removed" % scan_status, file=sys.stderr)
            return EXIT_REFUSED
    except InputError as err:
        print("assemble_dist: cannot read an input: %s" % err, file=sys.stderr)
        return EXIT_INPUT
    except Refusal as err:
        if out is not None:
            shutil.rmtree(out, ignore_errors=True)
        print("assemble_dist: refused: %s" % err, file=sys.stderr)
        return EXIT_REFUSED
    except OSError as err:
        if out is not None:
            shutil.rmtree(out, ignore_errors=True)
        print("assemble_dist: cannot read an input or write the dist (%s)" % err.__class__.__name__,
              file=sys.stderr)
        return EXIT_INPUT

    print("assemble_dist: version %s -> %s" % (version, args.out))
    for path in sorted(Path(args.out).iterdir(), key=lambda p: p.name):
        print("  %-40s %9d bytes" % (path.name, path.stat().st_size))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
