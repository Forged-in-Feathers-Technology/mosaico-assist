#!/usr/bin/env python3
"""Tests for check_licenses.py. Each case writes a small lock and a small LICENSES.md to a
temporary directory, so no case depends on the real inventory."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_licenses as cl  # noqa: E402

SCRIPT = HERE / "check_licenses.py"

LOCK = """dependencies:
  app_claw:
    dependencies:
    - name: espressif/esp-sr
      version: ^2.6
    source:
      path: components/app_claw
      type: local
    version: '*'
  espressif/esp-sr:
    dependencies: []
    source:
      registry_url: https://components.espressif.com/
      type: service
    version: 2.6.1
  espressif/esp-sr-models:
    dependencies: []
    source:
      registry_url: https://components.espressif.com/
      type: service
    version: 1.0.0
  idf:
    source:
      type: idf
    version: 6.2.0
direct_dependencies:
- app_claw
manifest_hash: 00
target: esp32s31
version: 3.0.0
"""

HEADER = (
    "| component | version | licence | source of the statement | redistribution status |\n"
    "| --- | --- | --- | --- | --- |\n")
QUESTION = "Espressif question status: not asked as of 2026-11-24\n"

ROWS = {
    "app_claw": "| app_claw | * | Apache-2.0 | SPDX headers | permitted by the licence |",
    "esp-sr": "| espressif/esp-sr | 2.6.1 | ESPRESSIF MIT (Espressif hardware only) | LICENSE | not confirmed |",
    "models": "| espressif/esp-sr-models | 1.0.0 | MIT | LICENSE | permitted by the licence |",
    "idf": "| idf | 6.2.0 | Apache-2.0 | LICENSE | permitted by the licence |",
}


def table(*rows, question=QUESTION):
    return HEADER + "\n".join(rows) + "\n\n" + question


def run(lock_text, licences_text):
    """Run the checker on temporary files; return the violation rules and the message list."""
    with tempfile.TemporaryDirectory() as tmp:
        lock = Path(tmp) / "dependencies.lock"
        licences = Path(tmp) / "LICENSES.md"
        if lock_text is not None:
            lock.write_text(lock_text)
        if licences_text is not None:
            licences.write_text(licences_text)
        errors, _, _ = cl.check(lock, licences)
    return errors


def rules(errors):
    return sorted({error.split("[", 1)[1].split("]", 1)[0] for error in errors})


class GoodInventory(unittest.TestCase):
    def test_complete_table_passes(self):
        self.assertEqual(run(LOCK, table(*ROWS.values())), [])

    def test_row_order_does_not_matter(self):
        shuffled = [ROWS["idf"], ROWS["models"], ROWS["app_claw"], ROWS["esp-sr"]]
        self.assertEqual(run(LOCK, table(*shuffled)), [])

    def test_backticks_around_names_and_versions_are_accepted(self):
        rows = dict(ROWS)
        rows["esp-sr"] = rows["esp-sr"].replace("espressif/esp-sr |", "`espressif/esp-sr` |").replace("| 2.6.1 |", "| `2.6.1` |")
        self.assertEqual(run(LOCK, table(*rows.values())), [])

    def test_lone_asterisk_version_of_a_local_component(self):
        self.assertEqual(run(LOCK, table(*ROWS.values())), [])


class MissingAndAdjacent(unittest.TestCase):
    def test_removing_one_row_fails_with_missing_row(self):
        for drop in ROWS:
            rows = [row for key, row in ROWS.items() if key != drop]
            errors = run(LOCK, table(*rows))
            self.assertIn("missing-row", rules(errors), drop)

    def test_esp_sr_row_does_not_satisfy_esp_sr_models(self):
        rows = [ROWS["app_claw"], ROWS["esp-sr"], ROWS["idf"]]
        errors = run(LOCK, table(*rows))
        self.assertEqual(rules(errors), ["missing-row"])
        self.assertIn("espressif/esp-sr-models", errors[0])

    def test_models_row_does_not_satisfy_esp_sr(self):
        rows = [ROWS["app_claw"], ROWS["models"], ROWS["idf"]]
        errors = run(LOCK, table(*rows))
        self.assertEqual(rules(errors), ["missing-row"])
        self.assertIn("espressif/esp-sr 2.6.1", errors[0])

    def test_matching_is_case_sensitive(self):
        rows = dict(ROWS)
        rows["esp-sr"] = rows["esp-sr"].replace("espressif/esp-sr ", "Espressif/esp-sr ")
        errors = run(LOCK, table(*rows.values()))
        self.assertEqual(rules(errors), ["missing-row", "unused-row"])

    def test_version_bump_in_the_lock_needs_a_new_row(self):
        bumped = LOCK.replace("version: 2.6.1", "version: 2.6.2")
        errors = run(bumped, table(*ROWS.values()))
        self.assertEqual(rules(errors), ["missing-row", "unused-row"])

    def test_version_prefix_is_not_a_match(self):
        rows = dict(ROWS)
        rows["idf"] = rows["idf"].replace("| 6.2.0 |", "| 6.2 |")
        errors = run(LOCK, table(*rows.values()))
        self.assertEqual(rules(errors), ["missing-row", "unused-row"])


class EmptyAndBroken(unittest.TestCase):
    def test_missing_lock_fails(self):
        errors = run(None, table(*ROWS.values()))
        self.assertIn("lock-missing", rules(errors))

    def test_empty_lock_fails(self):
        self.assertIn("lock-missing", rules(run("", table(*ROWS.values()))))

    def test_lock_with_an_empty_mapping_fails_even_with_no_rows(self):
        errors = run("dependencies:\ndirect_dependencies: []\n", table())
        self.assertIn("lock-missing", rules(errors))

    def test_lock_entry_without_a_version_fails(self):
        broken = LOCK.replace("    version: 6.2.0\n", "")
        self.assertIn("lock-entry", rules(run(broken, table(*ROWS.values()))))

    def test_missing_licenses_file_fails(self):
        self.assertIn("table-missing", rules(run(LOCK, None)))

    def test_table_without_the_header_fails(self):
        self.assertIn("table-missing", rules(run(LOCK, "no table here\n" + QUESTION)))

    def test_blank_licence_cell_fails(self):
        rows = dict(ROWS)
        rows["idf"] = "| idf | 6.2.0 |  | LICENSE | permitted |"
        self.assertEqual(rules(run(LOCK, table(*rows.values()))), ["blank-cell", "missing-row"])

    def test_row_with_the_wrong_number_of_cells_fails(self):
        rows = dict(ROWS)
        rows["idf"] = "| idf | 6.2.0 | Apache-2.0 | LICENSE |"
        self.assertIn("row-shape", rules(run(LOCK, table(*rows.values()))))


class Duplicates(unittest.TestCase):
    def test_duplicate_row_fails(self):
        errors = run(LOCK, table(*ROWS.values(), ROWS["idf"]))
        self.assertEqual(rules(errors), ["duplicate-row"])

    def test_same_name_with_a_different_version_is_an_unused_row(self):
        extra = "| idf | 6.1.0 | Apache-2.0 | LICENSE | permitted |"
        self.assertEqual(rules(run(LOCK, table(*ROWS.values(), extra))), ["unused-row"])


class UnusedAndNotInLock(unittest.TestCase):
    def test_unused_row_is_reported(self):
        extra = "| espressif/gone | 1.0.0 | MIT | LICENSE | permitted |"
        errors = run(LOCK, table(*ROWS.values(), extra))
        self.assertEqual(rules(errors), ["unused-row"])
        self.assertIn("espressif/gone", errors[0])

    def test_marked_row_with_a_reason_is_allowed(self):
        extra = "| gitleaks | 8.30.1 [not-in-lock: build tool, not a dependency] | MIT | LICENSE | tool only |"
        self.assertEqual(run(LOCK, table(*ROWS.values(), extra)), [])

    def test_marker_without_a_reason_fails(self):
        extra = "| gitleaks | 8.30.1 [not-in-lock:] | MIT | LICENSE | tool only |"
        self.assertIn("not-in-lock", rules(run(LOCK, table(*ROWS.values(), extra))))

    def test_marker_on_something_that_is_in_the_lock_fails(self):
        rows = dict(ROWS)
        rows["idf"] = "| idf | 6.2.0 [not-in-lock: believed to be a tool] | Apache-2.0 | LICENSE | permitted |"
        errors = run(LOCK, table(*rows.values()))
        self.assertEqual(rules(errors), ["missing-row", "not-in-lock"])

    def test_marked_row_does_not_satisfy_a_locked_component(self):
        rows = dict(ROWS)
        rows["esp-sr"] = rows["esp-sr"].replace("| 2.6.1 |", "| 2.6.1 [not-in-lock: later] |")
        errors = run(LOCK, table(*rows.values()))
        self.assertIn("not-in-lock", rules(errors))
        self.assertIn("missing-row", rules(errors))


class UnknownDiscipline(unittest.TestCase):
    def test_unknown_licence_must_start_with_unknown(self):
        for cell in ("unknown", "TBD", "n/a", "NOASSERTION", "Apache-2.0 or unknown", "MIT?"):
            rows = dict(ROWS)
            rows["idf"] = "| idf | 6.2.0 | %s | LICENSE | permitted |" % cell
            self.assertEqual(rules(run(LOCK, table(*rows.values()))), ["unknown-licence"], cell)

    def test_unknown_licence_with_the_question_is_allowed(self):
        rows = dict(ROWS)
        rows["idf"] = ("| idf | 6.2.0 | UNKNOWN (no licence file; ask the maintainer) | none read | "
                       "UNKNOWN: not redistributed in phase 1 |")
        self.assertEqual(run(LOCK, table(*rows.values())), [])

    def test_unknown_licence_cannot_be_called_cleared(self):
        rows = dict(ROWS)
        rows["idf"] = "| idf | 6.2.0 | UNKNOWN (no file) | none read | cleared for redistribution |"
        self.assertEqual(rules(run(LOCK, table(*rows.values()))), ["unknown-status"])

    def test_question_line_is_required(self):
        self.assertEqual(rules(run(LOCK, table(*ROWS.values(), question=""))), ["question"])

    def test_question_line_accepts_asked_with_a_date(self):
        text = table(*ROWS.values(), question="Espressif question status: asked 2026-12-01\n")
        self.assertEqual(run(LOCK, text), [])

    def test_question_line_rejects_a_missing_date(self):
        text = table(*ROWS.values(), question="Espressif question status: asked\n")
        self.assertEqual(rules(run(LOCK, text)), ["question"])

    def test_question_line_accepts_asked_and_replied(self):
        text = table(*ROWS.values(),
                     question="Espressif question status: asked 2026-12-02, replied 2026-12-10\n")
        self.assertEqual(run(LOCK, text), [])

    def test_question_line_rejects_a_reply_without_an_asked_date(self):
        for line in ("replied 2026-12-10", "asked 2026-12-02, replied soon", "asked, replied 2026-12-10"):
            text = table(*ROWS.values(), question="Espressif question status: %s\n" % line)
            self.assertEqual(rules(run(LOCK, text)), ["question"], line)


class CommandLine(unittest.TestCase):
    def run_cli(self, lock_text, licences_text):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "dependencies.lock"
            licences = Path(tmp) / "LICENSES.md"
            lock.write_text(lock_text)
            licences.write_text(licences_text)
            return subprocess.run(
                [sys.executable, "-I", str(SCRIPT), "--lock", str(lock), "--licenses", str(licences)],
                capture_output=True, text=True)

    def test_exit_zero_on_a_good_inventory(self):
        result = self.run_cli(LOCK, table(*ROWS.values()))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK (4 locked components, 4 rows)", result.stdout)

    def test_exit_one_with_a_violation_line_when_a_row_is_missing(self):
        result = self.run_cli(LOCK, table(ROWS["app_claw"], ROWS["esp-sr"], ROWS["idf"]))
        self.assertEqual(result.returncode, 1)
        self.assertIn("VIOLATION", result.stdout)
        self.assertIn("[missing-row]", result.stdout)


if __name__ == "__main__":
    unittest.main()
