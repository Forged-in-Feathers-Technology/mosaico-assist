#!/usr/bin/env python3
"""Write build-manifest.json for one ESP-IDF build directory (stdlib only).

    build_manifest.py BUILD_DIR --out FILE [--image-digest D] [--idf-commit C]
                      [--component-manager V] [--irisfw FILE] [--lock FILE]

Called by build_inside.sh after the build. The manifest records what produced the
binaries (container image digest, IDF commit, component-manager version) and a size and
sha256 for every file named in flasher_args.json, so that two builds can be compared
and a release can be tied to its inputs. A file named in flasher_args.json that is
missing is an error: a manifest must not describe a build that is not there.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def describe(build, relative):
    path = build / relative
    if not path.is_file():
        raise FileNotFoundError("named by flasher_args.json but missing: %s" % path)
    return {"file": str(relative), "size": path.stat().st_size, "sha256": sha256(path)}


def build_manifest(build, image_digest=None, idf_commit=None, component_manager=None, irisfw=None,
                   lock=None):
    build = Path(build)
    flasher = json.loads((build / "flasher_args.json").read_text(encoding="utf-8"))
    description_path = build / "project_description.json"
    description = (json.loads(description_path.read_text(encoding="utf-8"))
                   if description_path.is_file() else {})

    files = {}
    for offset, relative in flasher.get("flash_files", {}).items():
        entry = describe(build, relative)
        entry["offset"] = offset
        files[offset] = entry

    named = {}
    for key, value in flasher.items():
        if isinstance(value, dict) and "file" in value and "offset" in value:
            named[key] = {"offset": value["offset"], **describe(build, value["file"])}

    lock = Path(lock) if lock else build.parent / "dependencies.lock"
    irisfw_entry = None
    if irisfw:
        irisfw = Path(irisfw)
        irisfw_entry = {"file": irisfw.name, "size": irisfw.stat().st_size, "sha256": sha256(irisfw)}
    manifest = {
        "schema": 1,
        "image_digest": image_digest or None,
        "idf_commit": idf_commit or None,
        "component_manager_version": component_manager or None,
        "project_name": description.get("project_name"),
        "project_version": description.get("project_version"),
        "target": description.get("target"),
        "app": named.get("app"),
        "ui_apps": named.get("ui_apps"),
        "system": named.get("system"),
        "named_images": named,
        "flash_files": files,
        "dependencies_lock_sha256": sha256(lock) if lock.is_file() else None,
        "irisfw": irisfw_entry,
    }
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("build_dir")
    parser.add_argument("--out", required=True)
    parser.add_argument("--image-digest")
    parser.add_argument("--idf-commit")
    parser.add_argument("--component-manager")
    parser.add_argument("--irisfw")
    parser.add_argument("--lock", help="dependencies.lock to hash (default: next to BUILD_DIR)")
    args = parser.parse_args()
    try:
        manifest = build_manifest(args.build_dir, args.image_digest, args.idf_commit,
                                  args.component_manager, args.irisfw, args.lock)
    except (OSError, ValueError, KeyError) as error:
        print("::error::build_manifest: %s" % error, file=sys.stderr)
        return 1
    Path(args.out).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("build_manifest: wrote %s (%d flash files)" % (args.out, len(manifest["flash_files"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
