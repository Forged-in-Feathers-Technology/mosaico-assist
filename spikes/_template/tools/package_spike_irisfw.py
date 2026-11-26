#!/usr/bin/env python3
"""Package a spike (or any single-app build) as an application-only ESP-Iris System Update bundle.

The product bundle (tools/package_irisfw.py) carries main_app, ui_apps and system. A spike needs
only main_app, and installing it must not erase or rewrite ui_apps or system, so this script
runs the same two vendor steps with no data images:

  1. mosaico-tools/tools/prepare_system_update.py  (partition table + application components)
  2. iris_gateway.system_update.build_system_update_bundle  (the function behind
     `esp_iris.py bundle build`; it needs only the standard library, so the vendor tool's
     web-gateway packages are not installed)

A spike that must also rewrite the `system` partition (the wake-word spike keeps its models there)
passes --system-image FILE: one more component, the whole 3000K image, and still never `ui_apps`.

The result is checked with the vendor loader and then by `tools/board/guard.py check-manifest`,
which refuses anything outside main_app (and, with --system-image, outside main_app and system). The partition-table component is the build's own table,
byte-equal in effect to the one on the board (the vendor skips that write when equal).

  python3 package_spike_irisfw.py --build-dir DIR --output FILE [--release X.Y.Z] [--app-file NAME]
                                  [--system-image FILE]

DIR is the build tree (flasher_args.json and the images it names): for a spike built by
docker_build.sh that is .local/build/LABEL/src/build-ci. Exit 0 on success,
2 on a refused argument, 1 when a vendor step failed.
"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
UTILS = ROOT / "third-party/esp-mosaico-utils"
PREPARE = UTILS / "mosaico-tools/tools/prepare_system_update.py"
IRIS_TOOLS = UTILS / "ESP-Iris/components/esp_iris/tools"
PARTITION_CSV = ROOT / "partitions_16MB.csv"
SYSTEM_SIZE = 3000 * 1024   # the `system` partition (partitions_16MB.csv): an image must be exactly this long


def refuse(message):
    print("package_spike_irisfw: %s" % message, file=sys.stderr)
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--release", default="0.1.0")
    parser.add_argument("--app-file", help="application image name (default: flasher_args.json app)")
    parser.add_argument("--partition-table", type=Path,
                        help="partition table image (default: flasher_args.json partition-table)")
    parser.add_argument("--system-image", type=Path,
                        help="a LittleFS image for the `system` partition, exactly 3000K (adds that one data component)")
    args = parser.parse_args(argv)

    build = args.build_dir.resolve()
    flasher_path = build / "flasher_args.json"
    if not flasher_path.is_file():
        return refuse("%s has no flasher_args.json" % build)
    flasher = json.loads(flasher_path.read_text(encoding="utf-8"))
    app_name = args.app_file or flasher.get("app", {}).get("file")
    if not app_name or Path(app_name).name != app_name:
        return refuse("the application image name must be a plain file name")
    application = build / app_name
    table = args.partition_table or build / flasher.get("partition-table", {}).get("file", "")
    for path in (application, table):
        if not path.is_file():
            return refuse("%s does not exist" % path)
    if flasher.get("app", {}).get("offset") != "0x210000":
        return refuse("the build's application offset is not main_app (0x210000)")
    if args.system_image is not None:
        if not args.system_image.is_file() or args.system_image.stat().st_size != SYSTEM_SIZE:
            return refuse("--system-image must be a file of exactly %d bytes (the system partition)" % SYSTEM_SIZE)
    output = args.output.resolve()
    if output.exists():
        return refuse("%s exists; this script never overwrites" % output)
    if not (PREPARE.is_file() and IRIS_TOOLS.is_dir()):
        return refuse("the vendor submodule is not checked out (third-party/esp-mosaico-utils)")

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="spike-irisfw-") as temporary:
        stage = Path(temporary) / "firmware"
        command = [sys.executable, "-B", str(PREPARE), "--partition-csv", str(PARTITION_CSV),
                   "--partition-table", str(table), "--application", str(application),
                   "--release", args.release, "--stage-dir", str(stage)]
        if args.system_image is not None:
            command += ["--data", "system=%s" % args.system_image.resolve()]
        done = subprocess.run(command)
        if done.returncode != 0:
            print("package_spike_irisfw: prepare_system_update failed", file=sys.stderr)
            return 1
        manifest = json.loads((stage / "manifest.json").read_text(encoding="utf-8"))
        sys.path.insert(0, str(IRIS_TOOLS))
        sys.dont_write_bytecode = True
        from iris_gateway.system_update import build_system_update_bundle, load_system_update_bundle

        built = build_system_update_bundle(output, manifest, stage)
        bundle = load_system_update_bundle(built)
    kinds = [(item["kind"], item["target_offset"], item["size"]) for item in bundle.as_dict()["components"]]
    print("package_spike_irisfw: wrote %s (%d bytes)" % (built, built.stat().st_size))
    for kind, offset, size in kinds:
        print("  %-16s at 0x%x, %d bytes" % (kind, offset, size))
    return 0


if __name__ == "__main__":
    sys.exit(main())
