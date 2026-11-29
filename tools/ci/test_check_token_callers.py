#!/usr/bin/env python3
"""Tests for check_token_callers.py: the real tree, and synthetic trees built in temp dirs."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SCRIPT = HERE / "check_token_callers.py"
CALL = "    err = ma_ha_cfg_copy_token(buf, sizeof(buf));\n"
DECL = "esp_err_t ma_ha_cfg_copy_token(char *out, size_t cap);\n"
DEF = "esp_err_t ma_ha_cfg_copy_token(char *out, size_t cap) { return 0; }\n"
# The smallest tree the gate accepts: the definition and the two required readers (WR-01).
BASELINE = {
    "components/ma_ha_cfg/include/ma_ha_cfg.h": DECL,
    "components/ma_ha_cfg/ma_ha_cfg.c": '#define NS "ma_ha"\n' + DEF,
    "components/ma_ha_link/ma_ha_link.c": CALL,
    "components/ma_ha_tools/ma_ha_mcp_client.c": CALL,
}


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)


class TreeCase(unittest.TestCase):
    BASELINE = True

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        if self.BASELINE:
            for rel, body in BASELINE.items():
                self.put(rel, body)

    def put(self, rel, body):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def check(self):
        return run("--root", str(self.root))


class SyntheticTree(TreeCase):
    def test_the_baseline_tree_is_clean(self):
        res = self.check()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn("none", res.stdout)

    def test_call_outside_the_allowlist_is_a_finding(self):
        self.put("components/ma_agent/ma_agent.c", "void f(void) {\n" + CALL + "}\n")
        res = self.check()
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn("components/ma_agent/ma_agent.c: [token-reader] ma_ha_cfg_copy_token "
                      "called outside the allowed files", res.stdout)
        self.assertNotIn("sizeof(buf)", res.stdout)  # never the line content

    def test_the_mcp_client_is_allowed_other_ha_tools_files_are_not(self):
        self.put("components/ma_ha_tools/ma_ha_mcp_client.c", CALL)
        self.assertEqual(self.check().returncode, 0)
        self.put("components/ma_ha_tools/ma_ha_tools_cap.c", CALL)
        res = self.check()
        self.assertEqual(res.returncode, 1)
        self.assertIn("components/ma_ha_tools/ma_ha_tools_cap.c: [token-reader]", res.stdout)
        self.assertNotIn("ma_ha_mcp_client.c: [token-reader]", res.stdout)

    def test_cfg_link_and_link_test_are_allowed(self):
        self.put("components/ma_ha_link/ma_ha_link_test.c", CALL)
        res = self.check()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("components/ma_ha_link/ma_ha_link.c", res.stdout)
        self.assertIn("components/ma_ha_link/ma_ha_link_test.c", res.stdout)

    def test_a_sibling_directory_of_the_allowed_one_is_not_allowed(self):
        self.put("components/ma_ha_cfg_extra/x.c", CALL)
        res = self.check()
        self.assertEqual(res.returncode, 1)
        self.assertIn("components/ma_ha_cfg_extra/x.c: [token-reader]", res.stdout)

    def test_comments_and_strings_are_not_calls(self):
        self.put("components/ma_agent/ma_agent.c",
                 "/* never call ma_ha_cfg_copy_token here\n   even across lines */\n"
                 "// ma_ha_cfg_copy_token is for the link only\n"
                 "const char *s = \"ma_ha_cfg_copy_token(\";\n"
                 "char c = '\\''; const char *t = \"quote \\\" ma_ha_cfg_copy_token\";\n"
                 "int x = 1; // trailing ma_ha_cfg_copy_token\n")
        res = self.check()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_a_call_after_a_comment_or_string_on_the_same_line_is_found(self):
        self.put("components/ma_agent/a.c",
                 "const char *s = \"x\"; ma_ha_cfg_copy_token(b, n);\n")
        self.put("components/ma_agent/b.c", "/* note */ ma_ha_cfg_copy_token(b, n);\n")
        res = self.check()
        self.assertEqual(res.returncode, 1)
        self.assertIn("components/ma_agent/a.c: [token-reader]", res.stdout)
        self.assertIn("components/ma_agent/b.c: [token-reader]", res.stdout)

    def test_taking_the_address_is_a_finding(self):
        self.put("components/ma_agent/ma_agent.c", "fn_t f = ma_ha_cfg_copy_token;\n")
        res = self.check()
        self.assertEqual(res.returncode, 1)
        self.assertIn("components/ma_agent/ma_agent.c: [token-reader]", res.stdout)

    def test_a_longer_identifier_is_not_the_symbol(self):
        self.put("components/ma_agent/ma_agent.c", "ma_ha_cfg_copy_token_len(); my_ma_ha_cfg_copy_token();\n")
        self.assertEqual(self.check().returncode, 0)

    def test_header_under_main_is_scanned(self):
        self.put("main/x.h", "static inline void g(void) {" + CALL.strip() + "}\n")
        res = self.check()
        self.assertEqual(res.returncode, 1)
        self.assertIn("main/x.h: [token-reader]", res.stdout)

    def test_lua_call_is_a_finding(self):
        self.put("components/ma_agent/skills/x.lua", "local t = ma_ha_cfg_copy_token()\n")
        res = self.check()
        self.assertEqual(res.returncode, 1)
        self.assertIn("components/ma_agent/skills/x.lua: [token-reader]", res.stdout)

    def test_lua_comments_and_strings_are_not_calls(self):
        self.put("components/ma_agent/skills/x.lua",
                 "-- ma_ha_cfg_copy_token\n"
                 "--[[ ma_ha_cfg_copy_token\n still comment ]]\n"
                 "--[==[ ma_ha_cfg_copy_token ]] still ]==]\n"
                 "local a = \"ma_ha_cfg_copy_token\"\n"
                 "local b = 'it\\'s ma_ha_cfg_copy_token'\n"
                 "local c = [[ma_ha_cfg_copy_token]]\n"
                 "local d = [=[ma_ha_cfg_copy_token]=]\n")
        res = self.check()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_other_suffixes_and_other_top_dirs_are_out_of_scope(self):
        self.put("components/ma_agent/notes.md", CALL)
        self.put("spikes/x/y.c", CALL)
        self.put("tools/z.c", CALL)
        self.assertEqual(self.check().returncode, 0)

    def test_cpp_cc_and_hpp_readers_are_scanned(self):
        for rel in ("components/ma_agent/x.cpp", "components/ma_agent/y.cc", "main/z.hpp"):
            with self.subTest(rel=rel):
                self.put(rel, "void f() {\n" + CALL + "}\n")
                res = self.check()
                self.assertEqual(res.returncode, 1, res.stdout)
                self.assertIn(rel + ": [token-reader]", res.stdout)
                (self.root / rel).unlink()

    def test_a_cpp_comment_is_not_a_call(self):
        self.put("components/ma_agent/x.cpp", "// ma_ha_cfg_copy_token\n/* ma_ha_cfg_copy_token */\n")
        self.assertEqual(self.check().returncode, 0)

    def test_a_direct_nvs_read_of_the_ha_namespace_is_a_finding(self):
        self.put("components/ma_agent/steal.c",
                 "void f(void) {\n    nvs_handle_t h;\n    nvs_open(\"ma_ha\", NVS_READONLY, &h);\n"
                 "    nvs_get_str(h, \"token\", buf, &len);\n}\n")
        res = self.check()
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn('components/ma_agent/steal.c: [token-namespace] NVS namespace "ma_ha" named outside '
                      "components/ma_ha_cfg/", res.stdout)
        self.assertNotIn("nvs_get_str", res.stdout)   # never the line content

    def test_the_namespace_behind_a_macro_or_in_lua_or_cpp_is_a_finding(self):
        cases = {"main/ns.h": '#define HA_NS "ma_ha"\n',
                 "components/ma_agent/skills/x.lua": 'local ns = "ma_ha"\n',
                 "components/ma_agent/x.cpp": 'auto ns = "ma_ha";\n',
                 "components/ma_agent/y.lua": "local ns = [=[ma_ha]=]\n",
                 "components/ma_agent/z.lua": "local ns = 'ma_ha'\n"}
        for rel, body in cases.items():
            with self.subTest(rel=rel):
                self.put(rel, body)
                res = self.check()
                self.assertEqual(res.returncode, 1, res.stdout)
                self.assertIn(rel + ": [token-namespace]", res.stdout)
                (self.root / rel).unlink()

    def test_the_namespace_in_a_comment_or_a_longer_literal_is_not_a_finding(self):
        self.put("components/ma_agent/a.c",
                 '/* stored under "ma_ha" by ma_ha_cfg */\n// "ma_ha"\n'
                 'static const char *TAG = "ma_ha_link"; const char *t = "x\\"ma_ha";\n')
        self.put("components/ma_agent/b.lua", '-- "ma_ha"\n--[[ "ma_ha" ]]\nlocal s = "ma_ha_x"\n')
        res = self.check()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_ma_ha_cfg_itself_may_name_the_namespace(self):
        self.assertIn('"ma_ha"', (self.root / "components/ma_ha_cfg/ma_ha_cfg.c").read_text())
        self.assertEqual(self.check().returncode, 0)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads a mode-000 file")
    def test_an_unreadable_file_is_a_finding_not_a_skip(self):
        self.put("components/ma_agent/locked.c", CALL)
        locked = self.root / "components/ma_agent/locked.c"
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o644)
        res = self.check()
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn("components/ma_agent/locked.c: [unreadable]", res.stdout)


class VacuousPass(TreeCase):
    """WR-01: a gate that finds the symbol nowhere has checked nothing, so it must fail."""
    BASELINE = False

    def test_an_empty_tree_fails(self):
        res = self.check()
        self.assertEqual(res.returncode, 1, res.stdout)
        for rel in ("components/ma_ha_link/ma_ha_link.c", "components/ma_ha_tools/ma_ha_mcp_client.c",
                    "components/ma_ha_cfg/"):
            self.assertIn(rel + ": [symbol-missing]", res.stdout)
        self.assertNotIn("ok:", res.stdout)

    def test_a_renamed_symbol_fails(self):
        for rel, body in BASELINE.items():
            self.put(rel, body.replace("ma_ha_cfg_copy_token", "ma_ha_cfg_copy_token_v2"))
        res = self.check()
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn("components/ma_ha_link/ma_ha_link.c: [symbol-missing]", res.stdout)
        self.assertIn("components/ma_ha_tools/ma_ha_mcp_client.c: [symbol-missing]", res.stdout)
        self.assertIn("components/ma_ha_cfg/: [symbol-missing]", res.stdout)

    def test_one_required_reader_moved_fails(self):
        for rel, body in BASELINE.items():
            if rel != "components/ma_ha_tools/ma_ha_mcp_client.c":
                self.put(rel, body)
        self.put("components/ma_ha_tools/ma_ha_mcp.c", CALL)   # moved: now outside the allowlist too
        res = self.check()
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn("components/ma_ha_tools/ma_ha_mcp_client.c: [symbol-missing]", res.stdout)
        self.assertIn("components/ma_ha_tools/ma_ha_mcp.c: [token-reader]", res.stdout)

    def test_a_reader_that_only_names_the_symbol_in_a_comment_does_not_count(self):
        for rel, body in BASELINE.items():
            self.put(rel, body)
        self.put("components/ma_ha_link/ma_ha_link.c", "/* " + CALL.strip() + " */\n")
        res = self.check()
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn("components/ma_ha_link/ma_ha_link.c: [symbol-missing]", res.stdout)

    def test_the_definition_gone_fails(self):
        for rel, body in BASELINE.items():
            if not rel.startswith("components/ma_ha_cfg/"):
                self.put(rel, body)
        res = self.check()
        self.assertEqual(res.returncode, 1, res.stdout)
        self.assertIn("components/ma_ha_cfg/: [symbol-missing]", res.stdout)


class GitMode(unittest.TestCase):
    """Without --root the file list comes from git: an untracked new reader is seen too."""

    def test_the_git_file_list_includes_untracked_files(self):
        src = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('"--others"', src)
        self.assertIn('"--exclude-standard"', src)

    def test_an_untracked_reader_in_a_scratch_repo_is_a_finding(self):
        if shutil.which("git") is None:
            self.skipTest("no git")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "tools/ci").mkdir(parents=True)
            shutil.copy(SCRIPT, repo / "tools/ci/check_token_callers.py")
            for rel, body in BASELINE.items():
                (repo / rel).parent.mkdir(parents=True, exist_ok=True)
                (repo / rel).write_text(body, encoding="utf-8")
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
            for cmd in (["init", "-q"], ["add", "-A"],
                        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base"]):
                subprocess.run(["git", "-C", str(repo)] + cmd, check=True, env=env, capture_output=True)
            script = [sys.executable, str(repo / "tools/ci/check_token_callers.py")]
            clean = subprocess.run(script, capture_output=True, text=True, env=env)
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
            (repo / "components/ma_agent").mkdir(parents=True)
            (repo / "components/ma_agent/new.c").write_text(CALL, encoding="utf-8")   # never git-added
            res = subprocess.run(script, capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
            self.assertIn("components/ma_agent/new.c: [token-reader]", res.stdout)


class Usage(unittest.TestCase):
    def test_unknown_option_exits_64(self):
        self.assertEqual(run("--bogus").returncode, 64)

    def test_missing_root_exits_64(self):
        self.assertEqual(run("--root", "/nonexistent/dir/for/token/check").returncode, 64)


class RealTree(unittest.TestCase):
    def test_current_tree_is_clean_and_names_the_link(self):
        res = run()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("components/ma_ha_link/ma_ha_link.c", res.stdout)
        self.assertIn("components/ma_ha_link/ma_ha_link_test.c", res.stdout)
        self.assertTrue((REPO / "components/ma_ha_cfg/include/ma_ha_cfg.h").is_file())


if __name__ == "__main__":
    unittest.main()
