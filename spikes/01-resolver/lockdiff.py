#!/usr/bin/env python3
"""Compare two ESP-IDF dependencies.lock files by component and version (standard library only).

    lockdiff.py OLD NEW      prints added, removed and CHANGED components; exit 0 when the
                             two locks pin the same components at the same versions, 1 when
                             they differ, 2 on a usage or parse problem.

Only the `dependencies:` map is read (name -> version); other keys (manifest_hash, target)
are reported when they differ.
"""
import re
import sys


def parse(path):
    comps, top, current = {}, {}, None
    in_deps = False
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip():
                continue
            if not line.startswith(" "):
                key, _, value = line.partition(":")
                in_deps = key == "dependencies"
                if value.strip():
                    top[key] = value.strip()
                current = None
                continue
            if not in_deps:
                continue
            m = re.match(r"^  (\S[^:]*):\s*$", line)
            if m:
                current = m.group(1)
                comps[current] = None
                continue
            m = re.match(r"^    version: (.+)$", line)
            if m and current is not None:
                comps[current] = m.group(1).strip().strip("'\"")
    return comps, top


def main(argv):
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        old, old_top = parse(argv[1])
        new, new_top = parse(argv[2])
    except OSError as err:
        print("lockdiff: %s" % err, file=sys.stderr)
        return 2
    if not old or not new:
        print("lockdiff: no components found in one of the files", file=sys.stderr)
        return 2
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    changed = sorted(n for n in set(old) & set(new) if old[n] != new[n])
    print("components: old %d, new %d, unchanged %d" % (
        len(old), len(new), len(set(old) & set(new)) - len(changed)))
    print("ADDED (%d):" % len(added))
    for n in added:
        print("  + %s %s" % (n, new[n]))
    print("REMOVED (%d):" % len(removed))
    for n in removed:
        print("  - %s %s" % (n, old[n]))
    print("CHANGED VERSION (%d):" % len(changed))
    for n in changed:
        print("  ~ %s %s -> %s" % (n, old[n], new[n]))
    other = [k for k in sorted(set(old_top) | set(new_top)) if old_top.get(k) != new_top.get(k)]
    print("OTHER TOP-LEVEL KEYS THAT DIFFER: %s" % (", ".join(other) if other else "none"))
    return 1 if (added or removed or changed or other) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
