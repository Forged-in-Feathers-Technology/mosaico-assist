#!/usr/bin/env python3
"""Compare two ESP-IDF builds of this project (stdlib only).

    compare_builds.py A B [--partitions partitions_16MB.csv]
    compare_builds.py --self-test

A and B are build directories (each holds flasher_args.json). dependencies.lock and
sdkconfig are read from the build directory, or from its parent (the project directory)
when they are not there. Prints one JSON object:

  lock_equal, sdkconfig_equal (compared after sorting), partition_table_equal (binary),
  offsets_equal (flasher_args offsets and file names), protected_ranges_clear (no flash
  part of either build intersects vibe_mode, sysmeta, phy_init or coredump), and
  parts: one entry per flash offset with equal or differing sha256, the file sizes and,
  for ESP app images, the segment sizes, so a differing binary shows where it differs.

Exit status: 0 when all five booleans are true, 1 when one is false or could not be
determined (a missing file reads as null and does not pass), 2 for unusable input.
Differing part binaries alone do not change the exit status; they are recorded.
"""
import argparse
import hashlib
import json
import struct
import sys
import tempfile
from pathlib import Path

PROTECTED_PARTITIONS = ("vibe_mode", "sysmeta", "phy_init", "coredump")
DEFAULT_PARTITIONS = Path(__file__).resolve().parents[2] / "partitions_16MB.csv"
REQUIRED = ("lock_equal", "sdkconfig_equal", "partition_table_equal",
            "offsets_equal", "protected_ranges_clear")
IMAGE_MAGIC = 0xE9


# --------------------------------------------------------------- partitions

def parse_size(text):
    """'0x1c0000', '8000K', '3M' or '4096' -> bytes."""
    text = text.strip()
    if not text:
        raise ValueError("empty size")
    suffix = text[-1].upper()
    if suffix in "KM":
        return int(text[:-1], 0) * (1024 if suffix == "K" else 1024 * 1024)
    return int(text, 0)


