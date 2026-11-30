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


import test_check_no_audio_egress as aud  # noqa: E402  (synthetic capture builders)


def capture_run(packets, extra=(), quiet=None):
    """Judge a synthetic capture. Returns (exit code, stdout, json report)."""
    with tempfile.TemporaryDirectory() as tmp:
        cap, out = os.path.join(tmp, "cap.pcap"), os.path.join(tmp, "report.json")
        with open(cap, "wb") as handle:
            handle.write(aud.pcap_file(packets))
        argv = [cap, "--device-ip", aud.DEV, "--json-out", out] + list(extra)
        if quiet is not None:
            qpath = os.path.join(tmp, "quiet.txt")
            with open(qpath, "w", encoding="utf-8") as handle:
                handle.write(quiet)
            argv += ["--quiet-turns", qpath]
        code, stdout, _ = run(argv)
        report = None
        if os.path.exists(out):
            with open(out, encoding="utf-8") as handle:
                report = json.load(handle)
        return code, stdout, report


def presence_packets(with_ha=True, burst_at=None):
    """Five minutes of presence traffic: the HA WebSocket with small text frames, plus DNS."""
    packets = list(aud.span())
    if with_ha:
        packets += aud.ws_session(aud.idle_frames(300))
    packets.append((aud.BASE + 5, aud.udp_ip(aud.DEV, "192.0.2.1", 5353, 53, b"\x00" * 40)))
    if burst_at is not None:
        # One 20 KB upstream burst inside a single second, to an HTTPS host
        more, _ = aud.upstream("tcp", "198.51.100.7", 41000, 443, aud.BASE + burst_at, 1, 20000,
                               chunk=4000)
        packets += [(aud.BASE + burst_at - 0.1,
                     aud.tcp_ip(aud.DEV, "198.51.100.7", 41000, 443, 1999, flags=0x02))] + more
    return packets


HA_FLAGS = ["--require-ha-flow"]


class CaptureCases(unittest.TestCase):
    def test_presence_traffic_with_the_ha_flow_passes(self):
        code, out, report = capture_run(presence_packets(), HA_FLAGS)
        self.assertEqual(code, 0, out)
        self.assertEqual(report["verdict"], "PASS")
        self.assertIn("ha-ws", [f["class"] for f in report["flows"]])
        self.assertNotRegex(json.dumps(report), r"([0-9]{1,3}\.){3}[0-9]{1,3}")

    def test_one_20kb_burst_fails_and_names_the_flow_class(self):
        code, out, report = capture_run(presence_packets(burst_at=100), HA_FLAGS)
        self.assertEqual(code, 1, out)
        self.assertEqual(report["reasons"], ["upstream-burst:unclassified"])

    def test_capture_without_the_ha_flow_is_incomplete(self):
        code, out, report = capture_run(presence_packets(with_ha=False), HA_FLAGS)
        self.assertEqual(code, 3, out)
        self.assertEqual(report["reasons"], ["no-ha-ws-flow"])

    def test_burst_inside_a_marked_voice_turn_is_not_counted(self):
        code, out, report = capture_run(presence_packets(burst_at=100), HA_FLAGS, quiet="# turn\n98 104\n")
        self.assertEqual(code, 0, out)
        self.assertEqual(report["quiet_windows"], 1)


if __name__ == "__main__":
    unittest.main()
