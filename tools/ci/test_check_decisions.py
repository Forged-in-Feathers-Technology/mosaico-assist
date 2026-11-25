#!/usr/bin/env python3
"""Tests for check_decisions.py. Record-level cases use parsed text and a fake tracked set;
repository-level cases run the script in a throwaway git repository."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_decisions as cd  # noqa: E402

SCRIPT = HERE / "check_decisions.py"
TEMPLATE = HERE.parent.parent / "spikes" / "_decision_template.md"

GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
    GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
)

GOOD = {
    "spike": "03-ha-payloads",
    "requirement": "FND-04",
    "status": "GO",
    "decided": "2026-11-24",
    "reason": "Design B stays the default because its median stayed under budget",
    "fallback": "none",
    "blocking": "none",
    "affects_phases": "[2, 3]",
    "versions": "{idf: 2b10d12, ha: 2026.11.3, fw: abc1234}",
    "numbers": "\n  end_to_first_audio_ms: 1840\n  runs_count: 10\n  heap_free_bytes: 204800",
    "reference_only": "{vendor_wake_latency_ms: 32}",
    "evidence": "\n  - fixtures/timing.json",
    "what_would_change_this": "A median above 2.5 s on a second HA instance.",
}
BODY = "## What was measured\n\nTen runs per utterance.\n"


def render(over=None, drop=(), body=BODY):
    values = dict(GOOD)
    values.update(over or {})
    lines = ["---"]
    for key, value in values.items():
        if key in drop:
            continue
        lines.append("%s:%s" % (key, value if value.startswith("\n") else (" " + value if value else "")))
    lines += ["---", "", body]
    return "\n".join(lines)


def make_ctx(tracked=("spikes/03-ha-payloads/fixtures/timing.json",), root="/repo", scrub_check=None):
    return cd.Context(root, root + "/spikes/03-ha-payloads", set(tracked), scrub_check)


class FakeFS(unittest.TestCase):
    """A real directory tree, but the tracked set is supplied by the test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.rec = self.root / "spikes" / "03-ha-payloads"
        (self.rec / "fixtures").mkdir(parents=True)
        (self.rec / "fixtures" / "timing.json").write_text('{"median_ms": 1840}\n')

    def tearDown(self):
        self.tmp.cleanup()

    def problems(self, text, tracked=("spikes/03-ha-payloads/fixtures/timing.json",), scrub_check=None):
        meta, body, errors = cd.parse_record(text)
        self.assertEqual(errors, [])
        ctx = cd.Context(self.root, self.rec, set(tracked), scrub_check)
        return cd.check_record(meta, body, "03-ha-payloads", ctx)

    def assertRule(self, problems, rule, fragment=""):
        hits = [p for p in problems if "[%s]" % rule in p and fragment in p]
        self.assertTrue(hits, "no [%s] %r in %s" % (rule, fragment, problems))


class Parser(unittest.TestCase):
    def test_flow_and_block_forms_parse_the_same(self):
        flow = "---\na: {x_ms: 1, y_pct: 2.5}\nb: [p, q]\n---\nbody"
        block = "---\na:\n  x_ms: 1\n  y_pct: 2.5\nb:\n  - p\n  - q\n---\nbody"
        self.assertEqual(cd.parse_record(flow)[0], cd.parse_record(block)[0])
        self.assertEqual(cd.parse_record(flow)[0], {"a": {"x_ms": 1, "y_pct": 2.5}, "b": ["p", "q"]})

    def test_comments_quotes_and_scalars(self):
        meta, body, errors = cd.parse_record("---\n# note\na: 'x # not a comment'  # real comment\nb: 1e3\nc: 2026-11-24\n---\nhi\n")
        self.assertEqual(errors, [])
        self.assertEqual(meta, {"a": "x # not a comment", "b": 1000.0, "c": "2026-11-24"})
        self.assertEqual(body, "hi")

    def test_folded_text(self):
        meta, _, errors = cd.parse_record("---\nw: >\n  one line\n  continued\nz: 1\n---\nb")
        self.assertEqual(errors, [])
        self.assertEqual(meta["w"], "one line continued")
        self.assertEqual(meta["z"], 1)

    def test_malformed_front_matter_is_reported_not_raised(self):
        for text in ("no front matter", "---\na: 1\nno close", "---\njust a line\n---\n",
                     "---\na: [1, 2\n---\n", "---\na: 1\na: 2\n---\n", "---\nm: {k}\n---\n"):
            with self.subTest(text=text):
                self.assertTrue(cd.parse_record(text)[2])

    def test_template_has_exactly_the_checked_keys_and_is_rejected_until_edited(self):
        meta, body, errors = cd.parse_record(TEMPLATE.read_text())
        self.assertEqual(errors, [])
        self.assertEqual(set(meta), set(cd.REQUIRED_KEYS) | set(cd.OPTIONAL_KEYS))
        ctx = cd.Context("/repo", "/repo/spikes/x", set(), None)
        problems = cd.check_record(meta, body, "01-resolver", ctx)
        self.assertTrue(any("[placeholder]" in p for p in problems), problems)


