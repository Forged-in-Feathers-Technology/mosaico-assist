#!/usr/bin/env python3
"""Build the ESP Web Tools UPDATE manifest for the ESP-Mosaico (spike S7, decision D-15).

The manifest can write exactly three things: main_app, ui_apps and system, taken from the
flasher_args.json of a real build. It never carries the bootloader, the partition table or
otadata (they are in flasher_args.json, so they are dropped on purpose and listed on the
screen), never vibe_mode, nvs or any gap, and it never erases.

The erase rule, read from the vendored esp-web-tools 10.5.2 source (dist/install-dialog.js
and dist/flash.js, see README.md), is the opposite of what the plan text first assumed:

    new_install_prompt_erase ABSENT  -> a device without Improv gets _startInstall(true):
                                        flash.js runs esploader.eraseFlash(), a whole-chip
                                        erase, with no question asked.
    new_install_prompt_erase TRUE    -> an "Erase device" checkbox (starts unticked) is shown.

So the key is written as true. new_install_improv_wait_time is 0, which makes the dialog skip
the Improv probe (_client = null), and with no Improv answer the dashboard cannot offer the
second erase button ("Erase User Data", shown only when the device reports the same firmware
name and version). Every manifest is judged by policy.check_web_manifest before it is written.

    make_manifest.py --flasher-args FILE --build-dir DIR --out FILE [--stage-dir DIR]
                     [--version TEXT]

--build-dir is the directory flasher_args.json was written for (the file names in it are
relative to it). --stage-dir receives the parts, the manifest, the page and the guard so a
local server can serve them; it lives under .local/ and no binary is ever tracked.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPIKE = HERE.parent
REPO_ROOT = HERE.parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools" / "board"))

import policy  # noqa: E402
from policy import Refusal  # noqa: E402

PARTS_DIR = "firmware"
# The only regions this manifest may write, in the order they are written. Each part must
# start exactly at its region: the app is booted from the start of ota_0, a part that begins
# later is a wrong offset, not a smaller write.
WRITABLE = ("main_app", "ui_apps", "system")
# Regions that flasher_args.json also lists and that this manifest deliberately leaves out.
DROPPED = ("bootloader", "partition_table", "otadata")
MANIFEST_NAME = "mosaico-assist update"


def _offsets(flasher_args):
    flash_files = flasher_args.get("flash_files") if isinstance(flasher_args, dict) else None
    if not isinstance(flash_files, dict) or not flash_files:
        raise Refusal("flasher_args.json has no flash_files")
    result = {}
    for offset_text, path in flash_files.items():
        try:
            offset = int(offset_text, 0)
        except (TypeError, ValueError):
            raise Refusal("flasher_args.json offset %r is not a number" % (offset_text,))
        if offset in result or not isinstance(path, str) or not path:
            raise Refusal("flasher_args.json lists offset 0x%x twice or without a file" % offset)
        result[offset] = path
    return result


def select_parts(flasher_args, layout=None):
    """Return ([(offset, path_in_build, region)], [dropped region names]).

    Raises Refusal for a part in any region that is neither writable here nor one of the
    three the manifest deliberately leaves out (vibe_mode, sysmeta, nvs, a gap, offset 0 ...),
    for a writable part that does not start at its region, and for a missing writable part.
    """
    layout = layout or policy.load_layout()
    chosen = {}
    dropped = []
    for offset, path in sorted(_offsets(flasher_args).items()):
        names = [r.name for r in layout.regions if r.start <= offset < r.end]
        name = names[0] if names else None
        if name in DROPPED:
            dropped.append(name)
            continue
        if name not in WRITABLE:
            raise Refusal("part %s at 0x%x is in %s, which this manifest never writes"
                          % (path, offset, name or "no partition"))
        region = layout.region(name)
        if offset != region.start:
            raise Refusal("part %s is at 0x%x but %s starts at 0x%x" % (path, offset, name, region.start))
        if name in chosen:
            raise Refusal("two parts for %s" % name)
        chosen[name] = (offset, path, name)
    missing = [name for name in WRITABLE if name not in chosen]
    if missing:
        raise Refusal("flasher_args.json has no part for %s" % ", ".join(missing))
    return [chosen[name] for name in WRITABLE], dropped


def find_version(build_dir, explicit=None):
    """(version, build-manifest.json or None): --version, else project_version of the build's record."""
    if explicit:
        return explicit, None
    here = Path(build_dir).resolve()
    for folder in (here, here.parent, here.parent.parent):
        record = folder / "build-manifest.json"
        if record.is_file():
            version = json.loads(record.read_text(encoding="utf-8")).get("project_version")
            if isinstance(version, str) and version:
                return version, record
    raise Refusal("no version: pass --version or build with a build-manifest.json next to the build")


