#!/usr/bin/env python3
"""Tests for check_patch_applied.sh, check_lock_unchanged.sh and docker_build.sh's build lock.

Every script is copied into a throwaway tree (tools/ci/ and tools/host/ under a temporary
directory) so that it resolves its tree root there. No test needs docker, a network or
an ESP-IDF checkout: the IDF tree is a tiny git repository with a one-line patch.
"""
import fcntl
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
PATCH_NAME = "esp-idf-release-v6.2-spi2-sct-fix.patch"

GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_GLOBAL="/dev/null",
    GIT_CONFIG_NOSYSTEM="1",
    GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
)
# A developer shell may export these; a test must not depend on them.
for _var in ("IDF_PATH", "MA_LOCAL_DIR", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
    GIT_ENV.pop(_var, None)


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True, env=GIT_ENV).stdout


def run_script(script, *args, cwd=None, env_extra=None):
    env = dict(GIT_ENV)
    env.update(env_extra or {})
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True,
                          cwd=cwd, env=env)


def combined(result):
    return result.stdout + result.stderr


class TreeCase(unittest.TestCase):
    """A scratch tree with the real scripts copied into tools/ci/."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.tree = self.tmp / "tree"
        (self.tree / "tools/ci").mkdir(parents=True)
        for name in ("check_patch_applied.sh", "check_lock_unchanged.sh"):
            shutil.copy(HERE / name, self.tree / "tools/ci" / name)
        self.patch_check = self.tree / "tools/ci/check_patch_applied.sh"
        self.lock_check = self.tree / "tools/ci/check_lock_unchanged.sh"


class PatchLogCases(TreeCase):
    """check_patch_applied.sh, log only (IDF_PATH unset)."""

    def check(self, text):
        log = self.tmp / "build.log"
        if text is not None:
            log.write_text(text, encoding="utf-8")
        return run_script(self.patch_check, str(log))

    def test_applied_passes(self):
        r = self.check("-- [edge_agent] Applied ESP-IDF patch 'spi2_sct_fix'\n"
                       "-- [edge_agent] Applied ESP-IDF patch 'parlio_tx_edge'\n")
        self.assertEqual(r.returncode, 0, combined(r))
        self.assertIn("log alone was checked", combined(r))

    def test_already_applied_passes(self):
        r = self.check("-- [edge_agent] ESP-IDF patch 'spi2_sct_fix' already applied\n")
        self.assertEqual(r.returncode, 0, combined(r))

    def test_skipped_fails(self):
        r = self.check("CMake Warning at tools/cmake/esp_idf_patch.cmake:57 (message):\n"
                       "  [edge_agent] ESP-IDF patch 'spi2_sct_fix' skipped: error: patch failed\n")
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("::error::", combined(r))
        self.assertIn("neither", combined(r))
        self.assertIn("skipped", combined(r))

    def test_failed_to_apply_fails(self):
        r = self.check("CMake Warning at tools/cmake/esp_idf_patch.cmake:50 (message):\n"
                       "  [edge_agent] ESP-IDF patch 'spi2_sct_fix' failed to apply: boom\n")
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("failed to apply", combined(r))

    def test_skipped_after_an_applied_line_still_fails(self):
        # Two configure passes in one log: the first applied it, the second warned.
        r = self.check("-- [edge_agent] Applied ESP-IDF patch 'spi2_sct_fix'\n"
                       "  [edge_agent] ESP-IDF patch 'spi2_sct_fix' skipped: x\n")
        self.assertEqual(r.returncode, 1, combined(r))

    def test_wrapped_warning_still_fails(self):
        # CMake wraps long warnings: the phrase is split across a line break.
        r = self.check("-- [edge_agent] Applied ESP-IDF patch 'spi2_sct_fix'\n"
                       "CMake Warning:\n  [edge_agent] ESP-IDF patch 'spi2_sct_fix'\n"
                       "  skipped: file not found\n")
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("skipped", combined(r))

    def test_other_patch_applied_does_not_count(self):
        r = self.check("-- [edge_agent] Applied ESP-IDF patch 'parlio_tx_edge'\n"
                       "-- [edge_agent] Applied ESP-IDF patch 'usb_iad_desc_size'\n")
        self.assertEqual(r.returncode, 1, combined(r))

    def test_empty_log_fails(self):
        r = self.check("")
        self.assertEqual(r.returncode, 1, combined(r))

    def test_missing_log_fails(self):
        r = self.check(None)
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("not found", combined(r))

    def test_large_log_with_early_match(self):
        # A pipe into `grep -q` under pipefail breaks on big inputs; a file does not.
        filler = "x" * 100 + "\n"
        r = self.check("-- [edge_agent] Applied ESP-IDF patch 'spi2_sct_fix'\n" + filler * 20000)
        self.assertEqual(r.returncode, 0, combined(r))

    def test_no_argument_is_usage_error(self):
        r = run_script(self.patch_check)
        self.assertEqual(r.returncode, 2, combined(r))


class PatchTreeCases(TreeCase):
    """check_patch_applied.sh with IDF_PATH: the log and the tree must both say applied."""

    GOOD_LOG = "-- [edge_agent] Applied ESP-IDF patch 'spi2_sct_fix'\n"

    def setUp(self):
        super().setUp()
        self.idf = self.tmp / "idf"
        self.idf.mkdir()
        git(self.idf, "init", "-q")
        (self.idf / "spi.c").write_text("reserve one link\n", encoding="utf-8")
        git(self.idf, "add", "spi.c")
        git(self.idf, "commit", "-q", "-m", "base")
        (self.idf / "spi.c").write_text("reserve enough links\n", encoding="utf-8")
        patch = git(self.idf, "diff")
        (self.tree / "tools" / PATCH_NAME).write_text(patch, encoding="utf-8")
        git(self.idf, "checkout", "--", "spi.c")
        self.log = self.tmp / "build.log"
        self.log.write_text(self.GOOD_LOG, encoding="utf-8")

    def apply_patch(self):
        git(self.idf, "apply", str(self.tree / "tools" / PATCH_NAME))

    def run_check(self, idf_path=None):
        return run_script(self.patch_check, str(self.log),
                          env_extra={"IDF_PATH": str(idf_path or self.idf)})

    def test_log_and_tree_agree_passes(self):
        self.apply_patch()
        r = self.run_check()
        self.assertEqual(r.returncode, 0, combined(r))
        self.assertIn("reverses cleanly", combined(r))

    def test_log_says_applied_but_tree_unpatched_fails(self):
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("not in the tree", combined(r))

    def test_tree_patched_but_log_says_skipped_fails(self):
        self.apply_patch()
        self.log.write_text("  [edge_agent] ESP-IDF patch 'spi2_sct_fix' skipped: x\n", encoding="utf-8")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))

    def test_idf_path_that_does_not_exist_fails(self):
        r = self.run_check(self.tmp / "no-such-idf")
        self.assertEqual(r.returncode, 1, combined(r))

    def test_patch_file_missing_fails(self):
        self.apply_patch()
        (self.tree / "tools" / PATCH_NAME).unlink()
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("patch file not found", combined(r))


class LockCases(TreeCase):
    """check_lock_unchanged.sh in a throwaway repository."""

    LOCK = ("dependencies:\n"
            "  espressif/esp_codec_dev:\n"
            "    component_hash: aaaa\n"
            "    version: 1.6.2\n"
            "  idf:\n"
            "    source:\n"
            "      type: idf\n"
            "    version: 6.2.0\n"
            "manifest_hash: bbbb\n"
            "target: esp32s31\n"
            "version: 2.0.0\n")

    def setUp(self):
        super().setUp()
        git(self.tree, "init", "-q")
        (self.tree / "README").write_text("x\n", encoding="utf-8")
        git(self.tree, "add", "README", "tools")

    def commit_lock(self, text):
        (self.tree / "dependencies.lock").write_text(text, encoding="utf-8")
        git(self.tree, "add", "dependencies.lock")
        git(self.tree, "commit", "-q", "-m", "lock")

    def run_check(self):
        return run_script(self.lock_check)

    def test_unchanged_passes(self):
        self.commit_lock(self.LOCK)
        r = self.run_check()
        self.assertEqual(r.returncode, 0, combined(r))
        self.assertIn("OK", combined(r))

    def test_changed_version_fails_and_names_the_component(self):
        self.commit_lock(self.LOCK)
        (self.tree / "dependencies.lock").write_text(
            self.LOCK.replace("version: 1.6.2", "version: 1.6.3"), encoding="utf-8")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))
        out = combined(r)
        self.assertIn("::error::", out)
        self.assertIn("component espressif/esp_codec_dev: -    version: 1.6.2", out)
        self.assertIn("component espressif/esp_codec_dev: +    version: 1.6.3", out)

    def test_changed_top_level_line_is_named(self):
        self.commit_lock(self.LOCK)
        (self.tree / "dependencies.lock").write_text(
            self.LOCK.replace("manifest_hash: bbbb", "manifest_hash: cccc"), encoding="utf-8")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("component (manifest_hash):", combined(r))

    def test_added_component_fails(self):
        self.commit_lock(self.LOCK)
        (self.tree / "dependencies.lock").write_text(
            self.LOCK.replace("  idf:\n", "  espressif/new_one:\n    version: 0.1.0\n  idf:\n"),
            encoding="utf-8")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("component espressif/new_one: +  espressif/new_one:", combined(r))

    def test_staged_change_fails(self):
        self.commit_lock(self.LOCK)
        (self.tree / "dependencies.lock").write_text(
            self.LOCK.replace("1.6.2", "1.6.9"), encoding="utf-8")
        git(self.tree, "add", "dependencies.lock")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))

    def test_empty_working_copy_fails(self):
        self.commit_lock(self.LOCK)
        (self.tree / "dependencies.lock").write_text("", encoding="utf-8")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("empty", combined(r))

    def test_empty_committed_lock_fails_even_if_unchanged(self):
        self.commit_lock("")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("empty", combined(r))

    def test_untracked_lock_fails(self):
        (self.tree / "dependencies.lock").write_text(self.LOCK, encoding="utf-8")
        git(self.tree, "commit", "-q", "-m", "base")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("not tracked", combined(r))

    def test_missing_lock_fails(self):
        git(self.tree, "commit", "-q", "-m", "base")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))

    def test_added_to_index_but_not_committed_fails(self):
        git(self.tree, "commit", "-q", "-m", "base")
        (self.tree / "dependencies.lock").write_text(self.LOCK, encoding="utf-8")
        git(self.tree, "add", "dependencies.lock")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("not in HEAD", combined(r))

    def test_deleted_lock_fails(self):
        self.commit_lock(self.LOCK)
        (self.tree / "dependencies.lock").unlink()
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))

    def test_many_changes_are_capped(self):
        big = "dependencies:\n" + "".join(f"  c{i}:\n    version: 1.0.{i}\n" for i in range(40))
        self.commit_lock(big)
        (self.tree / "dependencies.lock").write_text(big.replace("1.0.", "2.0."), encoding="utf-8")
        r = self.run_check()
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("more changed lines", combined(r))
        self.assertEqual(combined(r).count("::error file=dependencies.lock"), 30)


if __name__ == "__main__":
    unittest.main()
