#!/usr/bin/env python3
"""Linked components against LICENSES.md (SC3, D-02).

Judges what a real build links, not what the lock lists. A component is linked when the
linker map's "Archive member included" section names its archive (`file` in the build's
project_description.json `build_component_info`). Each linked component is mapped to
exactly one LICENSES.md row:

  - a component under the IDF path          -> the `idf` row
  - `<ns>__<name>`                          -> the row `<ns>/<name>`
  - any other name                          -> the row with that exact name
  - a row whose name is the component directory relative to the project root
  - a directory under main/, components/ or boards/ of the project with no row of its own
                                            -> the first-party row (FIRST_PARTY_ROW)

Rules (printed one per line as `rule: component -> row`):

  unknown-linked  the row's licence or redistribution status starts with UNKNOWN
  no-row          the component has no row, or several rows and none for its locked version
  no-reply        the `Espressif question status:` line does not record a reply
                  (`asked D, replied D`); applies to the whole release, not to one row

For a release tag vX.Y.Z any finding exits 1. For vX.Y.Z-rc.N the same lines are printed
with a WARNING prefix and the exit status is 0 (D-02: the first public binary waits for
Espressif's reply; a release candidate does not).

Exit: 0 pass or rc warnings, 1 release-tag findings, 2 input missing or unreadable,
64 usage (bad tag, missing option).
Standard library only. Usage:
  check_ship_licenses.py --build-dir DIR --tag vX.Y.Z[-rc.N] [--licenses FILE]
                         [--lock FILE] [--json-out FILE]
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_licenses as cl  # noqa: E402

ROOT = cl.ROOT
TAG_RE = re.compile(r"^v\d+\.\d+\.\d+(?P<rc>-rc\.\d+)?$")
FIRST_PARTY_ROW = "first-party components without a row of their own"
FIRST_PARTY_DIRS = ("main", "components", "boards")
ARCHIVE_HEADER = "Archive member included to satisfy reference by file (symbol)"
DISCARDED_HEADER = "Discarded input sections"
MEMBER_RE = re.compile(r"^(\S+\.a)\(", re.MULTILINE)


class InputError(Exception):
    pass


class UsageParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print("check_ship_licenses: %s" % message, file=sys.stderr)
        sys.exit(64)


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except OSError as err:
        raise InputError("cannot read %s: %s" % (path, err.strerror))
    except ValueError as err:
        raise InputError("%s is not JSON: %s" % (path, err))


def linked_archives(map_path):
    """Archive paths named in the linker map's archive section, as written in the map."""
    try:
        text = Path(map_path).read_text(errors="replace")
    except OSError as err:
        raise InputError("cannot read %s: %s" % (map_path, err.strerror))
    start = text.find(ARCHIVE_HEADER)
    if start < 0:
        raise InputError("%s has no `%s` section" % (map_path, ARCHIVE_HEADER))
    end = text.find(DISCARDED_HEADER, start)
    section = text[start:end if end > 0 else len(text)]
    return set(MEMBER_RE.findall(section))


def linked_components(build_dir):
    """Return (linked, idf_path, project_path): linked is a sorted list of (name, directory)."""
    build_dir = Path(build_dir)
    desc = read_json(build_dir / "project_description.json")
    try:
        project = desc["project_name"]
        info = desc["build_component_info"]
        idf_path = desc["idf_path"].rstrip("/")
        project_path = desc["project_path"].rstrip("/")
        recorded_build = desc["build_dir"].rstrip("/")
    except KeyError as err:
        raise InputError("project_description.json lacks %s" % err)
    archives = linked_archives(build_dir / ("%s.map" % project))
    linked = []
    for name, entry in info.items():
        archive = entry.get("file") or ""
        if not archive:
            continue  # an interface component: nothing is archived or linked
        relative = archive[len(recorded_build) + 1:] if archive.startswith(recorded_build + "/") else archive
        if relative in archives or archive in archives:
            linked.append((name, entry.get("dir", "")))
    return sorted(linked), idf_path, project_path


def under(path, parent):
    return path == parent or path.startswith(parent + "/")


def row_name_for(name):
    return name.replace("__", "/", 1)


