#!/usr/bin/env python3
"""Host test for spikes/04-mcp/app/main/mcp_policy.c (plan 01-13, D-06): the device-side gate
that decides whether a tools/call may be sent. The real C source is compiled with the host
compiler. Names are made up; none is a real helper."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAIN = HERE.parent / "main"
OK, NOT_ARMED, TOOL_REFUSED, NOT_LISTED, BAD_HELPER = range(5)
ON, OFF = "intent__HassTurnOn", "intent__HassTurnOff"


class PolicyGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "mcp_policy_host"
        cc = shutil.which("gcc") or shutil.which("cc")
        if cc is None:
            raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
        done = subprocess.run([cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-I", str(MAIN),
                               str(MAIN / "mcp_policy.c"), str(HERE / "harness.c"), "-o", str(cls.binary)],
                              capture_output=True, text=True)
        if done.returncode != 0:
            raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_bin(self, *args):
        done = subprocess.run([str(self.binary), *args], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def verdict(self, allow, tool, helper, *listed):
        return int(self.run_bin("check", "1" if allow else "0", tool, helper, *listed))

    def test_only_the_two_listed_names_for_a_usable_helper(self):
        listed = (ON, OFF, "homeassistant__GetLiveContext")
        # positive controls: the gate is not simply closed
        self.assertEqual(self.verdict(True, ON, "made up helper", *listed), OK)
        self.assertEqual(self.verdict(True, OFF, "made up helper", *listed), OK)
        # the negative cases: each is refused before any request would be made
        for tool in ("HassTurnOn", "HassTurnOff", "homeassistant__GetLiveContext", "intent__HassTurnOnX",
                     "intent__hassturnon", ON + " ", " " + ON, "", "@null"):
            self.assertEqual(self.verdict(True, tool, "made up helper", *listed), TOOL_REFUSED, tool)
        self.assertEqual(self.verdict(False, ON, "made up helper", *listed), NOT_ARMED)
        self.assertEqual(self.verdict(True, ON, "made up helper"), NOT_LISTED)
        self.assertEqual(self.verdict(True, ON, "made up helper", OFF), NOT_LISTED)
        for helper in ("", "bad\nname", "x" * 64):
            self.assertEqual(self.verdict(True, ON, helper, *listed), BAD_HELPER)
        # the arguments are exactly {name, domain:[input_boolean]}, with the name escaped
        args = json.loads(self.run_bin("args", 'made "up" helper'))
        self.assertEqual(args, {"name": 'made "up" helper', "domain": ["input_boolean"]})
        self.assertEqual(self.run_bin("args", "bad\tname"), "refused")


if __name__ == "__main__":
    unittest.main()
