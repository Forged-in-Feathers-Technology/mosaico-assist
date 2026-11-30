#!/usr/bin/env python3
"""Tests for check_no_camera_egress.py (Phase 4 SC4).

The static leg runs against the real tree (this is its CI leg: `unittest discover` runs every
test_*.py) and against temp copies of the three components it reads, one mutation per rule.
The capture leg uses synthetic captures built with the helpers of test_check_no_audio_egress.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = HERE / "check_no_camera_egress.py"
sys.path.insert(0, str(HERE))

COMPONENTS = ("ma_presence", "ma_agent", "ma_ha_tools")


def run(args):
    proc = subprocess.run([sys.executable, str(SCRIPT)] + list(args), capture_output=True,
                          text=True, timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


class SourceCases(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for name in COMPONENTS:
            shutil.copytree(ROOT / "components" / name, self.root / "components" / name,
                            ignore=shutil.ignore_patterns("build", "__pycache__"))

    def tearDown(self):
        self._tmp.cleanup()

    def source(self):
        return run(["--source", "--root", str(self.root)])

    def append(self, rel, text):
        with open(self.root / rel, "a", encoding="utf-8") as handle:
            handle.write(text)

    def test_real_tree_passes(self):
        code, out, err = run(["--source"])
        self.assertEqual(code, 0, out + err)
        self.assertIn("PASS", out)

    def test_copy_of_real_tree_passes(self):
        self.assertEqual(self.source()[0], 0)

    def test_network_component_in_requires_fails_naming_it(self):
        self.append("components/ma_presence/CMakeLists.txt",
                    "\nidf_component_register(SRCS \"x.c\" REQUIRES esp_websocket_client)\n")
        code, out, _ = self.source()
        self.assertEqual(code, 1)
        self.assertIn("esp_websocket_client", out)

    def test_ma_ha_cfg_in_priv_requires_fails(self):
        self.append("components/ma_presence/CMakeLists.txt",
                    "\nidf_component_register(SRCS \"x.c\"\n    PRIV_REQUIRES log ma_ha_cfg)\n")
        code, out, _ = self.source()
        self.assertEqual(code, 1)
        self.assertIn("ma_ha_cfg", out)

    def test_socket_include_fails(self):
        self.append("components/ma_presence/ma_presence_leak.c",
                    "#include \"lwip/sockets.h\"\nint leak(void) { return 0; }\n")
        code, out, _ = self.source()
        self.assertEqual(code, 1)
        self.assertIn("lwip/sockets.h", out)

    def test_ma_ha_cfg_header_include_fails(self):
        self.append("components/ma_presence/ma_presence_leak.c", "#include \"ma_ha_cfg.h\"\n")
        code, out, _ = self.source()
        self.assertEqual(code, 1)
        self.assertIn("ma_ha_cfg.h", out)

    def test_flash_trigger_call_fails_but_a_comment_does_not(self):
        self.append("components/ma_presence/ma_presence_note.c",
                    "/* never call mosaico_camera_flash_trigger here */\n")
        self.assertEqual(self.source()[0], 0)
        self.append("components/ma_presence/ma_presence_flash.c",
                    "void f(void) { mosaico_camera_flash_trigger(1); }\n")
        code, out, _ = self.source()
        self.assertEqual(code, 1)
        self.assertIn("mosaico_camera_flash_trigger", out)

    def test_agent_including_presence_fails(self):
        self.append("components/ma_agent/ma_agent_core.c", "\n#include \"ma_presence_core.h\"\n")
        code, out, _ = self.source()
        self.assertEqual(code, 1)
        self.assertIn("agent-camera", out)

    def test_missing_presence_directory_is_exit_2_never_pass(self):
        shutil.rmtree(self.root / "components" / "ma_presence")
        code, out, _ = self.source()
        self.assertEqual(code, 2)
        self.assertNotIn("PASS", out)


if __name__ == "__main__":
    unittest.main()
