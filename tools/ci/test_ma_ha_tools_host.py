#!/usr/bin/env python3
"""Host test for components/ma_ha_tools (SAFE-02 gate, UI-03 tool-line describer).

The pure sources (ma_ha_tools_gate.c, and ma_ha_tools_line.c once it exists) are compiled with the
host C compiler against a byte-for-byte copy of the locked cJSON (tools/ci/ma_host/cjson, host tests
only) and driven through tools/ci/ma_ha_tools_host/harness.c. No socket, no IDF header.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
CJSON = HERE / "ma_host" / "cjson"
HARNESS = HERE / "ma_ha_tools_host" / "harness.c"
TOOLS = ROOT / "components" / "ma_ha_tools"
SOURCES = [p for p in (TOOLS / "ma_ha_tools_gate.c", TOOLS / "ma_ha_tools_line.c") if p.exists()]

ALL_OFF = "0000"
ALL_ON = "1111"
LOCKS = "1000"
ALARM = "0100"
COVERS = "0010"
SCRIPTS = "0001"

# The listed set of the table tests: name:slot (1 = the input schema has a domain property).
LISTED = ",".join([
    "intent__HassTurnOn:1", "intent__HassTurnOff:1", "intent__HassGetState:1",
    "intent__HassLightSet:0", "intent__HassSetPosition:0", "intent__HassClimateSetTemperature:0",
    "intent__HassBroadcast:0", "intent__HassCancelAllTimers:0", "intent__HassSomethingNew:0",
    "homeassistant__GetLiveContext:0", "homeassistant__GetDateTime:0",
    "cover__HassOpenCover:0", "cover__HassCloseCover:0", "lock__HassLock:0",
    "alarm_control_panel__HassArm:0", "script__morning:0", "scene__evening:0", "button__bell:0",
    "input_button__doorbell:0", "automation__night:0",
])
SNAPSHOT_ALL = "light,lock,cover,script,scene,button,input_button,automation"


def compile_harness(out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    tmp = Path(out).parent
    cjson_obj = tmp / "cJSON.o"
    # cJSON is third-party code kept byte for byte: it is built without the strict flags.
    done = subprocess.run([cc, "-std=gnu11", "-O1", "-w", "-I", str(CJSON), "-c", str(CJSON / "cJSON.c"),
                           "-o", str(cjson_obj)], capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("cJSON compile failed:\n%s%s" % (done.stdout, done.stderr))
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
           "-I", str(CJSON), "-I", str(TOOLS / "include"), *map(str, SOURCES), str(HARNESS),
           str(cjson_obj), "-lm", "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_ha_tools_host"
        compile_harness(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_bin(self, *args):
        done = subprocess.run([str(self.binary), *map(str, args)], capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode("utf-8")

    def gate(self, tool, args, bits=ALL_OFF, snapshot="light,lock,cover", listed=LISTED, cap=2048):
        """(verdict, out_args, blocked_domain) of one ma_ha_gate_check call."""
        raw = args if isinstance(args, str) else json.dumps(args, separators=(",", ":"))
        line = self.run_bin("gate", tool, raw, listed, snapshot or "-", bits, cap).rstrip("\n")
        verdict, out, bd = line.split("\t")
        return verdict, out, bd

    def rewritten(self, tool, args, **kw):
        """The domain list a passing call is sent with (None when the call is refused)."""
        verdict, out, _ = self.gate(tool, args, **kw)
        if verdict != "OK":
            return None
        return json.loads(out).get("domain")


class TracerGate(HostCase):
    """Task 1: a lock-reaching call is rewritten so HA cannot match the lock, and an owning-domain tool is blocked."""

    TRACER_LISTED = "intent__HassTurnOff:1,cover__HassOpenCover:0,homeassistant__GetLiveContext:0"

    def test_a_name_only_call_loses_the_switched_off_domains(self):
        v = self.gate("intent__HassTurnOff", {"name": "front door"}, ALL_OFF, "light,lock,cover", self.TRACER_LISTED)
        self.assertEqual(v, ("OK", '{"name":"front door","domain":["light"]}', ""))

    def test_the_same_call_with_locks_on_keeps_the_lock_domain(self):
        v = self.gate("intent__HassTurnOff", {"name": "front door"}, LOCKS, "light,lock,cover", self.TRACER_LISTED)
        self.assertEqual(v, ("OK", '{"name":"front door","domain":["light","lock"]}', ""))

    def test_an_owning_domain_tool_of_a_switched_off_domain_is_blocked(self):
        v = self.gate("cover__HassOpenCover", {"name": "garage"}, ALL_OFF, "light,lock,cover", self.TRACER_LISTED)
        self.assertEqual(v, ("BLOCKED", "", "cover"))

    def test_a_read_passes_unchanged(self):
        v = self.gate("homeassistant__GetLiveContext", {}, ALL_OFF, "light,lock,cover", self.TRACER_LISTED)
        self.assertEqual(v, ("READ", "{}", ""))


if __name__ == "__main__":
    unittest.main()