class RecordRules(FakeFS):
    def test_good_record_has_no_problems(self):
        self.assertEqual(self.problems(render()), [])

    def test_good_record_also_accepts_the_other_syntax(self):
        text = render({"affects_phases": "\n  - 2", "versions": "\n  idf: 2b10d12\n  ha: 2026.11.3"})
        self.assertEqual(self.problems(text), [])

    def test_empty_numbers_map_fails(self):
        for value in ("{}", "", "[]"):
            with self.subTest(value=value):
                self.assertRule(self.problems(render({"numbers": value})), "required", "numbers")

    def test_missing_numbers_key_fails(self):
        self.assertRule(self.problems(render(drop=("numbers",))), "required", "missing key numbers")

    def test_empty_evidence_fails(self):
        for value in ("[]", ""):
            with self.subTest(value=value):
                self.assertRule(self.problems(render({"evidence": value})), "required", "evidence")

    def test_missing_fallback_when_not_go(self):
        for status in ("GO-WITH-FALLBACK", "NO-GO"):
            for fallback in ("none", "", "TBD", "-"):
                with self.subTest(status=status, fallback=fallback):
                    self.assertRule(self.problems(render({"status": status, "fallback": fallback})), "fallback")

    def test_fallback_named_is_enough(self):
        for status in ("GO-WITH-FALLBACK", "NO-GO"):
            self.assertEqual(self.problems(render({"status": status, "fallback": "REST backend"})), [])

    def test_go_needs_no_fallback_even_when_the_key_is_missing(self):
        self.assertEqual(self.problems(render(drop=("fallback",))), [])

    def test_no_go_without_fallback_allowed_only_for_a_blocking_failure(self):
        for blocking in ("boot-failure", "vibe-mode-lost"):
            with self.subTest(blocking=blocking):
                problems = self.problems(render({"status": "NO-GO", "fallback": "none", "blocking": blocking}))
                self.assertRule(problems, "phase-stop", blocking)
                self.assertFalse([p for p in problems if "[fallback]" in p], problems)

    def test_blocking_on_a_go_record_is_rejected(self):
        self.assertRule(self.problems(render({"blocking": "boot-failure"})), "blocking", "needs status NO-GO")
        self.assertRule(self.problems(render({"status": "GO-WITH-FALLBACK", "fallback": "x", "blocking": "vibe-mode-lost"})),
                        "blocking")

    def test_unknown_blocking_and_status_values(self):
        self.assertRule(self.problems(render({"blocking": "maybe"})), "blocking", "maybe")
        self.assertRule(self.problems(render({"status": "MAYBE"})), "status", "MAYBE")
        self.assertRule(self.problems(render({"status": "go"})), "status")

    def test_numbers_need_a_unit_suffix(self):
        for name in ("latency", "boot_time", "wake_ms_total", "Latency_ms", "ms"):
            with self.subTest(name=name):
                text = render({"numbers": "\n  %s: 5" % name})
                self.assertRule(self.problems(text), "numbers", "unit suffix")

    def test_numbers_accept_each_documented_unit(self):
        for unit in ("ms", "pct", "bytes", "count", "kb", "s", "hz"):
            text = render({"numbers": "\n  thing_%s: 5" % unit})
            self.assertEqual(self.problems(text), [], unit)

    def test_numbers_values_must_be_numbers(self):
        for value in ("fast", "'12'", "true", "[1, 2]"):
            with self.subTest(value=value):
                self.assertRule(self.problems(render({"numbers": "\n  boot_ms: %s" % value})), "numbers", "must be a number")

    def test_vendor_figures_are_rejected_inside_numbers(self):
        for name in ("vendor_latency_ms", "datasheet_current_ma", "estimated_boot_ms", "published_wake_ms"):
            with self.subTest(name=name):
                self.assertRule(self.problems(render({"numbers": "\n  %s: 6" % name})), "numbers", "reference_only")

    def test_same_key_in_numbers_and_reference_only_is_rejected(self):
        text = render({"reference_only": "{boot_ms: 1}", "numbers": "\n  boot_ms: 2"})
        self.assertRule(self.problems(text), "numbers", "both numbers and reference_only")

    def test_reference_only_must_be_a_map(self):
        self.assertRule(self.problems(render({"reference_only": "[1]"})), "reference_only")

    def test_unknown_key_is_a_typo_catch(self):
        self.assertRule(self.problems(render({"fallbak": "REST"})), "required", "unknown key fallbak")

    def test_spike_must_match_directory_and_date_must_parse(self):
        self.assertRule(self.problems(render({"spike": "02-ui-stack"})), "spike")
        self.assertRule(self.problems(render({"decided": "2026-13-45"})), "decided")
        self.assertRule(self.problems(render({"decided": "yesterday"})), "decided")

    def test_affects_phases_and_versions_shapes(self):
        self.assertRule(self.problems(render({"affects_phases": "[two]"})), "affects_phases")
        self.assertRule(self.problems(render({"versions": "[a, b]"})), "versions")

    def test_reason_must_be_one_short_line_without_pipe(self):
        self.assertRule(self.problems(render({"reason": "'a | b'"})), "reason", "pipe")
        self.assertRule(self.problems(render({"reason": "x" * 200})), "reason", "under")

    def test_body_rules(self):
        self.assertRule(self.problems(render(body="")), "body", "empty")
        self.assertRule(self.problems(render(body="line\n" * 101)), "body", "one screen")

    def test_placeholder_left_in_a_value(self):
        self.assertRule(self.problems(render({"what_would_change_this": "<fill me>"})), "placeholder")
        self.assertRule(self.problems(render({"what_would_change_this": "TODO"})), "placeholder")


