#!/usr/bin/env python3
"""Tests for the build checks and the build recipe (no docker, network or ESP-IDF needed).

check_patch_applied.sh, check_lock_unchanged.sh, build_manifest.py, the early refusals of
build_inside.sh and the lock, clone and refusal paths of docker_build.sh (run with
--prepare-only, which stops before docker). Every script is copied into a throwaway tree
so that it resolves its tree root there. The IDF tree is a tiny git repository with a
one-line patch; the "main checkout" of the docker_build tests is a temporary repository
with one temporary submodule.
"""
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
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


class ManifestCases(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.build = self.root / "build-ci"
        self.build.mkdir()
        for name, data in (("boot.bin", b"b" * 10), ("app.bin", b"a" * 20), ("ui.bin", b"u" * 30), ("sys.bin", b"s" * 40), ("otadata.bin", b"o" * 8)):
            (self.build / name).write_bytes(data)
        (self.root / "dependencies.lock").write_text("dependencies: {}\n", encoding="utf-8")
        self.flasher = {
            "flash_files": {"0x210000": "app.bin", "0x2000": "boot.bin", "0x9000": "otadata.bin", "0x9e0000": "ui.bin", "0xd00000": "sys.bin"},
            "app": {"offset": "0x210000", "file": "app.bin", "encrypted": "false"},
            "ui_apps": {"offset": "0x9e0000", "file": "ui.bin", "encrypted": "false"},
            "system": {"offset": "0xd00000", "file": "sys.bin", "encrypted": "false"},
        }
        (self.build / "flasher_args.json").write_text(json.dumps(self.flasher), encoding="utf-8")
        (self.build / "project_description.json").write_text(
            json.dumps({"project_name": "Mosaico-Claw", "project_version": "0.8.1", "target": "esp32s31"}), encoding="utf-8")
        self.out = self.root / "m.json"

    def run_manifest(self, *extra):
        return subprocess.run([sys.executable, "-I", str(HERE / "build_manifest.py"), str(self.build),
                               "--out", str(self.out), "--image-digest", "sha256:abc",
                               "--idf-commit", "2b10d12", "--component-manager", "3.1.2", *extra],
                              capture_output=True, text=True)

    def test_manifest_records_inputs_sizes_and_hashes(self):
        r = self.run_manifest()
        self.assertEqual(r.returncode, 0, combined(r))
        m = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(m["image_digest"], "sha256:abc")
        self.assertEqual(m["idf_commit"], "2b10d12")
        self.assertEqual(m["component_manager_version"], "3.1.2")
        self.assertEqual((m["app"]["size"], m["ui_apps"]["size"], m["system"]["size"]), (20, 30, 40))
        self.assertEqual(m["app"]["sha256"], hashlib.sha256(b"a" * 20).hexdigest())
        self.assertEqual(set(m["flash_files"]), {"0x2000", "0x9000", "0x210000", "0x9e0000", "0xd00000"})
        self.assertEqual(m["flash_files"]["0x9000"]["size"], 8)
        self.assertEqual(len(m["dependencies_lock_sha256"]), 64)

    def test_missing_image_file_is_an_error_and_no_manifest_is_written(self):
        (self.build / "ui.bin").unlink()
        r = self.run_manifest()
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("missing", combined(r))
        self.assertFalse(self.out.exists())

    def test_missing_flasher_args_is_an_error(self):
        (self.build / "flasher_args.json").unlink()
        r = self.run_manifest()
        self.assertEqual(r.returncode, 1, combined(r))

    def test_irisfw_is_recorded(self):
        bundle = self.root / "Mosaico-Claw-system-update.irisfw"
        bundle.write_bytes(b"z" * 5)
        r = self.run_manifest("--irisfw", str(bundle))
        self.assertEqual(r.returncode, 0, combined(r))
        self.assertEqual(json.loads(self.out.read_text(encoding="utf-8"))["irisfw"]["size"], 5)


class BuildInsideCases(TreeCase):
    """The refusals of build_inside.sh that come before anything is installed."""

    def setUp(self):
        super().setUp()
        shutil.copy(HERE / "build_inside.sh", self.tree / "tools/ci/build_inside.sh")
        self.script = self.tree / "tools/ci/build_inside.sh"
        self.idf = self.tmp / "idf"
        self.idf.mkdir()
        git(self.idf, "init", "-q")
        (self.idf / "x").write_text("x\n", encoding="utf-8")
        git(self.idf, "add", "x")
        git(self.idf, "commit", "-q", "-m", "not the pinned commit")

    def env(self, **extra):
        """The tree is a temporary one, so the tests name it as the required root; the
        real default is /work (see the cases below)."""
        out = {"MA_BUILD_ROOT_FOR_TESTS": str(self.tree)}
        out.update(extra)
        return out

    def test_wrong_idf_commit_exits_20(self):
        r = run_script(self.script, "build-ci", env_extra=self.env(IDF_PATH=str(self.idf)))
        self.assertEqual(r.returncode, 20, combined(r))
        self.assertIn("expected 2b10d1278a547f5dc92efbe516144b4ae85f80cb", combined(r))
        self.assertFalse((self.tree / "build-ci").exists(), "nothing may be created before the IDF check")

    def test_idf_path_unset_exits_2(self):
        r = run_script(self.script, "build-ci", env_extra=self.env())
        self.assertEqual(r.returncode, 2, combined(r))
        self.assertIn("IDF_PATH", combined(r))

    def test_non_empty_build_dir_exits_22(self):
        (self.tree / "build-ci").mkdir()
        (self.tree / "build-ci" / "old.txt").write_text("x", encoding="utf-8")
        r = run_script(self.script, "build-ci", env_extra=self.env(IDF_PATH=str(self.idf)))
        self.assertEqual(r.returncode, 22, combined(r))
        self.assertIn("not empty", combined(r))

    def test_empty_existing_build_dir_is_allowed_to_reach_the_idf_check(self):
        (self.tree / "build-ci").mkdir()
        r = run_script(self.script, "build-ci", env_extra=self.env(IDF_PATH=str(self.idf)))
        self.assertEqual(r.returncode, 20, combined(r))

    def test_usage_errors_exit_2(self):
        for args in ([], ["/abs"], ["../up"], ["build-ci", "/abs"], ["build-ci", "../p"], ["build-ci", "proj", "extra"]):
            r = run_script(self.script, *args, env_extra=self.env(IDF_PATH=str(self.idf)))
            self.assertEqual(r.returncode, 2, "%r: %s" % (args, combined(r)))

    def test_tree_not_at_work_exits_25_before_anything_else(self):
        # No test override: the temporary tree is not /work, so the script must refuse
        # before it looks at IDF_PATH, the build directory or the network.
        (self.tree / "build-ci").mkdir()
        (self.tree / "build-ci" / "old.txt").write_text("x", encoding="utf-8")
        r = run_script(self.script, "build-ci", env_extra={"IDF_PATH": str(self.idf)})
        self.assertEqual(r.returncode, 25, combined(r))
        out = combined(r)
        for part in (str(self.tree), "not at /work", "manifest_hash", "absolute path", "docker_build.sh"):
            self.assertIn(part, out)
        self.assertNotIn("not empty", out, "the root check must come before the build directory check")
        self.assertNotIn("ESP-IDF commit", out)

    def test_override_is_not_set_by_the_real_callers(self):
        for path in ("tools/host/docker_build.sh", ".github/workflows/ci.yml"):
            text = (HERE.parent.parent / path).read_text(encoding="utf-8")
            self.assertNotIn("MA_BUILD_ROOT_FOR_TESTS", text, path)

    def test_extra_idf_options_reach_the_build_but_not_the_board_manager_step(self):
        # A -D option on a fresh tree makes the board manager bootstrap refuse to run
        # (plans 01-12 and 01-23); the build step is where a build profile is read.
        text = (HERE / "build_inside.sh").read_text(encoding="utf-8")
        self.assertIn('logged idf.py -B "$build_abs" bmgr -c ./boards -b esp_mosaico', text)
        self.assertIn('logged "${idf[@]}" build', text)
        for line in text.splitlines():
            if " bmgr " in line and not line.lstrip().startswith("#"):
                self.assertNotIn("IDF_ARGS", line)
                self.assertNotIn("${idf[@]}", line)

    def test_safe_by_default_check_runs_after_the_build_and_maps_failure_to_26(self):
        # D-17: every product build judges its resolved sdkconfig; a standalone spike project
        # has no such file and is skipped like the lock check.
        text = (HERE / "build_inside.sh").read_text(encoding="utf-8")
        step = text.index('echo "==> Check: safe-by-default resolved sdkconfig"')
        self.assertGreater(step, text.index('logged "${idf[@]}" build'))
        self.assertGreater(step, text.index('echo "==> Check: dependencies.lock unchanged"'))
        self.assertLess(step, text.index("package_iris.sh\" \"$build_abs\""))
        body = text[step:text.index("irisfw_args=()")]
        self.assertIn("check_sdkconfig_safe.py", body)
        self.assertIn('--sdkconfig "$ROOT/sdkconfig"', body)
        self.assertIn("components/app_claw/Kconfig", body)
        for comp in ("ma_memprobe", "ma_face", "ma_presence"):  # D-15 bench diagnostics
            self.assertIn("components/%s/Kconfig" % comp, body)
        self.assertIn('if [[ -n "$PROJECT_DIR" ]]', body)
        self.assertRegex(body, r"safe_rc=\$\?")
        self.assertRegex(body, r"exit 26\b")
        self.assertNotIn("|| true", body)
        self.assertIn("(D-17; exit 26)", text.split("set -euo pipefail")[0], "the header lists exit 26")

    def test_docker_build_runs_the_script_at_work(self):
        text = (HERE.parent / "host/docker_build.sh").read_text(encoding="utf-8")
        self.assertIn('--volume "$SRC:/work" --workdir /work', text)



class DockerBuildCases(unittest.TestCase):
    """docker_build.sh up to the point where docker would start (--prepare-only)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.local = self.tmp / "local"
        # A tiny submodule and a main checkout that uses it, built with real git.
        sub = self.tmp / "sub"
        sub.mkdir()
        git(sub, "init", "-q")
        (sub / "lib.c").write_text("int lib;\n", encoding="utf-8")
        git(sub, "add", "lib.c")
        git(sub, "commit", "-q", "-m", "lib")
        self.main = self.tmp / "main"
        (self.main / "tools/host").mkdir(parents=True)
        git(self.main, "init", "-q")
        shutil.copy(HERE.parent / "host/docker_build.sh", self.main / "tools/host/docker_build.sh")
        (self.main / "CMakeLists.txt").write_text("project(x)\n", encoding="utf-8")
        (self.main / "profile.cmake").write_text("# profile\n", encoding="utf-8")
        git(self.main, "add", "-A")
        git(self.main, "commit", "-q", "-m", "base")
        git(self.main, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "third-party/sub")
        git(self.main, "commit", "-q", "-m", "submodule")
        self.script = self.main / "tools/host/docker_build.sh"
        # These tests must never reach a real docker, even if the script under test is
        # broken: a stub first in PATH records the call and fails.
        self.fakebin = self.tmp / "fakebin"
        self.fakebin.mkdir()
        self.docker_calls = self.tmp / "docker-calls"
        stub = self.fakebin / "docker"
        stub.write_text('#!/bin/sh\necho "$@" >> "%s"\nexit 97\n' % self.docker_calls, encoding="utf-8")
        stub.chmod(0o755)
        self.addCleanup(self.assert_docker_untouched)

    expect_docker = False

    def recording_docker(self, run_status=0):
        """A stub that records every call; `docker run` of the build image exits run_status."""
        self.expect_docker = True
        stub = self.fakebin / "docker"
        stub.write_text(
            '#!/bin/sh\nprintf "%%s\\n" "$*" >> "%s"\n'
            'case "$*" in *"--entrypoint chown"*) exit 0;; "info") exit 0;; esac\n'
            'case "$1" in run) exit %d;; esac\nexit 0\n' % (self.docker_calls, run_status), encoding="utf-8")
        stub.chmod(0o755)

    def assert_docker_untouched(self):
        if not self.expect_docker and self.docker_calls.exists():
            self.fail("docker_build.sh called docker: %s" % self.docker_calls.read_text(encoding="utf-8"))

    def run_build(self, *args):
        return run_script(self.script, *args, cwd=self.main, env_extra={
            "MA_LOCAL_DIR": str(self.local),
            "PATH": "%s:%s" % (self.fakebin, os.environ["PATH"]),
        })

    def test_lock_held_exits_21_before_anything_else(self):
        self.local.mkdir()
        with open(self.local / "build.lock", "w") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r = self.run_build("one", "--prepare-only")
        self.assertEqual(r.returncode, 21, combined(r))
        self.assertIn("build.lock", combined(r))
        self.assertFalse((self.local / "build").exists(), "no clone, no log, no label directory while the lock is held")

    def test_lock_is_released_when_the_build_ends(self):
        self.assertEqual(self.run_build("one", "--prepare-only").returncode, 0)
        self.assertEqual(self.run_build("two", "--prepare-only").returncode, 0)

    def test_prepare_clones_the_commit_with_submodule_and_writes_a_log(self):
        r = self.run_build("one", "--prepare-only")
        self.assertEqual(r.returncode, 0, combined(r))
        src = self.local / "build/one/src"
        self.assertEqual(git(src, "rev-parse", "HEAD").strip(), git(self.main, "rev-parse", "HEAD").strip())
        self.assertTrue((src / "third-party/sub/lib.c").is_file())
        self.assertEqual(git(src, "remote").strip(), "", "the clone must have no remote")
        self.assertTrue((self.local / "build/one.log").is_file())
        self.assertIn("prepared", (self.local / "build/one.log").read_text(encoding="utf-8"))
        self.assertEqual(oct((self.local).stat().st_mode & 0o777), "0o700")

    def test_clone_is_self_contained(self):
        # The container sees only the clone: no alternates pointing at the host checkout
        # (--dissociate) and no hard links to its objects (--no-local).
        self.assertEqual(self.run_build("one", "--prepare-only").returncode, 0)
        src = self.local / "build/one/src"
        for gitdir in (src / ".git", Path(git(src / "third-party/sub", "rev-parse", "--absolute-git-dir").strip())):
            self.assertFalse((gitdir / "objects/info/alternates").exists(), gitdir)
            linked = [str(f) for f in (gitdir / "objects").rglob("*") if f.is_file() and f.stat().st_nlink > 1]
            self.assertEqual(linked, [], "objects hard-linked to another repository")

    def test_uncommitted_changes_are_not_built_and_the_user_is_told(self):
        (self.main / "CMakeLists.txt").write_text("project(changed)\n", encoding="utf-8")
        r = self.run_build("one", "--prepare-only")
        self.assertEqual(r.returncode, 0, combined(r))
        self.assertIn("uncommitted changes", combined(r))
        self.assertEqual((self.local / "build/one/src/CMakeLists.txt").read_text(encoding="utf-8"), "project(x)\n")

    def test_existing_label_exits_23_and_replace_overwrites(self):
        self.assertEqual(self.run_build("one", "--prepare-only").returncode, 0)
        marker = self.local / "build/one/marker"
        marker.write_text("x", encoding="utf-8")
        r = self.run_build("one", "--prepare-only")
        self.assertEqual(r.returncode, 23, combined(r))
        self.assertTrue(marker.exists(), "a refused build must not touch the existing label")
        r = self.run_build("one", "--prepare-only", "--replace")
        self.assertEqual(r.returncode, 0, combined(r))
        self.assertFalse(marker.exists())

    def test_ref_is_resolved_and_a_bad_ref_exits_24(self):
        first = git(self.main, "rev-parse", "HEAD~1").strip()
        r = self.run_build("old", "--prepare-only", "--ref", first)
        self.assertEqual(r.returncode, 0, combined(r))
        self.assertEqual(git(self.local / "build/old/src", "rev-parse", "HEAD").strip(), first)
        r = self.run_build("bad", "--prepare-only", "--ref", "no-such-ref")
        self.assertEqual(r.returncode, 24, combined(r))

    def test_profile_and_project_must_exist_in_the_clone(self):
        r = self.run_build("p1", "--prepare-only", "--profile", "profile.cmake")
        self.assertEqual(r.returncode, 0, combined(r))
        r = self.run_build("p2", "--prepare-only", "--profile", "missing.cmake")
        self.assertEqual(r.returncode, 24, combined(r))
        r = self.run_build("p3", "--prepare-only", "--project", "spikes/none")
        self.assertEqual(r.returncode, 24, combined(r))

    def test_usage_errors_exit_2(self):
        for args in ([], ["bad/label"], ["x", "--bogus"], ["x", "--ref"], ["x", "--profile", "/etc/passwd"],
                     ["x", "--project", "../up"], [".hidden"]):
            r = self.run_build(*args)
            self.assertEqual(r.returncode, 2, "%r: %s" % (args, combined(r)))
        self.assertFalse((self.local / "build").exists())

    def test_docker_command_line(self):
        self.recording_docker()
        r = self.run_build("one", "--profile", "profile.cmake", "--", "-DFOO=bar")
        self.assertEqual(r.returncode, 0, combined(r))
        calls = self.docker_calls.read_text(encoding="utf-8").splitlines()
        run = [c for c in calls if c.startswith("run") and "--entrypoint" not in c]
        chown = [c for c in calls if "--entrypoint chown" in c]
        self.assertEqual(len(run), 1, calls)
        self.assertEqual(len(chown), 1, calls)
        src = str(self.local / "build/one/src")
        line = run[0]
        image = "espressif/idf@sha256:0e714292d8b4e6e75cb42e25461716221448858e125d96dbfea09732964c412d"
        for part in ("--user 0:0", "--volume %s:/work" % src, "--workdir /work",
                     "--volume ma-idf-component-cache:/cache", "--env MA_IMAGE_DIGEST=sha256:0e714292",
                     "--security-opt no-new-privileges"):
            self.assertIn(part, line)
        self.assertTrue(line.endswith("%s bash tools/ci/build_inside.sh build-ci -- -DFOO=bar "
                                      "-DESP_MOSAICO_BUILD_PROFILE=profile.cmake" % image), line)
        self.assertIn("%s:/work %s -R %d:%d /work" % (src, image, os.getuid(), os.getgid()), chown[0])
        self.assertLess(calls.index(run[0]), calls.index(chown[0]), "files must be handed back after the build")

    def test_project_mode_passes_the_project_to_the_container(self):
        (self.main / "spikes/s1").mkdir(parents=True)
        (self.main / "spikes/s1/CMakeLists.txt").write_text("project(s1)\n", encoding="utf-8")
        git(self.main, "add", "spikes")
        git(self.main, "commit", "-q", "-m", "spike")
        self.recording_docker()
        r = self.run_build("sp", "--project", "spikes/s1")
        self.assertEqual(r.returncode, 0, combined(r))
        run = [c for c in self.docker_calls.read_text(encoding="utf-8").splitlines()
               if c.startswith("run") and "--entrypoint" not in c]
        self.assertTrue(run[0].endswith("bash tools/ci/build_inside.sh build-ci spikes/s1"), run[0])

    def test_failed_container_passes_its_status_on_and_still_hands_files_back(self):
        for status in (20, 22, 1):
            self.docker_calls.unlink(missing_ok=True)
            self.recording_docker(run_status=status)
            r = self.run_build("f%d" % status)
            self.assertEqual(r.returncode, status, combined(r))
            self.assertIn("--entrypoint chown", self.docker_calls.read_text(encoding="utf-8"))
            self.assertNotIn("docker_build: OK", combined(r))

    def test_results_are_copied_next_to_the_clone(self):
        # A stub that writes what build_inside.sh would have written into the mounted clone.
        self.expect_docker = True
        stub = self.fakebin / "docker"
        stub.write_text(
            '#!/bin/sh\ncase "$*" in *"--entrypoint chown"*) exit 0;; "info") exit 0;; esac\n'
            'src=""; for a in "$@"; do case "$a" in *:/work) src="${a%%:/work}";; esac; done\n'
            'mkdir -p "$src/build-ci/artifacts"; echo log > "$src/build-ci/build.log"\n'
            'echo m > "$src/build-ci/build-manifest.json"; echo f > "$src/build-ci/flasher_args.json"\n'
            'echo app > "$src/build-ci/artifacts/app.bin"\nexit 0\n', encoding="utf-8")
        stub.chmod(0o755)
        r = self.run_build("res")
        self.assertEqual(r.returncode, 0, combined(r))
        out = self.local / "build/res"
        for name in ("build.log", "build-manifest.json", "flasher_args.json", "app.bin"):
            self.assertTrue((out / name).is_file(), name)

    def test_script_text_pins_the_image_and_grants_no_extra_access(self):
        text = (HERE.parent / "host/docker_build.sh").read_text(encoding="utf-8")
        self.assertIn("0e714292d8b4e6e75cb42e25461716221448858e125d96dbfea09732964c412d", text)
        self.assertNotIn("--device", text)
        self.assertNotIn("--privileged", text)
        self.assertNotIn("--net=host", text)
        self.assertNotIn("--network host", text)
        self.assertNotIn("$HOME", text)
        self.assertNotIn("/home/", text)
        mounts = re.findall(r"(?:--volume|\s-v)\s+(\S+:\S+)", text)
        # clone for the chown, clone for the build, component cache: nothing else
        self.assertEqual(mounts, ['"$SRC:/work"', '"$SRC:/work"', "ma-idf-component-cache:/cache"])
        self.assertIn("no-new-privileges", text)


IRIS_LOCK = HERE / "requirements-iris.lock"
VENDOR_LOCK = REPO / "third-party/esp-mosaico-utils/ESP-Iris/components/esp_iris/tools/requirements.lock"


def lock_pins(path):
    pins = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", line)
        if m:
            pins[re.sub(r"[-_.]+", "-", m.group(1)).lower()] = m.group(2)
    return pins


class IrisLockCases(unittest.TestCase):
    """requirements-iris.lock is the vendor's own set, nothing more, with hashes."""

    def test_every_requirement_has_hashes_and_no_unhashed_line_exists(self):
        blocks = re.split(r"\n(?=[A-Za-z0-9][A-Za-z0-9._-]*==)", IRIS_LOCK.read_text(encoding="utf-8"))
        pins = [b for b in blocks if re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*==", b)]
        self.assertEqual(len(pins), 16)
        for block in pins:
            self.assertRegex(block, r"--hash=sha256:[0-9a-f]{64}", block.splitlines()[0])
        self.assertNotRegex(IRIS_LOCK.read_text(encoding="utf-8"), r"(?m)^(-e|git\+|https?://)")

    @unittest.skipUnless(VENDOR_LOCK.is_file(), "the esp-mosaico-utils submodule is not checked out")
    def test_versions_are_exactly_the_vendor_lock_for_python_3_11_and_up(self):
        vendor = {}
        for line in VENDOR_LOCK.read_text(encoding="utf-8").splitlines():
            m = re.match(r'([A-Za-z0-9_.-]+)==(\S+)(?: ; (.*))?$', line.strip())
            if not m:
                continue
            name, version, marker = m.groups()
            if marker and ('python_version < "3.10"' in marker or 'python_version < "3.11"' in marker):
                continue
            vendor[re.sub(r"[-_.]+", "-", name).lower()] = version
        self.assertEqual(lock_pins(IRIS_LOCK), vendor)

    def test_the_input_file_names_the_same_packages(self):
        pins = {}
        for line in (HERE / "requirements-iris.in").read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                name, version = line.strip().split("==")
                pins[re.sub(r"[-_.]+", "-", name).lower()] = version
        self.assertEqual(pins, lock_pins(IRIS_LOCK))


class IsolationCases(unittest.TestCase):
    """iris_isolation.py with a throwaway isolated directory that holds one fake package."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.deps = self.tmp / "deps"
        (self.deps / "idna-3.19.dist-info").mkdir(parents=True)
        (self.deps / "idna-3.19.dist-info/METADATA").write_text(
            "Metadata-Version: 2.1\nName: idna\nVersion: 3.19\n", encoding="utf-8")
        (self.deps / "idna").mkdir()
        (self.deps / "idna/__init__.py").write_text("", encoding="utf-8")
        self.lock = self.tmp / "l.lock"
        self.lock.write_text("idna==3.19 \\\n    --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8")

    def run_iso(self, *args, pythonpath=None):
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        if pythonpath:
            env["PYTHONPATH"] = str(pythonpath)
        return subprocess.run([sys.executable, str(HERE / "iris_isolation.py"), *args],
                              capture_output=True, text=True, env=env)

    def test_main_view_passes_when_the_directory_is_not_on_the_path(self):
        r = self.run_iso("snapshot", str(self.lock), str(self.deps), "--view", "main")
        self.assertEqual(r.returncode, 0, combined(r))

    def test_main_view_fails_when_the_isolated_copy_shadows(self):
        r = self.run_iso("snapshot", str(self.lock), str(self.deps), "--view", "main", pythonpath=self.deps)
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("resolves into the isolated directory", combined(r))
        self.assertIn("idna", combined(r))

    def test_vendor_view_needs_the_pinned_version_from_the_directory(self):
        ok = self.run_iso("snapshot", str(self.lock), str(self.deps), "--view", "vendor", pythonpath=self.deps)
        self.assertEqual(ok.returncode, 0, combined(ok))
        self.assertEqual(json.loads(ok.stdout)["idna"]["version"], "3.19")
        missing = self.run_iso("snapshot", str(self.lock), str(self.deps), "--view", "vendor")
        self.assertEqual(missing.returncode, 1, combined(missing))
        self.lock.write_text("idna==3.20 \\\n    --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8")
        wrong = self.run_iso("snapshot", str(self.lock), str(self.deps), "--view", "vendor", pythonpath=self.deps)
        self.assertEqual(wrong.returncode, 1, combined(wrong))
        self.assertIn("lock has 3.20", combined(wrong))

    def test_same_detects_a_changed_environment(self):
        a = self.tmp / "a.json"
        b = self.tmp / "b.json"
        a.write_text(json.dumps({"idna": {"version": "3.20"}}), encoding="utf-8")
        b.write_text(json.dumps({"idna": {"version": "3.20"}}), encoding="utf-8")
        self.assertEqual(self.run_iso("same", str(a), str(b)).returncode, 0)
        b.write_text(json.dumps({"idna": {"version": "3.19"}}), encoding="utf-8")
        r = self.run_iso("same", str(a), str(b))
        self.assertEqual(r.returncode, 1, combined(r))
        self.assertIn("idna changed", combined(r))

    def test_bad_input_exits_2(self):
        self.assertEqual(self.run_iso().returncode, 2)
        self.assertEqual(self.run_iso("snapshot", str(self.tmp / "none.lock"), str(self.deps)).returncode, 2)
        empty = self.tmp / "empty.lock"
        empty.write_text("# nothing\n", encoding="utf-8")
        self.assertEqual(self.run_iso("snapshot", str(empty), str(self.deps)).returncode, 2)


class PackageIrisCases(TreeCase):
    """package_iris.sh with a stub `python`: no pip, no network, no vendor tool."""

    def setUp(self):
        super().setUp()
        for name in ("package_iris.sh", "iris_isolation.py", "requirements-iris.lock"):
            shutil.copy(HERE / name, self.tree / "tools/ci" / name)
        (self.tree / "tools/package_irisfw.py").write_text("# stub target, never run\n", encoding="utf-8")
        self.script = self.tree / "tools/ci/package_iris.sh"
        self.deps = self.tmp / "iris-deps"
        self.build = self.tmp / "build"
        self.build.mkdir()
        self.calls = self.tmp / "calls"
        fakebin = self.tmp / "fakebin"
        fakebin.mkdir()
        stub = fakebin / "python"
        stub.write_text(
            "#!/bin/sh\n"
            'echo "PYTHONPATH=${PYTHONPATH-unset} :: $*" >> "%(calls)s"\n'
            'case "$*" in\n'
            '  *"-m pip install"*)\n'
            '    [ "$STUB_PIP_FAIL" = 1 ] && exit 6\n'
            '    [ "$STUB_ALTER" = install ] && touch "$STUB_MARK"\n'
            '    mkdir -p "$STUB_DEPS"; exit 0;;\n'
            '  *"--view vendor"*) echo "{}"; exit 0;;\n'
            '  *"--view main"*) if [ -e "$STUB_MARK" ]; then echo \'{"idna":{"version":"2"}}\'; else echo \'{"idna":{"version":"1"}}\'; fi; exit 0;;\n'
            '  *package_irisfw.py*) [ "$STUB_ALTER" = package ] && touch "$STUB_MARK"; exit "${STUB_PACKAGE_STATUS:-0}";;\n'
            'esac\n'
            'exec "%(real)s" "$@"\n' % {"calls": self.calls, "real": sys.executable}, encoding="utf-8")
        stub.chmod(0o755)
        self.fakebin = fakebin

    def run_package(self, build=None, **env):
        extra = {"PATH": "%s:%s" % (self.fakebin, os.environ["PATH"]), "MA_IRIS_DEPS_DIR": str(self.deps),
                 "STUB_DEPS": str(self.deps), "STUB_PIP_FAIL": "0", "STUB_ALTER": "no",
                 "STUB_MARK": str(self.tmp / "altered")}
        extra.update({k: str(v) for k, v in env.items()})
        return run_script(self.script, str(build or self.build), env_extra=extra)

    def call_lines(self):
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []

    def test_success_installs_with_hashes_and_uses_the_directory_only_for_the_packaging_step(self):
        r = self.run_package()
        self.assertEqual(r.returncode, 0, combined(r))
        lines = self.call_lines()
        install = [l for l in lines if "-m pip install" in l]
        self.assertEqual(len(install), 1)
        for flag in ("--require-hashes", "--only-binary :all:", "--no-deps", "--target %s" % self.deps,
                     "-r %s" % (self.tree / "tools/ci/requirements-iris.lock")):
            self.assertIn(flag, install[0])
        self.assertTrue(install[0].startswith("PYTHONPATH=unset"), "the install must not see the directory: " + install[0])
        with_path = [l for l in lines if l.startswith("PYTHONPATH=%s" % self.deps)]
        self.assertEqual(len(with_path), 2, lines)
        self.assertTrue(any("--view vendor" in l for l in with_path))
        self.assertTrue(any("package_irisfw.py --build-dir %s" % self.build in l for l in with_path))
        for line in lines:
            if "--view main" in line or "same" in line.split("::")[1].split():
                self.assertTrue(line.startswith("PYTHONPATH=unset"), "main view with the directory on the path: " + line)
        report = json.loads((self.build / "iris-isolation.json").read_text(encoding="utf-8"))
        self.assertTrue(report["build_environment_unchanged"])

    def test_a_packaging_failure_fails_the_script_and_leaves_no_report(self):
        r = self.run_package(STUB_PACKAGE_STATUS=5)
        self.assertEqual(r.returncode, 5, combined(r))
        self.assertNotIn("package_iris: OK", combined(r))
        self.assertFalse((self.build / "iris-isolation.json").exists())

    def test_a_changed_build_environment_fails_after_the_install_and_after_packaging(self):
        after_install = self.run_package(STUB_ALTER="install")
        self.assertEqual(after_install.returncode, 1, combined(after_install))
        self.assertIn("changed in the build environment", combined(after_install))
        self.assertFalse([l for l in self.call_lines() if "package_irisfw.py" in l], "packaging must not start")
        shutil.rmtree(self.deps)
        self.calls.unlink()
        (self.tmp / "altered").unlink()
        after_package = self.run_package(STUB_ALTER="package")
        self.assertEqual(after_package.returncode, 1, combined(after_package))
        self.assertIn("changed in the build environment", combined(after_package))
        self.assertFalse((self.build / "iris-isolation.json").exists())

    def test_an_install_failure_fails_and_packaging_never_starts(self):
        r = self.run_package(STUB_PIP_FAIL=1)
        self.assertEqual(r.returncode, 6, combined(r))
        self.assertFalse([l for l in self.call_lines() if "package_irisfw.py" in l])

    def test_a_used_directory_exits_22_before_any_install(self):
        self.deps.mkdir()
        (self.deps / "x").write_text("x", encoding="utf-8")
        r = self.run_package()
        self.assertEqual(r.returncode, 22, combined(r))
        self.assertEqual(self.call_lines(), [])

    def test_usage_and_unsafe_directories_exit_2(self):
        self.assertEqual(run_script(self.script, "relative").returncode, 2)
        self.assertEqual(run_script(self.script).returncode, 2)
        inside = self.run_package(MA_IRIS_DEPS_DIR=self.tree / "deps")
        self.assertEqual(inside.returncode, 2, combined(inside))
        self.assertEqual(self.run_package(MA_IRIS_DEPS_DIR="relative").returncode, 2)
        self.assertEqual(self.call_lines(), [])


class BuildInsideIrisCases(unittest.TestCase):
    """build_inside.sh hands packaging to package_iris.sh and cannot swallow its failure."""

    text = (HERE / "build_inside.sh").read_text(encoding="utf-8")

    def test_packaging_goes_through_package_iris_and_not_directly_to_the_vendor_tool(self):
        code = [l for l in self.text.splitlines() if not l.strip().startswith("#")]
        self.assertFalse([l for l in code if "package_irisfw.py" in l and "package_iris.sh" not in l and "echo" not in l],
                         "package_irisfw.py must only run inside package_iris.sh")
        calls = [l for l in code if "package_iris.sh" in l]
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0].strip(), '"$ROOT/tools/ci/package_iris.sh" "$build_abs"')

    def test_set_e_is_on_and_nothing_wraps_the_call(self):
        self.assertIn("set -euo pipefail", self.text)
        lines = self.text.splitlines()
        index = next(i for i, l in enumerate(lines) if l.strip() == '"$ROOT/tools/ci/package_iris.sh" "$build_abs"')
        before = [l.strip() for l in lines[:index] if l.strip() and not l.strip().startswith("#")]
        self.assertEqual(before[-1], 'if [[ -z "$PROJECT_DIR" ]]; then', "only the product-build condition may enclose the call")
        after_set_e = "\n".join(lines[next(i for i, l in enumerate(lines) if l.startswith("set +eu")) + 3:index])
        self.assertNotIn("set +e", after_set_e, "errexit must be on again at the packaging step")
        self.assertNotIn("|| true", lines[index])
        self.assertNotIn("| tee", lines[index])


class LockHonouredCases(unittest.TestCase):
    """check_lock_honoured.sh and cm_seed.py (plan 01-18): the lock must not be re-solved."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def check(self, text, *args):
        log = self.tmp / "build.log"
        log.write_text(text, encoding="utf-8")
        return run_script(HERE / "check_lock_honoured.sh", str(log), *args)

    def test_a_clean_build_log_passes(self):
        result = self.check("NOTE: Processing 143 dependencies:\n")
        self.assertEqual(result.returncode, 0, combined(result))

    def test_every_resolve_notice_fails(self):
        for line in ("NOTE: Direct dependencies have changed, solving dependencies.",
                     "NOTE: Dependencies lock doesn't exist, solving dependencies.",
                     'NOTE: Optional dependency "x" of "y" is not present in the lock file, solving dependencies.'):
            result = self.check(f"a\n{line}\nb\n")
            self.assertEqual(result.returncode, 1, line)
            self.assertIn("re-solved", combined(result))

    def test_only_the_part_after_the_start_byte_counts(self):
        bmgr = "NOTE: Dependencies lock doesn't exist, solving dependencies.\n"
        result = self.check(bmgr + "NOTE: Processing 143 dependencies:\n", str(len(bmgr.encode())))
        self.assertEqual(result.returncode, 0, combined(result))
        self.assertEqual(self.check(bmgr, "0").returncode, 1)

    def test_usage_errors_exit_2(self):
        self.assertEqual(run_script(HERE / "check_lock_honoured.sh").returncode, 2)
        self.assertEqual(self.check("x", "abc").returncode, 2)

    def test_refresh_writes_only_the_keys_the_manifests_use(self):
        manifest = self.tmp / "components/a/idf_component.yml"
        manifest.parent.mkdir(parents=True)
        manifest.write_text("dependencies:\n  b:\n    rules:\n      - if: $CONFIG{FOO} == True && $CONFIG{HIDDEN} == 1\n", encoding="utf-8")
        unused = self.tmp / "spikes/s/idf_component.yml"
        unused.parent.mkdir(parents=True)
        unused.write_text("rules:\n  - if: $CONFIG{SPIKE_ONLY} == True\n", encoding="utf-8")
        sdk = self.tmp / "sdkconfig.json"
        sdk.write_text(json.dumps({"FOO": True, "UNRELATED": 5, "SPIKE_ONLY": True}), encoding="utf-8")
        seed = self.tmp / "seed.json"
        result = subprocess.run([sys.executable, "-I", str(HERE / "cm_seed.py"), "refresh", "--root", str(self.tmp),
                                 "--seed", str(seed), "--sdkconfig-json", str(sdk)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, combined(result))
        self.assertEqual(json.loads(seed.read_text(encoding="utf-8")), {"FOO": True})
        self.assertIn("HIDDEN", result.stderr)

    def test_the_committed_seed_covers_every_key_the_local_manifests_use(self):
        sys.path.insert(0, str(HERE))
        try:
            import cm_seed
        finally:
            sys.path.pop(0)
        seed = json.loads((HERE / "cm_seed_sdkconfig.json").read_text(encoding="utf-8"))
        for key, users in cm_seed.referenced_keys(REPO).items():
            if any(u.startswith(("main/", "components/")) for u in users):
                self.assertIn(key, seed, f"{key} is used by {users[0]}: refresh tools/ci/cm_seed_sdkconfig.json")

    def test_build_inside_seeds_before_the_build_and_checks_after_it(self):
        text = (HERE / "build_inside.sh").read_text(encoding="utf-8")
        code = [l.strip() for l in text.splitlines() if not l.strip().startswith("#")]
        seed = next(i for i, l in enumerate(code) if "cm_seed_sdkconfig.json" in l and l.startswith("cp "))
        build = next(i for i, l in enumerate(code) if l == 'logged "${idf[@]}" build' and i > seed)
        check = next(i for i, l in enumerate(code) if "check_lock_honoured.sh" in l and l.startswith('"$ROOT'))
        self.assertLess(seed, build)
        self.assertLess(build, check)
        self.assertIn('"$log" "$build_log_start"', code[check])


if __name__ == "__main__":
    unittest.main()
