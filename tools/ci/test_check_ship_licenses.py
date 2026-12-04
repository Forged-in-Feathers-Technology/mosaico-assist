#!/usr/bin/env python3
"""Tests for check_ship_licenses.py. Each case writes a small build directory (project
description and linker map), a lock and a LICENSES.md to a temporary directory."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_ship_licenses as csl  # noqa: E402

SCRIPT = HERE / "check_ship_licenses.py"

HEADER = (
    "| component | version | licence | source of the statement | redistribution status |\n"
    "| --- | --- | --- | --- | --- |\n")
NOT_ASKED = "Espressif question status: not asked as of 2026-12-01\n"
ASKED = "Espressif question status: asked 2026-12-02\n"
REPLIED = "Espressif question status: asked 2026-12-02, replied 2026-12-10\n"

ROW_IDF = "| idf | 6.2.0 | Apache-2.0 | LICENSE | permitted |"
ROW_FOO_OK = "| espressif/foo | 1.0.0 | Apache-2.0 | LICENSE | permitted |"
ROW_FOO_UNKNOWN = "| espressif/foo | 1.0.0 | UNKNOWN (headers disagree) | LICENSE | UNKNOWN: ask Espressif |"
ROW_UNLINKED_UNKNOWN = "| espressif/unlinked | 1.0.0 | UNKNOWN (no file) | none | UNKNOWN: ask |"
ROW_FIRST_PARTY = ("| %s | - [not-in-lock: first party] | Apache-2.0 | LICENSE | permitted |"
                   % csl.FIRST_PARTY_ROW)

LOCK = """dependencies:
  espressif/foo:
    source:
      type: service
    version: 1.0.0
  idf:
    source:
      type: idf
    version: 6.2.0