class EvidenceRules(FakeFS):
    def test_untracked_evidence_fails(self):
        self.assertRule(self.problems(render(), tracked=()), "evidence", "not tracked")

    def test_missing_evidence_fails(self):
        text = render({"evidence": "\n  - fixtures/absent.json"})
        self.assertRule(self.problems(text), "evidence", "does not exist")

    def test_directory_is_not_evidence(self):
        text = render({"evidence": "\n  - fixtures"})
        self.assertRule(self.problems(text), "evidence", "not a file")

    def test_planning_and_local_paths_are_not_evidence(self):
        for path in (".planning/x.md", ".local/dump.bin", "./.local/a"):
            with self.subTest(path=path):
                self.assertRule(self.problems(render({"evidence": "\n  - %s" % path})), "evidence", "not tracked evidence")

    def test_absolute_parent_and_backslash_paths_rejected(self):
        for path in ("/etc/hostname", "../../../etc/hostname", "fixtures\\\\timing.json", "C:/x"):
            with self.subTest(path=path):
                self.assertRule(self.problems(render({"evidence": "\n  - '%s'" % path})), "evidence")

    def test_symlink_out_of_the_repository_rejected(self):
        outside = tempfile.NamedTemporaryFile(delete=False)
        outside.close()
        self.addCleanup(os.unlink, outside.name)
        os.symlink(outside.name, self.rec / "fixtures" / "link.json")
        text = render({"evidence": "\n  - fixtures/link.json"})
        self.assertRule(self.problems(text, tracked=("spikes/03-ha-payloads/fixtures/link.json",)),
                        "evidence", "outside the repository")

    def test_repo_root_relative_path_is_accepted(self):
        (self.root / "docs" / "evidence").mkdir(parents=True)
        (self.root / "docs" / "evidence" / "a.txt").write_text("fine\n")
        text = render({"evidence": "\n  - docs/evidence/a.txt"})
        self.assertEqual(self.problems(text, tracked=("docs/evidence/a.txt",)), [])

    def test_scrub_failure_is_reported_with_line_and_rule_only(self):
        def fake(path):
            return [(3, "ipv4", "matches the ipv4 rule")]
        problems = self.problems(render(), scrub_check=fake)
        self.assertRule(problems, "evidence", "scrub.py --check (1 finding, first at line 3, rule ipv4)")

    def test_image_evidence_skips_the_scrub_check_but_must_be_tracked(self):
        (self.rec / "fixtures" / "shot.png").write_bytes(b"\x89PNG\x00")
        calls = []
        text = render({"evidence": "\n  - fixtures/shot.png"})
        tracked = ("spikes/03-ha-payloads/fixtures/shot.png",)
        self.assertEqual(self.problems(text, tracked=tracked, scrub_check=lambda p: calls.append(p) or []), [])
        self.assertEqual(calls, [])
        self.assertRule(self.problems(text, tracked=()), "evidence", "not tracked")

    def test_git_failure_is_a_problem_not_a_pass(self):
        meta, body, _ = cd.parse_record(render())
        ctx = cd.Context(self.root, self.rec, None, None)
        self.assertRule(cd.check_record(meta, body, "03-ha-payloads", ctx), "evidence", "git failed")


