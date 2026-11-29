#!/usr/bin/env python3
"""Tests for check_token_callers.py: the real tree, and synthetic trees built in temp dirs."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SCRIPT = HERE / "check_token_callers.py"
CALL = "    err = ma_ha_cfg_copy_token(buf, sizeof(buf));\n"


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)


class SyntheticTree(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def put(self, rel, body):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def check(self):
        return run("--root", str(self.root))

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
        self.put("components/ma_ha_cfg/include/ma_ha_cfg.h",
                 "esp_err_t ma_ha_cfg_copy_token(char *out, size_t cap);\n")
        self.put("components/ma_ha_cfg/ma_ha_cfg.c",
                 "esp_err_t ma_ha_cfg_copy_token(char *out, size_t cap) { return 0; }\n")
        self.put("components/ma_ha_link/ma_ha_link.c", CALL)
        self.put("components/ma_ha_link/ma_ha_link_test.c", CALL)
        res = self.check()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("components/ma_ha_link/ma_ha_link.c", res.stdout)
        self.assertIn("components/ma_ha_link/ma_ha_link_test.c", res.stdout)

    def test_a_sibling_directory_of_the_allowed_one_is_not_allowed(self):
        self.put("components/ma_ha_cfg_extra/x.c", CALL)
        self.assertEqual(self.check().returncode, 1)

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
        self.assertEqual(self.check().returncode, 1)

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

    def test_empty_tree_is_clean(self):
        res = self.check()
        self.assertEqual(res.returncode, 0)
        self.assertIn("none", res.stdout)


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
