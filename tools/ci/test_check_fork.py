#!/usr/bin/env python3
"""Tests for check_fork.py. Repository-level cases run the script in a throwaway git repo."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_fork  # noqa: E402

SCRIPT = HERE / "check_fork.py"
ALLOWLIST = HERE / "fork_allowlist.txt"

IDF = "2b10d1278a547f5dc92efbe516144b4ae85f80cb"
CLAW_LINK = "50072775cfa20d7ce25a9b27591d9d7c8b9dbab5"
UTILS_LINK = "be151ae047014e79a9c7ae0092dd203844499003"
BSP_MODULES = "bf64ec0f2ca22acb5aaebe063ec4468565b6fe0a"
BSP_NAND = "841f6245850e84ec210ec1818db148e9c3172e4e"

GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_GLOBAL="/dev/null",
    GIT_CONFIG_NOSYSTEM="1",
    GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
)


def pin_rows(claw_sha, overrides=None, skip=()):
    rows = {
        "esp-mosaico-claw": claw_sha,
        "esp-claw": CLAW_LINK,
        "esp-mosaico-utils": UTILS_LINK,
        "esp-mosaico-bsp (modules)": BSP_MODULES,
        "esp-mosaico-bsp (spi_nand_flash)": BSP_NAND,
        "esp-idf": IDF,
        "container": "sha256:" + "0" * 64,
        "spi2-sct-fix patch base": IDF,
        "esp_board_manager": "~0.6.2",
        "esp-sr": "2.6.1",
    }
    rows.update(overrides or {})
    return [(k, v) for k, v in rows.items() if k not in skip]


def upstream_md(rows, local_edits=(), extra_rows=()):
    lines = ["# UPSTREAM.md", "", "## Pins", "",
             "| component | pin | where enforced |", "| --- | --- | --- |"]
    for component, pin in list(rows) + list(extra_rows):
        lines.append("| %s | %s | test |" % (component, pin))
    lines += ["", "## Do not bump", "", "| component | stays at | reason |",
              "| --- | --- | --- |", "| decoy | x | y |", "",
              "## Local edits to upstream-owned files", "",
              "| path | reason | plan |", "| --- | --- | --- |"]
    for path in local_edits:
        lines.append("| %s | test | 01-02 |" % path)
    return "\n".join(lines) + "\n"


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.allow = check_fork.load_allowlist(ALLOWLIST)

    def test_adjacency_directory_prefix(self):
        allowed = check_fork.path_allowed
        self.assertTrue(allowed("components/ma_memprobe/", self.allow))
        self.assertTrue(allowed("components/ma_memprobe/src/x.c", self.allow))
        self.assertFalse(allowed("components/mar_x/a.c", self.allow))
        self.assertFalse(allowed("components/ma_/a.c", self.allow))
        self.assertFalse(allowed("components/ma_x", self.allow))
        self.assertFalse(allowed("components/other/a.c", self.allow))
        self.assertTrue(allowed("spikes/01-wake/README.md", self.allow))
        self.assertFalse(allowed("spikes-old/README.md", self.allow))
        self.assertFalse(allowed("xspikes/README.md", self.allow))

    def test_exact_entries_match_whole_path_only(self):
        allowed = check_fork.path_allowed
        self.assertTrue(allowed("main/main.c", self.allow))
        self.assertFalse(allowed("main/main.c.orig", self.allow))
        self.assertFalse(allowed("main/main.cpp", self.allow))
        self.assertFalse(allowed("README.md.bak", self.allow))
        self.assertFalse(allowed("sub/main/main.c", self.allow))

    def test_load_allowlist_rejects_unsafe_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("/abs/path", "a/../b", "has space", "star*file.c"):
                f = Path(tmp) / "a.txt"
                f.write_text(bad + "\n")
                with self.assertRaises(ValueError, msg=bad):
                    check_fork.load_allowlist(f)

    def test_load_allowlist_skips_comments_and_blanks(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "a.txt"
            f.write_text("# c\n\n  spikes/  \nREADME.md\n")
            self.assertEqual(check_fork.load_allowlist(f), ["spikes/", "README.md"])

    def test_pin_table_accepts_reordered_rows(self):
        rows = pin_rows("c" * 40)
        pins, errors = check_fork.parse_pin_table(upstream_md(rows))
        self.assertEqual(errors, [])
        pins2, errors2 = check_fork.parse_pin_table(upstream_md(list(reversed(rows))))
        self.assertEqual(errors2, [])
        self.assertEqual(pins, pins2)
        self.assertEqual(len(pins), 10)

    def test_pin_table_rejects_duplicate_row(self):
        text = upstream_md(pin_rows("c" * 40), extra_rows=[("esp-idf", IDF)])
        _, errors = check_fork.parse_pin_table(text)
        self.assertTrue(any("duplicate row for component 'esp-idf'" in e for e in errors), errors)

    def test_pin_table_rejects_blank_cell(self):
        for rows in (pin_rows("c" * 40, {"esp-sr": ""}),):
            _, errors = check_fork.parse_pin_table(upstream_md(rows))
            self.assertTrue(any("blank pin cell" in e for e in errors), errors)
        text = upstream_md(pin_rows("c" * 40)).replace("| esp-sr | 2.6.1 | test |",
                                                       "| esp-sr | 2.6.1 |  |")
        _, errors = check_fork.parse_pin_table(text)
        self.assertTrue(any("blank where enforced cell" in e for e in errors), errors)

    def test_pin_table_rejects_missing_row_and_short_sha(self):
        _, errors = check_fork.parse_pin_table(
            upstream_md(pin_rows("c" * 40, skip=("esp-claw",))))
        self.assertTrue(any("missing row for component 'esp-claw'" in e for e in errors))
        _, errors = check_fork.parse_pin_table(
            upstream_md(pin_rows("c" * 40, {"esp-idf": "2b10d12"})))
        self.assertTrue(any("full 40-character" in e for e in errors))

    def test_pin_table_ignores_other_tables(self):
        pins, _ = check_fork.parse_pin_table(upstream_md(pin_rows("c" * 40)))
        self.assertNotIn("decoy", pins)

    def test_no_table(self):
        pins, errors = check_fork.parse_pin_table("# nothing\n")
        self.assertEqual(pins, {})
        self.assertTrue(errors)

    def test_local_edits_parse(self):
        text = upstream_md(pin_rows("c" * 40), local_edits=[".gitignore", "`README.md`"])
        self.assertEqual(check_fork.parse_local_edits(text), {".gitignore", "README.md"})


class RepoTests(unittest.TestCase):
    """Each test builds a repository shaped like the upstream pin, then drifts it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.git("init", "-q", "-b", "main")
        self.write(".gitignore", "build\n")
        self.write("README.md", "upstream\n")
        self.write("main/main.c", "int main(void){}\n")
        self.write("main/other.c", "x\n")
        self.write("tools/package_firmware.py", "x\n")
        self.write("tools/esp-idf-release-v6.2-spi2-sct-fix.patch",
                   "Subject: x\n\nBase-commit: %s\nBase-branch: x\n" % IDF)
        self.write("components/mosaico_camera_service/idf_component.yml",
                   "dependencies:\n  m:\n    git: https://github.com/esp-mosaico/esp-mosaico-bsp.git\n"
                   "    version: bf64ec0\n    path: p\n")
        self.write("components/mosaic_ui/idf_component.yml",
                   "dependencies:\n  m:\n    git: https://github.com/esp-mosaico/esp-mosaico-bsp.git\n"
                   "    version: bf64ec0\n    path: p\n")
        self.write("boards/esp_mosaico/board_devices.yaml",
                   "dependencies:\n  n:\n    git: https://github.com/esp-mosaico/esp-mosaico-bsp.git\n"
                   "    version: 841f624\n    path: p\n")
        self.git("add", "-A")
        self.git("update-index", "--add", "--cacheinfo",
                 "160000,%s,third-party/esp-claw" % CLAW_LINK)
        self.git("update-index", "--add", "--cacheinfo",
                 "160000,%s,third-party/esp-mosaico-utils" % UTILS_LINK)
        self.git("commit", "-q", "-m", "upstream pin")
        self.pin = self.git("rev-parse", "HEAD").stdout.strip()

    # helpers
    def git(self, *args):
        out = subprocess.run(["git", "-C", str(self.root)] + list(args),
                             capture_output=True, text=True, env=GIT_ENV)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message="ours"):
        # the gitlinks are index-only (no checked-out submodule): keep add -A away from them
        self.git("add", "-A", "--", ".", ":(exclude)third-party")
        self.git("commit", "-q", "-m", message)

    def md(self, **kw):
        rows = pin_rows(kw.pop("claw", self.pin), kw.pop("overrides", None),
                        kw.pop("skip", ()))
        return upstream_md(rows, kw.pop("local_edits", ()), kw.pop("extra_rows", ()))

    def run_check(self, *args):
        out = subprocess.run([sys.executable, str(SCRIPT), "--allowlist", str(ALLOWLIST)]
                             + list(args), cwd=self.root, capture_output=True,
                             text=True, env=GIT_ENV)
        return out.returncode, out.stdout + out.stderr

    def assertRejected(self, rule, fragment=""):
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"VIOLATION .*\[%s\]" % rule)
        self.assertIn(fragment, out)

    def assertAccepted(self):
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)
        self.assertNotIn("VIOLATION", out)

    def commit_ours(self, md=None, local_edits=()):
        self.write("UPSTREAM.md", md if md is not None else self.md(local_edits=local_edits))
        self.commit()

    # cases
    def test_empty_diff_from_pin_is_accepted(self):
        self.write("UPSTREAM.md", self.md())  # uncommitted: HEAD is still the pin
        self.assertAccepted()

    def test_committed_upstream_md_is_accepted(self):
        self.commit_ours()
        self.assertAccepted()

    def test_missing_pin_commit_is_rejected(self):
        self.commit_ours(self.md(claw="a" * 40))
        self.assertRejected("pin-commit", "is not a commit in this repository")

    def test_missing_upstream_md_is_rejected(self):
        self.assertRejected("pin-table", "file is missing")

    def test_blank_pin_cell_is_rejected(self):
        self.commit_ours(self.md(overrides={"esp-sr": ""}))
        self.assertRejected("pin-table", "blank pin cell")

    def test_duplicate_row_is_rejected(self):
        self.commit_ours(self.md(extra_rows=[("esp-claw", CLAW_LINK)]))
        self.assertRejected("pin-table", "duplicate row for component 'esp-claw'")

    def test_reordered_rows_are_accepted(self):
        rows = list(reversed(pin_rows(self.pin)))
        self.commit_ours(upstream_md(rows))
        self.assertAccepted()

    def test_mismatched_submodule_sha_is_rejected(self):
        self.commit_ours(self.md(overrides={"esp-claw": "b" * 40}))
        self.assertRejected("gitlink", "third-party/esp-claw")

    def test_changed_gitlink_is_rejected_by_allowlist(self):
        self.git("update-index", "--cacheinfo", "160000,%s,third-party/esp-claw" % ("d" * 40))
        self.commit_ours()
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertIn("third-party/esp-claw: [allowlist]", out)
        self.assertIn("third-party/esp-claw: [gitlink]", out)

    def test_tracked_planning_path_is_rejected(self):
        self.write(".planning/x", "plan\n")
        self.commit_ours()
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertIn(".planning/x: [tracked-private]", out)

    def test_tracked_local_path_is_rejected(self):
        self.write(".local/dump.bin", "secret\n")
        self.commit_ours()
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertIn(".local/dump.bin: [tracked-private]", out)

    def test_unlisted_path_is_rejected_and_ma_component_is_not(self):
        self.write("components/ma_memprobe/CMakeLists.txt", "x\n")
        self.write("spikes/01/README.md", "x\n")
        self.commit_ours()
        self.assertAccepted()
        self.write("components/mar_x/a.c", "x\n")
        self.write("spikes-old/a.md", "x\n")
        self.write("stray.txt", "x\n")
        self.commit("drift")
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        for path in ("components/mar_x/a.c", "spikes-old/a.md", "stray.txt"):
            self.assertIn("%s: [allowlist]" % path, out)
        self.assertNotIn("components/ma_memprobe", out)

    def test_upstream_owned_edit_must_be_listed(self):
        self.write("README.md", "ours\n")
        self.commit_ours()
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertIn("README.md: [local-edits]", out)
        self.write("UPSTREAM.md", self.md(local_edits=["README.md"]))
        self.commit("list it")
        self.assertAccepted()

    def test_new_file_at_allowlisted_path_needs_no_listing(self):
        self.write("tools/ci/new.py", "x\n")
        self.commit_ours()
        self.assertAccepted()

    def test_deleting_upstream_file_must_be_listed(self):
        self.git("rm", "-q", "main/main.c")
        self.commit_ours()
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertIn("main/main.c: [local-edits]", out)

    def test_vendor_upload_path_returning_is_rejected(self):
        self.write("tools/upload_firmware.py", "changed\n")
        self.write(".github/workflows/build.yml", "changed\n")
        self.commit_ours()
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertIn("tools/upload_firmware.py: [removed-path]", out)
        self.assertIn(".github/workflows/build.yml: [removed-path]", out)

    def test_patch_base_mismatch_is_rejected(self):
        self.commit_ours(self.md(overrides={"esp-idf": "e" * 40}))
        self.assertRejected("patch-base", "esp-idf")

    def test_ignored_dependencies_lock_is_rejected(self):
        self.write(".gitignore", "build\ndependencies.lock\n")
        self.commit_ours(local_edits=[".gitignore"])
        self.assertRejected("ignore-lock", "dependencies.lock")

    def test_bsp_dependency_drift_is_rejected(self):
        self.commit_ours(self.md(overrides={"esp-mosaico-bsp (modules)": "f" * 40}))
        self.assertRejected("bsp-pin", "components/mosaic_ui/idf_component.yml")

    def test_base_option_overrides_the_diff_base(self):
        self.write("README.md", "ours\n")
        self.commit_ours(local_edits=["README.md"])
        head = self.git("rev-parse", "HEAD").stdout.strip()
        rc, out = self.run_check("--base", head)
        self.assertEqual(rc, 0, out)


if __name__ == "__main__":
    unittest.main()