def row(spike, status="pending", fallback="none", reason="not yet decided"):
    return (1, [spike, status, fallback, reason])


class IndexRules(unittest.TestCase):
    def rows(self, *specs):
        return [(i + 10, cells) for i, (_, cells) in enumerate(specs)]

    def meta(self, **over):
        base = {"status": "GO", "fallback": "none", "reason": "because"}
        base.update(over)
        return base

    def test_unsorted_index_fails(self):
        rows = self.rows(row("02-ui-stack"), row("01-resolver"))
        out = cd.check_index(rows, {}, ["01-resolver", "02-ui-stack"], True)
        self.assertTrue([p for p in out if "[index] rows are not sorted" in p], out)

    def test_sorted_index_passes_and_baseline_sorts_after_digits(self):
        rows = self.rows(row("01-resolver"), row("07-web-flasher"), row("baseline"))
        self.assertEqual(cd.check_index(rows, {}, [], True), [])
        rows = self.rows(row("baseline"), row("01-resolver"))
        self.assertTrue(cd.check_index(rows, {}, [], True))

    def test_duplicate_spike_id_fails(self):
        rows = self.rows(row("01-resolver"), row("01-resolver"))
        self.assertTrue([p for p in cd.check_index(rows, {}, [], True) if "duplicate row" in p])

    def test_pending_rejected_in_strict_mode_only(self):
        rows = self.rows(row("01-resolver"))
        self.assertTrue([p for p in cd.check_index(rows, {}, [], False) if "[pending]" in p])
        self.assertEqual(cd.check_index(rows, {}, [], True), [])

    def test_record_may_exist_while_its_row_is_pending(self):
        rows = self.rows(row("01-resolver"))
        self.assertEqual(cd.check_index(rows, {"01-resolver": self.meta()}, ["01-resolver"], True), [])

    def test_row_disagreeing_with_record_fails(self):
        rows = self.rows(row("01-resolver", "GO", "none", "because"))
        recs = {"01-resolver": self.meta()}
        self.assertEqual(cd.check_index(rows, recs, ["01-resolver"], False), [])
        for field, value in (("status", "NO-GO"), ("fallback", "REST"), ("reason", "other")):
            with self.subTest(field=field):
                out = cd.check_index(rows, {"01-resolver": self.meta(**{field: value})}, ["01-resolver"], False)
                self.assertTrue([p for p in out if "[index]" in p], out)

    def test_decided_row_without_record_fails(self):
        rows = self.rows(row("01-resolver", "GO", "none", "because"))
        self.assertTrue([p for p in cd.check_index(rows, {}, [], True) if "does not exist" in p])

    def test_spike_directory_without_row_fails(self):
        out = cd.check_index(self.rows(row("01-resolver")), {}, ["01-resolver", "04-mcp"], True)
        self.assertTrue([p for p in out if "04-mcp has no row" in p], out)

    def test_bad_ids_and_statuses_in_rows(self):
        rows = self.rows(row("Spike One", "MAYBE"))
        out = cd.check_index(rows, {}, [], True)
        self.assertTrue([p for p in out if "not a spike id" in p])
        self.assertTrue([p for p in out if "MAYBE" in p])

    def test_fallback_none_spellings_compare_equal(self):
        rows = self.rows(row("01-resolver", "GO", "none", "because"))
        self.assertEqual(cd.check_index(rows, {"01-resolver": self.meta(fallback="")}, ["01-resolver"], False), [])

    def test_parse_index_reports_ragged_rows_and_missing_table(self):
        self.assertTrue(cd.parse_index("# nothing here\n")[2])
        text = "| spike | status | fallback | reason |\n| --- | --- | --- | --- |\n| a | b | c |\n"
        self.assertTrue(cd.parse_index(text)[2])

    def test_render_rows_sorted_and_pipe_free(self):
        recs = {"04-mcp": {"status": "NO-GO", "fallback": "REST backend", "reason": "no  |  auth\nheader"}}
        rows = cd.render_rows(["baseline", "04-mcp", "01-resolver"], recs)
        self.assertEqual([r.split(" | ")[0] for r in rows], ["| 01-resolver", "| 04-mcp", "| baseline"])
        self.assertEqual(rows[1], "| 04-mcp | NO-GO | REST backend | no / auth header |")
        self.assertEqual(rows[0], "| 01-resolver | pending | none | not yet decided |")