def load_partitions(path):
    """Parse a partition CSV into dicts with name, type, subtype, offset, size."""
    rows = []
    for number, raw in enumerate(Path(path).read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        cells = [c.strip() for c in line.split(",")]
        if len(cells) < 5:
            raise ValueError("%s:%d: expected 5 columns, got %r" % (path, number, raw))
        name, ptype, subtype, offset, size = cells[:5]
        rows.append({"name": name, "type": ptype, "subtype": subtype,
                     "offset": parse_size(offset), "size": parse_size(size)})
    return rows


def protected_ranges(partitions):
    return [(p["name"], p["offset"], p["offset"] + p["size"])
            for p in partitions if p["name"] in PROTECTED_PARTITIONS]


def intersects(start, length, ranges):
    """Names of the protected ranges that [start, start+length) overlaps."""
    end = start + length
    return [name for name, lo, hi in ranges if length > 0 and start < hi and lo < end]


# -------------------------------------------------------------------- build

def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def image_segments(path):
    """Segment sizes of an ESP app image, or None when the file is not one."""
    with open(path, "rb") as handle:
        header = handle.read(24)
        if len(header) < 24 or header[0] != IMAGE_MAGIC:
            return None
        sizes = []
        for _ in range(header[1]):
            head = handle.read(8)
            if len(head) < 8:
                return None
            load_addr, length = struct.unpack("<II", head)
            sizes.append({"load_addr": hex(load_addr), "size": length})
            handle.seek(length, 1)
        return sizes


def read_build(build):
    """flasher_args facts for one build directory."""
    build = Path(build)
    args_path = build / "flasher_args.json"
    if not args_path.is_file():
        raise FileNotFoundError("no flasher_args.json in %s" % build)
    flasher = json.loads(args_path.read_text())
    files = flasher.get("flash_files")
    if not isinstance(files, dict) or not files:
        raise ValueError("%s has no flash_files" % args_path)
    parts = {}
    for offset, rel in files.items():
        target = build / rel
        if not target.is_file():
            raise FileNotFoundError("flash part %s at %s is missing" % (rel, offset))
        parts[int(offset, 0)] = {"file": rel, "path": target}
    table = flasher.get("partition-table", {}).get("file")
    return {"build": build, "parts": parts,
            "partition_table": (build / table) if table else None}


def find_project_file(build, name):
    for folder in (Path(build), Path(build).parent):
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def _same(path_a, path_b, normalise=None):
    if path_a is None or path_b is None:
        return None
    a, b = path_a.read_bytes(), path_b.read_bytes()
    if normalise:
        a, b = normalise(a), normalise(b)
    return a == b


def _sorted_lines(data):
    return sorted(line for line in data.decode("utf-8", "replace").replace("\r\n", "\n").split("\n")
                  if line.strip())


def compare(build_a, build_b, partitions=None):
    """Compare two build directories; returns the JSON-ready result."""
    a, b = read_build(build_a), read_build(build_b)
    ranges = protected_ranges(load_partitions(partitions or DEFAULT_PARTITIONS))
    notes = []

    lock_a, lock_b = (find_project_file(x, "dependencies.lock") for x in (build_a, build_b))
    cfg_a, cfg_b = (find_project_file(x, "sdkconfig") for x in (build_a, build_b))
    for label, pair in (("dependencies.lock", (lock_a, lock_b)), ("sdkconfig", (cfg_a, cfg_b))):
        if None in pair:
            notes.append("%s not found next to both builds" % label)
    lock_equal = _same(lock_a, lock_b, lambda d: d.replace(b"\r\n", b"\n"))
    sdkconfig_equal = _same(cfg_a, cfg_b, lambda d: "\n".join(_sorted_lines(d)).encode())

    if a["partition_table"] is None or b["partition_table"] is None:
        notes.append("no partition-table entry in flasher_args.json")
        table_equal = None
    else:
        table_equal = _same(a["partition_table"], b["partition_table"])

    layout_a = {off: p["file"] for off, p in a["parts"].items()}
    layout_b = {off: p["file"] for off, p in b["parts"].items()}
    offsets_equal = layout_a == layout_b

    clear = True
    hits = []
    for label, build in (("A", a), ("B", b)):
        for off, part in build["parts"].items():
            names = intersects(off, part["path"].stat().st_size, ranges)
            if names:
                clear = False
                hits.append({"build": label, "offset": hex(off), "file": part["file"],
                             "intersects": names})

    parts = []
    for off in sorted(set(a["parts"]) | set(b["parts"])):
        entry = {"offset": hex(off)}
        pa, pb = a["parts"].get(off), b["parts"].get(off)
        if pa is None or pb is None:
            entry.update(equal=False, missing_in="A" if pa is None else "B",
                         file=(pa or pb)["file"])
        else:
            entry.update(file=pa["file"], file_b=pb["file"],
                         sha256_a=sha256(pa["path"]), sha256_b=sha256(pb["path"]),
                         size_a=pa["path"].stat().st_size, size_b=pb["path"].stat().st_size)
            entry["equal"] = entry["sha256_a"] == entry["sha256_b"] and pa["file"] == pb["file"]
            seg_a, seg_b = image_segments(pa["path"]), image_segments(pb["path"])
            if seg_a is not None or seg_b is not None:
                entry["sections_a"], entry["sections_b"] = seg_a, seg_b
        parts.append(entry)

    return {
        "lock_equal": lock_equal,
        "sdkconfig_equal": sdkconfig_equal,
        "partition_table_equal": table_equal,
        "offsets_equal": offsets_equal,
        "protected_ranges_clear": clear,
        "protected_hits": hits,
        "parts": parts,
        "differing_parts": [p["offset"] for p in parts if not p["equal"]],
        "notes": notes,
    }


def passed(result):
    return all(result[key] is True for key in REQUIRED)


# ---------------------------------------------------------------- self-test

SELF_TEST_CSV = """\
# Name,    Type, SubType, Offset,   Size
otadata,   data, ota,     0x9000,   0x2000
phy_init,  data, phy,     0xb000,   0x1000
sysmeta,   data, nvs,     0xc000,   0x14000
vibe_mode, app,  test,    0x20000,  0x1c0000
coredump,  data, coredump,0x1e0000, 0x20000
nvs,       data, nvs,     0x200000, 0x6000
main_app,  app,  ota_0,   0x210000, 8000K
ui_apps,   data, 0x41,    0x9e0000, 3200K
system,    data, littlefs,0xd00000, 3000K
"""


def _image(segments):
    """A minimal ESP app image: 24-byte header plus (load_addr, length, data) segments."""
    out = bytearray([IMAGE_MAGIC, len(segments)]) + bytearray(22)
    for load_addr, data in segments:
        out += struct.pack("<II", load_addr, len(data)) + data
    return bytes(out)


def _make_build(root, name, parts, lock="lock-v1\n", sdkconfig="A=1\nB=2\n", table=b"PT" * 16):
    """Write a build directory under root/name/; returns the build directory."""
    project = Path(root) / name
    build = project / "build"
    build.mkdir(parents=True)
    (project / "dependencies.lock").write_text(lock)
    (project / "sdkconfig").write_text(sdkconfig)
    flash_files = {}
    for offset, (rel, data) in parts.items():
        (build / rel).parent.mkdir(parents=True, exist_ok=True)
        (build / rel).write_bytes(data)
        flash_files[hex(offset)] = rel
    (build / "partition_table").mkdir(exist_ok=True)
    (build / "partition_table/partition-table.bin").write_bytes(table)
    (build / "flasher_args.json").write_text(json.dumps({
        "flash_files": flash_files,
        "partition-table": {"offset": "0x8000", "file": "partition_table/partition-table.bin"},
    }))
    return build


def _baseline_parts():
    return {
        0x2000: ("bootloader.bin", _image([(0x40000000, b"b" * 64)])),
        0x9000: ("ota_data_initial.bin", b"\xff" * 0x2000),
        0x210000: ("main_app.bin", _image([(0x42000000, b"a" * 4096), (0x40800000, b"d" * 256)])),
        0x9E0000: ("ui_apps.bin", b"u" * 1024),
        0xD00000: ("system.bin", b"s" * 2048),
    }


def self_test():
    failures = []

    def check(name, condition):
        print("%s %s" % ("PASS" if condition else "FAIL", name))
        if not condition:
            failures.append(name)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        csv = root / "partitions.csv"
        csv.write_text(SELF_TEST_CSV)

        table = {p["name"]: p for p in load_partitions(csv)}
        check("K suffix: main_app is 8000K", table["main_app"]["size"] == 8000 * 1024)
        check("hex size: vibe_mode is 0x1c0000", table["vibe_mode"]["size"] == 0x1C0000)
        check("M suffix and decimal", parse_size("3M") == 3 << 20 and parse_size("4096") == 4096)
        if DEFAULT_PARTITIONS.is_file():
            real = {p["name"]: p for p in load_partitions(DEFAULT_PARTITIONS)}
            check("repository partitions_16MB.csv parses (system 3000K at 0xd00000)",
                  real["system"]["offset"] == 0xD00000 and real["system"]["size"] == 3000 * 1024)

        ranges = protected_ranges(load_partitions(csv))
        check("protected ranges are vibe_mode, sysmeta, phy_init, coredump",
              sorted(n for n, _, _ in ranges) == sorted(PROTECTED_PARTITIONS))
        vibe = [r for r in ranges if r[0] == "vibe_mode"]  # sysmeta ends where vibe_mode starts
        check("part ending exactly at vibe_mode does not intersect it",
              intersects(0x1F000, 0x1000, vibe) == [])
        check("part one byte into vibe_mode intersects",
              intersects(0x1F000, 0x1001, vibe) == ["vibe_mode"])
        check("a part inside sysmeta intersects sysmeta",
              intersects(0x1F000, 0x1000, ranges) == ["sysmeta"])
        check("part starting at vibe_mode end does not intersect it",
              "vibe_mode" not in intersects(0x1E0000, 0x10, ranges))
        check("empty part never intersects", intersects(0x20000, 0, ranges) == [])

        # 1. an equal pair
        a = _make_build(root, "a", _baseline_parts())
        b = _make_build(root, "b", _baseline_parts(), sdkconfig="B=2\nA=1\n")
        same = compare(a, b, csv)
        check("equal pair: every required check true (sdkconfig compared after sorting)",
              passed(same) and not same["differing_parts"])
        check("equal pair: app image sections are listed",
              any("sections_a" in p for p in same["parts"] if p["offset"] == "0x210000"))

        # 2. a differing app binary (same layout) is recorded, not hidden, and not fatal
        parts = _baseline_parts()
        parts[0x210000] = ("main_app.bin", _image([(0x42000000, b"a" * 4100), (0x40800000, b"d" * 256)]))
        c = _make_build(root, "c", parts)
        diff = compare(a, c, csv)
        app = [p for p in diff["parts"] if p["offset"] == "0x210000"][0]
        check("differing app: reported differing with both section sizes",
              diff["differing_parts"] == ["0x210000"] and not app["equal"]
              and app["sections_a"][0]["size"] == 4096 and app["sections_b"][0]["size"] == 4100)
        check("differing app: layout checks still true", passed(diff))

        # 3. a changed offset
        parts = _baseline_parts()
        parts[0x211000] = parts.pop(0x210000)
        d = _make_build(root, "d", parts)
        moved = compare(a, d, csv)
        check("changed offset is detected", moved["offsets_equal"] is False and not passed(moved))

        # 4. a part that intersects vibe_mode
        parts = _baseline_parts()
        parts[0x20000] = ("rogue.bin", b"x" * 16)
        e = _make_build(root, "e", parts)
        rogue = compare(e, e, csv)
        check("part intersecting vibe_mode is detected",
              rogue["protected_ranges_clear"] is False and not passed(rogue)
              and rogue["protected_hits"][0]["intersects"] == ["vibe_mode"])
        parts = _baseline_parts()
        parts[0x1D0000] = ("long.bin", b"x" * 0x20000)  # starts inside vibe_mode, runs into coredump
        f = _make_build(root, "f", parts)
        long = compare(f, f, csv)
        check("part spanning vibe_mode into coredump names both",
              set(long["protected_hits"][0]["intersects"]) == {"vibe_mode", "coredump"})

        # 5. lock and partition table differences
        g = _make_build(root, "g", _baseline_parts(), lock="lock-v2\n")
        check("different dependencies.lock is detected",
              compare(a, g, csv)["lock_equal"] is False and not passed(compare(a, g, csv)))
        h = _make_build(root, "h", _baseline_parts(), table=b"XX" * 16)
        check("different partition table binary is detected",
              compare(a, h, csv)["partition_table_equal"] is False)
        i = _make_build(root, "i", _baseline_parts(), sdkconfig="A=1\nB=3\n")
        check("different sdkconfig is detected", compare(a, i, csv)["sdkconfig_equal"] is False)

        # 6. a missing lock cannot pass
        j = _make_build(root, "j2", _baseline_parts())
        (j.parent / "dependencies.lock").unlink()
        missing = compare(a, j, csv)
        check("missing lock reads as null, is noted and fails",
              missing["lock_equal"] is None and not passed(missing)
              and any("dependencies.lock" in n for n in missing["notes"]))

    print("self-test: %s" % ("FAIL (%d)" % len(failures) if failures else "ok"))
    return 1 if failures else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compare two ESP-IDF builds")
    parser.add_argument("builds", nargs="*", metavar="BUILD_DIR")
    parser.add_argument("--partitions", default=str(DEFAULT_PARTITIONS))
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if len(args.builds) != 2:
        parser.error("give exactly two build directories, or --self-test")
    try:
        result = compare(args.builds[0], args.builds[1], args.partitions)
    except (OSError, ValueError, KeyError) as error:
        print("compare_builds: %s" % error, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if passed(result) else 1


if __name__ == "__main__":
    sys.exit(main())