"""


def component(name, directory, lib):
    return {"alias": "idf::" + name, "dir": directory,
            "file": "/work/build-ci/esp-idf/%s/lib%s.a" % (name, name) if lib else ""}


def description(extra=None):
    info = {
        "esp_system": component("esp_system", "/opt/esp/idf/components/esp_system", True),
        "espressif__foo": component("espressif__foo", "/work/managed_components/espressif__foo", True),
        "espressif__unlinked": component("espressif__unlinked",
                                         "/work/managed_components/espressif__unlinked", True),
        "main": component("main", "/work/main", True),
    }
    info.update(extra or {})
    return {"project_name": "Fix", "project_path": "/work", "idf_path": "/opt/esp/idf",
            "build_dir": "/work/build-ci", "build_component_info": info}


def map_text(linked, discarded=("espressif__unlinked",)):
    out = ["Archive member included to satisfy reference by file (symbol)", ""]
    for name in linked:
        out += ["esp-idf/%s/lib%s.a(obj.c.obj)" % (name, name), "                              (sym)"]
    out += ["", "Discarded input sections", ""]
    for name in discarded:
        out += [" .text          0x0  0x0 esp-idf/%s/lib%s.a(obj.c.obj)" % (name, name)]
    return "\n".join(out) + "\n"


LINKED = ("esp_system", "espressif__foo", "main")


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def build(self, desc=None, text=None, with_map=True, with_desc=True):
        build = self.dir / "build"
        build.mkdir(exist_ok=True)
        if with_desc:
            (build / "project_description.json").write_text(json.dumps(desc or description()))
        if with_map:
            (build / "Fix.map").write_text(text if text is not None else map_text(LINKED))
        return build

    def files(self, *rows, status=REPLIED):
        licences = self.dir / "LICENSES.md"
        licences.write_text(HEADER + "\n".join(rows) + "\n\n" + status)
        lock = self.dir / "dependencies.lock"
        lock.write_text(LOCK)
        return licences, lock

    def run_cli(self, tag, *rows, status=REPLIED, build=None, extra=()):
        licences, lock = self.files(*rows, status=status)
        build = build or self.build()
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--build-dir", str(build), "--tag", tag,
             "--licenses", str(licences), "--lock", str(lock), *extra],
            capture_output=True, text=True)


class Strict(Case):
    def test_unknown_linked_fails_a_release_tag(self):
        res = self.run_cli("v1.0.0", ROW_IDF, ROW_FOO_UNKNOWN, ROW_FIRST_PARTY)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("unknown-linked: espressif__foo -> espressif/foo", res.stdout)
        self.assertNotIn("WARNING", res.stdout)

    def test_unlinked_component_is_never_reported(self):
        res = self.run_cli("v1.0.0", ROW_IDF, ROW_FOO_OK, ROW_UNLINKED_UNKNOWN, ROW_FIRST_PARTY)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn("unlinked", res.stdout)

    def test_known_rows_and_a_reply_pass(self):
        res = self.run_cli("v1.0.0", ROW_IDF, ROW_FOO_OK, ROW_FIRST_PARTY)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_asked_without_reply_fails_with_no_reply(self):
        res = self.run_cli("v1.0.0", ROW_IDF, ROW_FOO_OK, ROW_FIRST_PARTY, status=ASKED)
        self.assertEqual(res.returncode, 1)
        self.assertIn("no-reply", res.stdout)

    def test_not_asked_fails_with_no_reply(self):
        res = self.run_cli("v1.2.3", ROW_IDF, ROW_FOO_OK, ROW_FIRST_PARTY, status=NOT_ASKED)
        self.assertEqual(res.returncode, 1)
        self.assertIn("no-reply", res.stdout)

    def test_missing_status_line_fails_with_no_reply(self):
        res = self.run_cli("v1.0.0", ROW_IDF, ROW_FOO_OK, ROW_FIRST_PARTY, status="")
        self.assertEqual(res.returncode, 1)
        self.assertIn("no-reply", res.stdout)

    def test_linked_component_without_a_row_is_no_row(self):
        res = self.run_cli("v1.0.0", ROW_IDF, ROW_FIRST_PARTY)
        self.assertEqual(res.returncode, 1)
        self.assertIn("no-row: espressif__foo", res.stdout)

    def test_first_party_component_needs_the_first_party_row(self):
        res = self.run_cli("v1.0.0", ROW_IDF, ROW_FOO_OK)
        self.assertEqual(res.returncode, 1)
        self.assertIn("no-row: main", res.stdout)

    def test_idf_component_maps_to_the_idf_row(self):
        res = self.run_cli("v1.0.0", ROW_FOO_OK, ROW_FIRST_PARTY)
        self.assertEqual(res.returncode, 1)
        self.assertIn("no-row: esp_system -> idf", res.stdout)


class ReleaseCandidate(Case):
    def test_rc_prints_the_findings_as_warnings_and_exits_zero(self):
        res = self.run_cli("v1.0.0-rc.1", ROW_IDF, ROW_FOO_UNKNOWN, ROW_FIRST_PARTY, status=NOT_ASKED)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("WARNING unknown-linked: espressif__foo -> espressif/foo", res.stdout)
        self.assertIn("WARNING no-reply", res.stdout)

    def test_rc_with_a_missing_row_warns(self):
        res = self.run_cli("v0.9.0-rc.12", ROW_IDF, ROW_FIRST_PARTY)
        self.assertEqual(res.returncode, 0)
        self.assertIn("WARNING no-row: espressif__foo", res.stdout)


class Inputs(Case):
    def test_bad_tags_are_usage_errors(self):
        for tag in ("1.0.0", "v1.0", "v1.0.0-rc", "v1.0.0-beta.1", "V1.0.0"):
            res = self.run_cli(tag, ROW_IDF, ROW_FOO_OK, ROW_FIRST_PARTY)
            self.assertEqual(res.returncode, 64, tag)

    def test_missing_tag_is_a_usage_error(self):
        res = subprocess.run([sys.executable, str(SCRIPT), "--build-dir", str(self.dir)],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 64)

    def test_missing_map_is_exit_2(self):
        res = self.run_cli("v1.0.0", ROW_IDF, build=self.build(with_map=False))
        self.assertEqual(res.returncode, 2)

    def test_missing_project_description_is_exit_2(self):
        res = self.run_cli("v1.0.0", ROW_IDF, build=self.build(with_desc=False))
        self.assertEqual(res.returncode, 2)

    def test_map_without_the_archive_section_is_exit_2(self):
        res = self.run_cli("v1.0.0", ROW_IDF, build=self.build(text="nothing useful\n"))
        self.assertEqual(res.returncode, 2)

    def test_missing_licences_file_is_exit_2(self):
        build = self.build()
        res = subprocess.run(
            [sys.executable, str(SCRIPT), "--build-dir", str(build), "--tag", "v1.0.0",
             "--licenses", str(self.dir / "absent.md")], capture_output=True, text=True)
        self.assertEqual(res.returncode, 2)

    def test_json_out_records_the_linked_set(self):
        out = self.dir / "out.json"
        res = self.run_cli("v1.0.0", ROW_IDF, ROW_FOO_OK, ROW_FIRST_PARTY, extra=("--json-out", str(out)))
        self.assertEqual(res.returncode, 0)
        data = json.loads(out.read_text())
        self.assertEqual(sorted(item["component"] for item in data["linked"]), sorted(LINKED))
        self.assertEqual(data["findings"], [])


class Mapping(Case):
    def test_path_row_matches_the_component_directory(self):
        extra = {"esp_iris": component("esp_iris", "/work/third-party/utils/ESP-Iris/components/esp_iris", True)}
        build = self.build(description(extra), map_text(LINKED + ("esp_iris",)))
        path_row = "| third-party/utils/ESP-Iris/components/esp_iris | - [not-in-lock: subtree] | Apache-2.0 | L | permitted |"
        out = self.dir / "map.json"
        res = self.run_cli("v1.0.0", ROW_IDF, ROW_FOO_OK, ROW_FIRST_PARTY, path_row, build=build,
                           extra=("--json-out", str(out)))
        self.assertEqual(res.returncode, 0, res.stdout)
        rows = {item["component"]: item["row"] for item in json.loads(out.read_text())["linked"]}
        self.assertEqual(rows["esp_iris"], "third-party/utils/ESP-Iris/components/esp_iris")

    def test_two_rows_with_one_name_pick_the_locked_version(self):
        old = "| espressif/foo | 0.9.0 | UNKNOWN (old) | none | UNKNOWN: old |"
        res = self.run_cli("v1.0.0", ROW_IDF, old, ROW_FOO_OK, ROW_FIRST_PARTY)
        self.assertEqual(res.returncode, 0, res.stdout)


if __name__ == "__main__":
    unittest.main()