class GitRepo(unittest.TestCase):
    """The script itself, in a real throwaway repository."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.git("init", "-q")
        self.spikes = self.root / "spikes"
        (self.spikes / "03-ha-payloads" / "fixtures").mkdir(parents=True)
        self.evidence = self.spikes / "03-ha-payloads" / "fixtures" / "timing.json"
        self.evidence.write_text('{"median_ms": 1840, "runs_count": 10}\n')
        self.record = self.spikes / "03-ha-payloads" / "DECISION.md"
        self.record.write_text(render())
        (self.spikes / "_decision_template.md").write_text("---\nnot a record\n---\n")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root)] + list(args), check=True, env=GIT_ENV,
                              capture_output=True, text=True)

    def run_check(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), "--spikes", str(self.spikes)] + list(args),
                              capture_output=True, text=True, env=GIT_ENV, cwd=self.tmp.name)

    def commit_all(self):
        self.git("add", "spikes")

    def write_index(self, *args):
        result = self.run_check("--write-index", "--allow-pending", *args)
        self.commit_all()
        return result

    def test_missing_spikes_directory_exits_2(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--spikes", str(self.root / "nope")],
                                capture_output=True, text=True, env=GIT_ENV)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_complete_tree_passes_strict_after_write_index(self):
        self.commit_all()
        self.assertEqual(self.write_index().returncode, 0)  # --allow-pending: the other 7 rows are pending
        index = (self.spikes / "DECISIONS.md").read_text()
        self.assertIn("| 03-ha-payloads | GO | none | Design B stays the default", index)
        allow = self.run_check("--allow-pending")
        self.assertEqual(allow.returncode, 0, allow.stdout)
        strict = self.run_check()
        self.assertEqual(strict.returncode, 1)
        self.assertIn("[pending]", strict.stdout)

    def test_write_index_keeps_preface_and_sorts_rows(self):
        self.commit_all()
        self.write_index()
        text = (self.spikes / "DECISIONS.md").read_text()
        ids = [l.split("|")[1].strip() for l in text.splitlines() if l.startswith("| ") and l[2].isalnum()
               and not l.startswith("| spike")]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(ids), 8)
        edited = text.replace("# Spike decisions", "# Spike decisions (edited)")
        (self.spikes / "DECISIONS.md").write_text(edited)
        self.write_index()
        self.assertIn("(edited)", (self.spikes / "DECISIONS.md").read_text())

    def test_untracked_evidence_fails_with_the_real_git(self):
        self.git("add", "spikes/03-ha-payloads/DECISION.md")      # record staged, evidence not
        self.run_check("--write-index", "--allow-pending")
        result = self.run_check("--allow-pending")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not tracked by git", result.stdout)
        self.git("add", "spikes/03-ha-payloads/fixtures/timing.json")
        self.assertEqual(self.run_check("--allow-pending").returncode, 0)

    def test_evidence_that_would_fail_scrub_check_fails(self):
        planted = "192.168." + "30.9"
        self.evidence.write_text('{"note": "board at %s", "median_ms": 1}\n' % planted)
        self.commit_all()
        self.run_check("--write-index", "--allow-pending")
        self.commit_all()
        result = self.run_check("--allow-pending")
        self.assertEqual(result.returncode, 1)
        self.assertIn("fails scrub.py --check", result.stdout)
        self.assertNotIn(planted, result.stdout)

    def test_record_text_is_scrub_checked_too(self):
        planted = "10.20." + "30.40"
        self.record.write_text(render(body="The HA box is at %s.\n" % planted))
        self.commit_all()
        self.run_check("--write-index", "--allow-pending")
        result = self.run_check("--allow-pending")
        self.assertEqual(result.returncode, 1)
        self.assertIn("[scrub]", result.stdout)
        self.assertNotIn(planted, result.stdout)

    def test_empty_numbers_in_a_real_tree_exit_1(self):
        self.record.write_text(render({"numbers": "{}"}))
        self.commit_all()
        self.run_check("--write-index", "--allow-pending")
        result = self.run_check("--allow-pending")
        self.assertEqual(result.returncode, 1)
        self.assertIn("[required] numbers is empty", result.stdout)

    def test_missing_fallback_in_a_real_tree_exit_1(self):
        self.record.write_text(render({"status": "GO-WITH-FALLBACK", "fallback": "none"}))
        self.commit_all()
        self.run_check("--write-index", "--allow-pending")
        result = self.run_check("--allow-pending")
        self.assertEqual(result.returncode, 1)
        self.assertIn("[fallback]", result.stdout)

    def test_unsorted_index_in_a_real_tree_exit_1(self):
        self.commit_all()
        self.write_index()
        path = self.spikes / "DECISIONS.md"
        lines = path.read_text().split("\n")
        rows = [i for i, l in enumerate(lines) if l.startswith("| 01-resolver") or l.startswith("| 02-ui-stack")]
        lines[rows[0]], lines[rows[1]] = lines[rows[1]], lines[rows[0]]
        path.write_text("\n".join(lines))
        result = self.run_check("--allow-pending")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not sorted", result.stdout)

    def test_unindexed_spike_directory_and_template_dir_skipped(self):
        self.commit_all()
        self.write_index()
        (self.spikes / "08-extra").mkdir()
        (self.spikes / "_template").mkdir()          # `_*` are skipped
        (self.spikes / "common").mkdir()             # not a spike id: ignored
        result = self.run_check("--allow-pending")
        self.assertEqual(result.returncode, 1)
        self.assertIn("08-extra has no row", result.stdout)
        self.assertNotIn("_template", result.stdout)
        self.assertNotIn("common", result.stdout)

    def test_missing_index_file_is_a_problem(self):
        self.commit_all()
        result = self.run_check("--allow-pending")
        self.assertEqual(result.returncode, 1)
        self.assertIn("DECISIONS.md: [index] missing", result.stdout)

    def test_blocking_record_is_reported_as_a_phase_stop(self):
        self.record.write_text(render({"status": "NO-GO", "fallback": "none", "blocking": "boot-failure"}))
        self.commit_all()
        self.run_check("--write-index", "--allow-pending")
        result = self.run_check("--allow-pending")
        self.assertEqual(result.returncode, 1)
        self.assertIn("[phase-stop]", result.stdout)


class CommittedTree(unittest.TestCase):
    def test_the_committed_index_lists_the_planned_spikes_in_order(self):
        text = (HERE.parent.parent / "spikes" / "DECISIONS.md").read_text()
        ids = [r[1][0] for r in cd.parse_index(text)[1]]
        self.assertEqual(ids, ["01-resolver", "02-ui-stack", "03-ha-payloads", "04-mcp", "05-wyoming",
                               "06-wakeword", "07-web-flasher", "baseline"])
        self.assertEqual(tuple(ids), tuple(sorted(cd.PLANNED)))

    def test_committed_tree_passes_with_allow_pending(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--allow-pending"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
