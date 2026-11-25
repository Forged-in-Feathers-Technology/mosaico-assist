#!/usr/bin/env python3
"""Show which copy of each .irisfw packaging dependency a Python process would use (stdlib only).

    iris_isolation.py snapshot LOCK DEPS_DIR [--view main|vendor]
    iris_isolation.py same BEFORE.json AFTER.json

LOCK is tools/ci/requirements-iris.lock, DEPS_DIR the isolated --target directory it is installed
into. `snapshot` prints one JSON object: for every package of the lock, the installed version, the
directory its metadata comes from, whether that is inside DEPS_DIR, and, for the packages that have
an import name here, the file the import resolves to.

  --view main    the build's own environment (no PYTHONPATH). Exit 1 if any package, by metadata
                 or by import, resolves into DEPS_DIR: the isolated set must not shadow the
                 container's packages (cryptography, idna, pycparser, ...).
  --view vendor  the packaging step (PYTHONPATH=DEPS_DIR). Exit 1 unless every package is the
                 version in the lock and comes from DEPS_DIR: the vendor tool gets its own pins.

`same` exits 1 unless two snapshots are identical: the build's environment did not change.
"""
import importlib
import importlib.metadata as metadata
import json
import re
import sys
from pathlib import Path

MODULES = {
    "aiohappyeyeballs": "aiohappyeyeballs", "aiohttp": "aiohttp", "aiosignal": "aiosignal",
    "attrs": "attr", "cffi": "cffi", "cryptography": "cryptography", "frozenlist": "frozenlist",
    "idna": "idna", "ifaddr": "ifaddr", "multidict": "multidict", "propcache": "propcache",
    "pycparser": "pycparser", "pyserial": "serial", "typing-extensions": "typing_extensions",
    "yarl": "yarl", "zeroconf": "zeroconf",
}


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def read_lock(path):
    pins = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", line)
        if match:
            pins[norm(match.group(1))] = match.group(2)
    if not pins:
        raise ValueError("no pinned requirement in %s" % path)
    return pins


def inside(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def snapshot(pins, deps):
    result = {}
    for name in sorted(pins):
        entry = {"version": None, "metadata_dir": None, "metadata_in_deps": False,
                 "import_file": None, "import_in_deps": False}
        try:
            dist = metadata.distribution(name)
            entry["version"] = dist.version
            where = Path(str(dist.locate_file(""))).resolve()
            entry["metadata_dir"] = str(where)
            entry["metadata_in_deps"] = inside(where, deps)
        except metadata.PackageNotFoundError:
            pass
        module = MODULES.get(name)
        if module:
            try:
                loaded = importlib.import_module(module)
                entry["import_file"] = str(Path(loaded.__file__).resolve())
                entry["import_in_deps"] = inside(entry["import_file"], deps)
            except Exception:  # not installed in this environment, or not importable
                pass
        result[name] = entry
    return result


def problems(snap, pins, view):
    found = []
    for name, entry in snap.items():
        if view == "main":
            if entry["metadata_in_deps"] or entry["import_in_deps"]:
                found.append("%s: resolves into the isolated directory" % name)
        else:
            if entry["version"] != pins[name]:
                found.append("%s: version %s, lock has %s" % (name, entry["version"], pins[name]))
            if not entry["metadata_in_deps"]:
                found.append("%s: metadata is not from the isolated directory" % name)
            if name in MODULES and not entry["import_in_deps"]:
                found.append("%s: import does not come from the isolated directory" % name)
    return found


def main(argv):
    if len(argv) >= 4 and argv[0] == "snapshot":
        view = None
        rest = argv[3:]
        if rest:
            if len(rest) != 2 or rest[0] != "--view" or rest[1] not in ("main", "vendor"):
                print(__doc__, file=sys.stderr)
                return 2
            view = rest[1]
        try:
            pins = read_lock(argv[1])
        except (OSError, ValueError) as error:
            print("iris_isolation: %s" % error, file=sys.stderr)
            return 2
        snap = snapshot(pins, argv[2])
        print(json.dumps(snap, indent=2, sort_keys=True))
        if view:
            bad = problems(snap, pins, view)
            for line in bad:
                print("::error::iris_isolation (%s view): %s" % (view, line), file=sys.stderr)
            return 1 if bad else 0
        return 0
    if len(argv) == 3 and argv[0] == "same":
        try:
            before = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
            after = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            print("iris_isolation: %s" % error, file=sys.stderr)
            return 2
        changed = sorted(n for n in set(before) | set(after) if before.get(n) != after.get(n))
        for name in changed:
            print("::error::iris_isolation: %s changed in the build environment: %s -> %s"
                  % (name, before.get(name), after.get(name)), file=sys.stderr)
        return 1 if changed else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