def build_manifest(parts, version):
    return {
        "name": MANIFEST_NAME,
        "version": version,
        # See the module docstring: true is the SAFE value here. Absent erases without asking.
        "new_install_prompt_erase": True,
        "new_install_improv_wait_time": 0,
        "builds": [{
            "chipFamily": policy.CHIP_NAME,
            "parts": [{"path": "%s/%s" % (PARTS_DIR, Path(path).name), "offset": offset}
                      for offset, path, _region in parts],
        }],
    }


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def generate(flasher_args, build_dir, version, layout=None):
    """Return (manifest, parts, dropped) after check_web_manifest has accepted it. Raises Refusal."""
    layout = layout or policy.load_layout()
    parts, dropped = select_parts(flasher_args, layout)
    build_dir = Path(build_dir)
    sizes = {}
    for offset, path, region in parts:
        source = build_dir / path
        if not source.is_file() or source.is_symlink():
            raise Refusal("part %s for %s is not a regular file under %s" % (path, region, build_dir))
        sizes["%s/%s" % (PARTS_DIR, Path(path).name)] = source.stat().st_size
    manifest = build_manifest(parts, version)
    policy.check_web_manifest(manifest, flasher_args, sizes, layout)
    return manifest, parts, dropped


def stage(manifest, parts, build_dir, stage_dir, version, build_record, dropped):
    """Copy parts, manifest, page and guard into stage_dir and write stage.json (hashes)."""
    stage_dir = Path(stage_dir)
    firmware = stage_dir / PARTS_DIR
    firmware.mkdir(parents=True, exist_ok=True)
    recorded = {}
    if build_record is not None:
        data = json.loads(Path(build_record).read_text(encoding="utf-8"))
        recorded = {Path(v["file"]).name: v["sha256"] for v in data.get("flash_files", {}).values()}
    entries = []
    for offset, path, region in parts:
        source = Path(build_dir) / path
        target = firmware / Path(path).name
        shutil.copyfile(source, target)
        digest = sha256_file(target)
        expected = recorded.get(Path(path).name)
        if expected is not None and expected != digest:
            raise Refusal("%s does not match the sha256 in %s" % (path, build_record))
        entries.append({"path": "%s/%s" % (PARTS_DIR, target.name), "offset": offset, "region": region,
                        "size": target.stat().st_size, "sha256": digest,
                        "build_record_sha256": expected})
    (stage_dir / "manifest-update.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for name in ("index.html", "guard.js"):
        shutil.copyfile(SPIKE / name, stage_dir / name)
    (stage_dir / "stage.json").write_text(json.dumps(
        {"version": version, "parts": entries, "dropped": dropped}, indent=2) + "\n", encoding="utf-8")
    return entries


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--flasher-args", required=True, type=Path)
    parser.add_argument("--build-dir", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path, help="where the manifest is written")
    parser.add_argument("--stage-dir", type=Path, help="copy parts, page and guard here (under .local/)")
    parser.add_argument("--version")
    args = parser.parse_args(argv)
    try:
        flasher_args = policy.loads_strict(args.flasher_args.read_text(encoding="utf-8"))
        version, record = find_version(args.build_dir, args.version)
        manifest, parts, dropped = generate(flasher_args, args.build_dir, version)
        if args.stage_dir:
            entries = stage(manifest, parts, args.build_dir, args.stage_dir, version, record, dropped)
        args.out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    except (Refusal, OSError, ValueError) as err:
        print("make_manifest: refused: %s" % err, file=sys.stderr)
        return 1
    print("wrote %s: version %s, chipFamily %s" % (args.out, version, policy.CHIP_NAME))
    for offset, path, region in parts:
        print("  writes   0x%06x  %-9s %s" % (offset, region, Path(path).name))
    print("  dropped  %s (listed in flasher_args.json, never written by this manifest)" % ", ".join(dropped))
    if args.stage_dir:
        print("staged in %s (%d parts, sha256 checked against the build record: %s)"
              % (args.stage_dir, len(entries), "yes" if record else "no record found"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
