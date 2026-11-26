#!/usr/bin/env python3
"""The sdkconfig seed that lets the component manager honour dependencies.lock.

Why this exists (measured in plan 01-18). ESP-IDF's first component-manager pass of every
CMake configure runs before any sdkconfig exists. A manifest dependency guarded by
`rules: - if: $CONFIG{SOME_KEY} == True` is then treated as absent (MissingKconfigError),
so the set of direct dependencies of that pass is smaller than the one recorded in
dependencies.lock, the manager prints "Direct dependencies have changed, solving
dependencies." and re-solves the registry versions from scratch. Pinned direct
requirements are only a starting point of that solve; transitive ones float, so a new
registry release (espressif/esp_display_present 1.2.2 -> 1.2.3) lands in the lock of a
build that was supposed to honour the committed one. Two more passes then re-solve again.

The manager reads <build dir>/config/sdkconfig.json in every pass once that file exists
(idf-component-manager 3.1.2, prepare.py: should_load_sdkconfig_json() tests the string
passed as --use_sdk_json, and "FALSE" is truthy). build_inside.sh therefore writes the
seed below to that path before `idf.py build`: it holds the value of every
`$CONFIG{KEY}` the manifests of this tree refer to, so pass 1 sees the same direct
dependencies as the lock. ESP-IDF's own kconfig step overwrites the file afterwards; the
seed is an input of the component manager only, never of the firmware.

The seed goes stale when a manifest starts to use another key or a key's value changes
(sdkconfig.defaults, a Kconfig default). Either shows up as a re-solve, which
tools/ci/check_lock_honoured.sh turns into a failure; the fix is to run `refresh` after a
build of the new tree and commit the seed. Keys that the manifests name but the final
sdkconfig.json does not hold (options hidden by their `depends on`) stay out of the seed:
the manager only evaluates the manifests of components that are in the build, and it does
not look at those.

  cm_seed.py refresh [--root DIR] [--seed FILE] --sdkconfig-json BUILD_DIR/config/sdkconfig.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SEED = ROOT / "tools/ci/cm_seed_sdkconfig.json"
# Where manifests that take part in the product build live. spikes/ are standalone
# projects with their own lock and are not part of it.
MANIFEST_DIRS = ("main", "components", "third-party", "managed_components", "boards")
KEY = re.compile(r"\$CONFIG\{([A-Za-z0-9_]+)\}")


def referenced_keys(root: Path) -> dict[str, list[str]]:
    """Every $CONFIG{KEY} named in an idf_component.yml, with the manifests naming it."""
    found: dict[str, list[str]] = {}
    for top in MANIFEST_DIRS:
        base = root / top
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
            if "idf_component.yml" not in filenames:
                continue
            manifest = Path(dirpath) / "idf_component.yml"
            for key in KEY.findall(manifest.read_text(encoding="utf-8", errors="replace")):
                found.setdefault(key, []).append(str(manifest.relative_to(root)))
    return found


def cmd_refresh(root: Path, seed: Path, sdkconfig_json: Path) -> int:
    values = json.loads(sdkconfig_json.read_text(encoding="utf-8"))
    keys = referenced_keys(root)
    out = {k: values[k] for k in sorted(keys) if k in values}
    for key in sorted(k for k in keys if k not in values):
        print(f"cm_seed: warning: {key} (used by {keys[key][0]}) is not in {sdkconfig_json}; left out of the seed (hidden by its dependencies; expected)", file=sys.stderr)
    seed.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"cm_seed: wrote {len(out)} keys to {seed}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("refresh",))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--seed", type=Path, default=DEFAULT_SEED)
    parser.add_argument("--sdkconfig-json", type=Path)
    args = parser.parse_args(argv)
    if args.sdkconfig_json is None:
        parser.error("refresh needs --sdkconfig-json")
    return cmd_refresh(args.root, args.seed, args.sdkconfig_json)


if __name__ == "__main__":
    sys.exit(main())
