#!/usr/bin/env python3
"""Tests for check_sdkconfig_safe.py (SAFE-01, SAFE-04, D-14, D-17): synthetic sdkconfig files.

No build is involved. The Kconfig file used is the real components/app_claw/Kconfig, so a
rename of a guarded symbol on an upstream bump fails here too."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = HERE / "check_sdkconfig_safe.py"
KCONFIG = ROOT / "components/app_claw/Kconfig"
# D-15: the diagnostics are declared in three more Kconfig files; build_inside.sh passes all four.
DIAG_KCONFIGS = [ROOT / "components/ma_memprobe/Kconfig", ROOT / "components/ma_face/Kconfig",
                 ROOT / "components/ma_presence/Kconfig"]
ALL_KCONFIGS = [KCONFIG] + DIAG_KCONFIGS
DIAGNOSTICS = ["MA_SOAK_MARKS", "MA_TOUCH_TRACE", "MA_PRESENCE_BENCH_LUMA"]

FORBIDDEN = [
    "APP_CLAW_CAP_IM_QQ", "APP_CLAW_CAP_IM_FEISHU", "APP_CLAW_CAP_IM_TG",
    "APP_CLAW_CAP_IM_WECHAT", "APP_CLAW_CAP_LLM_INSPECT", "APP_CLAW_LUA_MODULE_CAMERA",
    "APP_CLAW_LUA_MODULE_VISION", "APP_CLAW_LUA_MODULE_IMAGE", "APP_CLAW_CAP_HTTP_REQUEST",
]
REQUIRED = ["APP_CLAW_CAP_LUA", "APP_CLAW_CAP_SKILL_MGR", "APP_CLAW_CAP_WEB_SEARCH"]


def good_lines(camera=True):
    lines = ["# CONFIG_%s is not set" % s for s in FORBIDDEN]
    lines += ["CONFIG_%s=y" % s for s in REQUIRED]
    lines += ["CONFIG_APP_CLAW_CAP_IM_LOCAL=y", "CONFIG_APP_CLAW_CAP_MCP_SERVER=y"]
    lines.append("# CONFIG_MA_BENCH_BUILD is not set")
    lines.append("CONFIG_ESP_BOARD_DEV_CAMERA_SUPPORT=y" if camera
                 else "# CONFIG_ESP_BOARD_DEV_CAMERA_SUPPORT is not set")
    return lines


class CheckerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def run_checker(self, lines, kconfig=None, extra=()):
        """kconfig: one path, a list of paths, or None for all four real Kconfig files."""
        if kconfig is None:
            kconfig = ALL_KCONFIGS
        elif not isinstance(kconfig, (list, tuple)):
            kconfig = [kconfig]
        sdk = self.tmp / "sdkconfig"
        sdk.write_text("\n".join(lines) + "\n", encoding="utf-8")
        args = []
        for path in kconfig:
            args += ["--kconfig", str(path)]
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--sdkconfig", str(sdk), *args, *extra],
            capture_output=True, text=True, timeout=60)
        return proc.returncode, proc.stdout, proc.stderr

    def edit(self, lines, drop=(), replace=None):
        out = []
        for line in lines:
            if any(("CONFIG_%s=" % s) in line or ("CONFIG_%s is" % s) in line for s in drop):
                if replace and replace[0] in line:
                    out.append(replace[1])
                continue
            out.append(line)
        return out


class Verdicts(CheckerCase):
    def test_all_off_and_required_on_passes(self):
        code, out, _ = self.run_checker(good_lines())
        self.assertEqual(code, 0, out)
        self.assertIn("PASS", out)

    def test_off_written_as_equals_n_passes(self):
        lines = ["CONFIG_%s=n" % s for s in FORBIDDEN] + good_lines()[len(FORBIDDEN):]
        code, out, _ = self.run_checker(lines)
        self.assertEqual(code, 0, out)

    def test_one_forbidden_on_fails_with_rule_and_symbol(self):
        lines = good_lines()
        lines[lines.index("# CONFIG_APP_CLAW_CAP_IM_TG is not set")] = "CONFIG_APP_CLAW_CAP_IM_TG=y"
        code, out, _ = self.run_checker(lines)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"sdkconfig: \[forbidden-on\] CONFIG_APP_CLAW_CAP_IM_TG=y")

    def test_missing_forbidden_line_fails_as_absent(self):
        lines = self.edit(good_lines(), drop=["APP_CLAW_CAP_LLM_INSPECT"])
        code, out, _ = self.run_checker(lines)
        self.assertEqual(code, 1)
        self.assertIn("[forbidden-absent] CONFIG_APP_CLAW_CAP_LLM_INSPECT", out)

    def test_missing_vision_line_is_excused_only_when_camera_support_is_off(self):
        no_cam = self.edit(good_lines(camera=False), drop=["APP_CLAW_LUA_MODULE_VISION"])
        code, out, _ = self.run_checker(no_cam)
        self.assertEqual(code, 0, out)
        with_cam = self.edit(good_lines(camera=True), drop=["APP_CLAW_LUA_MODULE_VISION"])
        code, out, _ = self.run_checker(with_cam)
        self.assertEqual(code, 1)
        self.assertIn("[forbidden-absent] CONFIG_APP_CLAW_LUA_MODULE_VISION", out)
        self.assertIn("CONFIG_ESP_BOARD_DEV_CAMERA_SUPPORT", out)

    def test_hidden_exemption_does_not_extend_to_other_symbols(self):
        lines = self.edit(good_lines(camera=False), drop=["APP_CLAW_LUA_MODULE_IMAGE"])
        code, out, _ = self.run_checker(lines)
        self.assertEqual(code, 1)
        self.assertIn("[forbidden-absent] CONFIG_APP_CLAW_LUA_MODULE_IMAGE", out)

    def test_required_symbol_not_on_fails(self):
        lines = good_lines()
        lines[lines.index("CONFIG_APP_CLAW_CAP_WEB_SEARCH=y")] = "# CONFIG_APP_CLAW_CAP_WEB_SEARCH is not set"
        code, out, _ = self.run_checker(lines)
        self.assertEqual(code, 1)
        self.assertIn("[required-off] CONFIG_APP_CLAW_CAP_WEB_SEARCH", out)

    def test_required_symbol_missing_fails(self):
        lines = self.edit(good_lines(), drop=["APP_CLAW_CAP_SKILL_MGR"])
        code, out, _ = self.run_checker(lines)
        self.assertEqual(code, 1)
        self.assertIn("[required-off] CONFIG_APP_CLAW_CAP_SKILL_MGR", out)

    def test_local_web_chat_and_mcp_server_are_not_judged(self):
        lines = [l for l in good_lines() if "IM_LOCAL" not in l and "MCP_SERVER" not in l]
        code, out, _ = self.run_checker(lines)
        self.assertEqual(code, 0, out)

    def test_phase_2_shape_with_every_im_channel_on_lists_every_forbidden_symbol(self):
        lines = ["CONFIG_%s=y" % s for s in FORBIDDEN] + good_lines()[len(FORBIDDEN):]
        code, out, _ = self.run_checker(lines)
        self.assertEqual(code, 1)
        for symbol in FORBIDDEN:
            self.assertIn("[forbidden-on] CONFIG_%s=y" % symbol, out)

    def test_phase_2_resolved_sdkconfig_from_a_local_build_fails(self):
        # Optional: only when an earlier product build is still on disk (.local is not in git).
        candidates = sorted((ROOT / ".local/build").glob("p2-*/src/sdkconfig"))
        if not candidates:
            self.skipTest("no Phase 2 build directory on this machine")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--sdkconfig", str(candidates[-1]),
             "--kconfig", str(KCONFIG)], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        for symbol in FORBIDDEN:
            self.assertIn("CONFIG_%s" % symbol, proc.stdout)


class KconfigGuard(CheckerCase):
    def test_renamed_symbol_fails(self):
        text = KCONFIG.read_text(encoding="utf-8").replace(
            "config APP_CLAW_CAP_IM_QQ\n", "config APP_CLAW_CAP_IM_QQ_V2\n")
        self.assertNotEqual(text, KCONFIG.read_text(encoding="utf-8"))
        renamed = self.tmp / "Kconfig"
        renamed.write_text(text, encoding="utf-8")
        code, out, _ = self.run_checker(good_lines(), kconfig=renamed)
        self.assertEqual(code, 1)
        self.assertIn("[symbol-renamed] CONFIG_APP_CLAW_CAP_IM_QQ", out)

    def test_renamed_required_symbol_fails(self):
        text = KCONFIG.read_text(encoding="utf-8").replace(
            "config APP_CLAW_CAP_WEB_SEARCH\n", "config APP_CLAW_CAP_WEB_FIND\n")
        renamed = self.tmp / "Kconfig"
        renamed.write_text(text, encoding="utf-8")
        code, out, _ = self.run_checker(good_lines(), kconfig=renamed)
        self.assertEqual(code, 1)
        self.assertIn("[symbol-renamed] CONFIG_APP_CLAW_CAP_WEB_SEARCH", out)

    def test_every_guarded_symbol_exists_in_the_real_kconfig(self):
        text = KCONFIG.read_text(encoding="utf-8")
        for symbol in FORBIDDEN + REQUIRED:
            self.assertRegex(text, r"(?m)^\s*config %s\s*$" % symbol)


class Diagnostics(CheckerCase):
    """D-15: bench diagnostics are off in a release build and allowed only with the bench switch."""

    def test_release_shape_passes_and_reports_bench_false(self):
        out_file = self.tmp / "report.json"
        lines = good_lines() + ["# CONFIG_%s is not set" % s for s in DIAGNOSTICS]
        code, out, _ = self.run_checker(lines, extra=["--json-out", str(out_file)])
        self.assertEqual(code, 0, out)
        self.assertIn("bench off", out)
        report = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertIs(report["bench"], False)
        self.assertEqual(report["diagnostics"]["CONFIG_MA_TOUCH_TRACE"], "n")

    def test_diagnostic_on_without_bench_fails(self):
        for symbol in DIAGNOSTICS:
            lines = good_lines() + ["CONFIG_%s=y" % symbol]
            code, out, _ = self.run_checker(lines)
            self.assertEqual(code, 1, symbol)
            self.assertIn("[diagnostic-on] CONFIG_%s=y without CONFIG_MA_BENCH_BUILD=y" % symbol, out)

    def test_diagnostic_on_with_bench_passes_and_reports_bench_true(self):
        out_file = self.tmp / "report.json"
        lines = self.edit(good_lines(), drop=["MA_BENCH_BUILD"])
        lines += ["CONFIG_MA_BENCH_BUILD=y", "CONFIG_MA_SOAK_MARKS=y", "CONFIG_MA_TOUCH_TRACE=y",
                  "# CONFIG_MA_PRESENCE_BENCH_LUMA is not set"]
        code, out, _ = self.run_checker(lines, extra=["--json-out", str(out_file)])
        self.assertEqual(code, 0, out)
        self.assertIn("bench on", out)
        report = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertIs(report["bench"], True)

    def test_missing_diagnostic_line_is_fine_with_bench_off(self):
        code, out, _ = self.run_checker(good_lines())
        self.assertEqual(code, 0, out)

    def test_missing_diagnostic_line_fails_with_bench_on(self):
        lines = self.edit(good_lines(), drop=["MA_BENCH_BUILD"]) + ["CONFIG_MA_BENCH_BUILD=y"]
        code, out, _ = self.run_checker(lines)
        self.assertEqual(code, 1)
        self.assertIn("[diagnostic-on] CONFIG_MA_SOAK_MARKS has no line", out)

    def test_diagnostic_symbol_missing_from_every_kconfig_fails(self):
        code, out, _ = self.run_checker(good_lines(), kconfig=[KCONFIG])
        self.assertEqual(code, 1)
        for symbol in DIAGNOSTICS + ["MA_BENCH_BUILD"]:
            self.assertIn("[symbol-renamed] CONFIG_%s" % symbol, out)

    def test_two_kconfig_files_are_unioned(self):
        code, out, _ = self.run_checker(good_lines(), kconfig=[KCONFIG, DIAG_KCONFIGS[0],
                                                              DIAG_KCONFIGS[1], DIAG_KCONFIGS[2]])
        self.assertEqual(code, 0, out)
        partial = self.run_checker(good_lines(), kconfig=[KCONFIG, DIAG_KCONFIGS[0]])
        self.assertEqual(partial[0], 1)
        self.assertIn("CONFIG_MA_TOUCH_TRACE", partial[1])
        self.assertNotIn("[symbol-renamed] CONFIG_MA_SOAK_MARKS", partial[1])

    def test_real_kconfig_files_declare_the_switch_and_gate_each_diagnostic(self):
        for path, symbol in ((DIAG_KCONFIGS[0], "MA_SOAK_MARKS"), (DIAG_KCONFIGS[1], "MA_TOUCH_TRACE"),
                             (DIAG_KCONFIGS[2], "MA_PRESENCE_BENCH_LUMA")):
            text = path.read_text(encoding="utf-8")
            block = text[text.index("config %s\n" % symbol):]
            block = block[:block.index("\n\n    config ")] if "\n\n    config " in block else block
            self.assertIn("depends on MA_BENCH_BUILD", block, symbol)
            self.assertIn("default n", block, symbol)
        self.assertIn("config MA_BENCH_BUILD", DIAG_KCONFIGS[0].read_text(encoding="utf-8"))


class InputsAndOutput(CheckerCase):
    def test_json_out_records_the_verdict_and_values(self):
        out_file = self.tmp / "report.json"
        code, _, _ = self.run_checker(good_lines(), extra=["--json-out", str(out_file)])
        self.assertEqual(code, 0)
        report = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["forbidden"]["CONFIG_APP_CLAW_CAP_IM_TG"], "n")
        self.assertEqual(report["required"]["CONFIG_APP_CLAW_CAP_LUA"], "y")
        self.assertEqual(report["failures"], [])

    def test_unreadable_sdkconfig_exits_2(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--sdkconfig", str(self.tmp / "missing"),
             "--kconfig", str(KCONFIG)], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 2)

    def test_unreadable_kconfig_exits_2(self):
        sdk = self.tmp / "sdkconfig"
        sdk.write_text("\n".join(good_lines()) + "\n", encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--sdkconfig", str(sdk),
             "--kconfig", str(self.tmp / "missing")], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 2)

    def test_empty_sdkconfig_exits_2(self):
        code, _, _ = self.run_checker([""])
        self.assertEqual(code, 2)

    def test_usage_error_exits_64(self):
        proc = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True,
                              timeout=60)
        self.assertEqual(proc.returncode, 64)


if __name__ == "__main__":
    unittest.main()