def pick(candidates, locked_version):
    """The one row for a name: the only candidate, or the one at the locked version."""
    if len(candidates) == 1:
        return candidates[0]
    for row in candidates:
        marker = cl.NOT_IN_LOCK_RE.match(cl.unwrap(row["version"]))
        version = cl.unwrap(marker.group("version")) if marker else cl.unwrap(row["version"])
        if locked_version is not None and version == locked_version:
            return row
    return None


def map_component(name, directory, idf_path, project_path, by_name, versions):
    """Return (row or None, expected row name)."""
    if under(directory, idf_path):
        expected = "idf"
        return pick(by_name.get(expected, []), versions.get(expected)), expected
    expected = row_name_for(name)
    if expected in by_name:
        return pick(by_name[expected], versions.get(expected)), expected
    relative = directory[len(project_path) + 1:] if under(directory, project_path) else ""
    if relative and relative in by_name:
        return pick(by_name[relative], None), relative
    first_party = any(under(relative, top) for top in FIRST_PARTY_DIRS)
    if first_party:
        return pick(by_name.get(FIRST_PARTY_ROW, []), None), FIRST_PARTY_ROW
    return None, expected


def judge(build_dir, licenses_path, lock_path):
    """Return (linked_report, findings); each finding is (rule, component, row, detail)."""
    linked, idf_path, project_path = linked_components(build_dir)
    versions, lock_errors = cl.parse_lock(lock_path)
    if lock_errors:
        raise InputError("; ".join(lock_errors))
    if not Path(licenses_path).is_file():
        raise InputError("cannot read %s" % licenses_path)
    rows, text, row_errors = cl.parse_licenses(licenses_path)
    if row_errors:
        raise InputError("; ".join(row_errors))
    by_name = {}
    for row in rows:
        by_name.setdefault(cl.unwrap(row["component"]), []).append(row)

    report, findings = [], []
    for name, directory in linked:
        row, expected = map_component(name, directory, idf_path, project_path, by_name, versions)
        entry = {"component": name, "row": expected, "licence": None, "status": None}
        report.append(entry)
        if row is None:
            findings.append(("no-row", name, expected,
                             "LICENSES.md has no single row for it"))
            continue
        entry["licence"], entry["status"] = row["licence"], row["status"]
        if row["licence"].startswith("UNKNOWN") or row["status"].startswith("UNKNOWN"):
            findings.append(("unknown-linked", name, expected, row["status"]))

    if not cl.REPLIED_RE.search(text):
        line = cl.QUESTION_RE.search(text)
        shown = line.group(0).strip() if line else "no `Espressif question status:` line"
        findings.append(("no-reply", "espressif-question", "LICENSES.md",
                         "Espressif has not replied (%s)" % shown))
    return report, findings


def main(argv=None):
    parser = UsageParser(prog="check_ship_licenses.py", description=__doc__.split("\n")[0])
    parser.add_argument("--build-dir", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--licenses", default=str(ROOT / "LICENSES.md"))
    parser.add_argument("--lock", default=str(ROOT / "dependencies.lock"))
    parser.add_argument("--json-out")
    args = parser.parse_args(argv)

    tag = TAG_RE.match(args.tag)
    if not tag:
        parser.error("tag %r is not vX.Y.Z or vX.Y.Z-rc.N" % args.tag)
    strict = tag.group("rc") is None

    try:
        report, findings = judge(args.build_dir, args.licenses, args.lock)
    except InputError as err:
        print("check_ship_licenses: %s" % err, file=sys.stderr)
        return 2

    prefix = "" if strict else "WARNING "
    for rule, component, row, detail in findings:
        print("%s%s: %s -> %s  (%s)" % (prefix, rule, component, row, detail))
    unknown = sum(1 for f in findings if f[0] == "unknown-linked")
    print("check_ship_licenses: %s, %d linked components, %d finding%s (%d unknown-linked)%s" % (
        args.tag, len(report), len(findings), "" if len(findings) == 1 else "s", unknown,
        "" if strict or not findings else "; release candidate, not blocking"))

    if args.json_out:
        Path(args.json_out).write_text(json.dumps({
            "tag": args.tag, "strict": strict, "linked": report,
            "findings": [dict(rule=r, component=c, row=w, detail=d) for r, c, w, d in findings],
        }, indent=2, sort_keys=True) + "\n")
    return 1 if findings and strict else 0


if __name__ == "__main__":
    sys.exit(main())
