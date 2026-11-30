#!/usr/bin/env python3
"""Host test for components/ma_screen (UI-04, UI-05, HA-04, HA-05, PRES-01).

The three pure policy modules (screen arbiter, sleep stages, agent screen spec validator) are
compiled with the host C compiler, with ma_face_model.c for the sanitizer the device passes to the
validator and the locked cJSON (tools/ci/ma_host/cjson, host tests only), and driven through
tools/ci/ma_screen_host/harness.c on a fake clock. No board, no LVGL.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
COMP = ROOT / "components" / "ma_screen"
FACE = ROOT / "components" / "ma_face"
CJSON = HERE / "ma_host" / "cjson"
HARNESS = HERE / "ma_screen_host" / "harness.c"
SOURCES = [COMP / "ma_screen_arbiter.c", COMP / "ma_screen_power.c", COMP / "ma_screen_spec.c",
           FACE / "ma_face_model.c"]

FACE_L, SCREEN_L, ANNOUNCE_L, RING_L, VOICE_L = 0, 1, 2, 3, 4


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
           "-I", str(CJSON), "-I", str(COMP / "include"), "-I", str(FACE / "include"),
           *map(str, SOURCES), str(HARNESS), str(cjson_obj), "-lm", "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_screen_host"
        compile_harness(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_bin(self, *args, stdin=""):
        done = subprocess.run([str(self.binary), *map(str, args)], input=stdin.encode(), capture_output=True,
                              timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode("utf-8")

    # ---- arbiter ----
    def arb(self, *script):
        """Run a script of arbiter commands. Returns one step per command:
        {"cmd", "verdict", "seq", "acts": [(KIND, detail...)], "level", "shown"}. Every step is
        checked against the one-owner invariant (the assumption-delta decision)."""
        out = self.run_bin("arb", stdin="\n".join(script) + "\n").splitlines()
        steps, cur = [], {"acts": [], "verdict": None, "seq": None}
        for line in out:
            f = line.split()
            if f[0] == "VERDICT":
                cur["verdict"], cur["seq"] = f[1], int(f[3])
            elif f[0] == "ACT":
                kv = dict(x.split("=") for x in f[2:])
                kind = f[1]
                if kind in ("HIDE_SCREEN",):
                    cur["acts"].append((kind, kv["hide"]))
                elif kind in ("START_ITEM", "STOP_ITEM", "DROPPED"):
                    cur["acts"].append((kind, kv["item"], int(kv["id"])))
                elif kind == "STOP_RINGING":
                    cur["acts"].append((kind, int(kv["id"])))
                elif kind in ("SHOW_SCREEN", "BOX_START"):
                    cur["acts"].append((kind, int(kv["box"])))
                else:
                    cur["acts"].append((kind,))
                cur.setdefault("raw", []).append((kind, kv))
            elif f[0] == "LEVEL":
                cur["level"], cur["shown"] = int(f[1]), int(f[3])
                cur["cmd"] = script[len(steps)]
                steps.append(cur)
                cur = {"acts": [], "verdict": None, "seq": None}
        self.assertEqual(len(steps), len(script), out)
        self.check_invariant(steps)
        return steps

    def check_invariant(self, steps):
        hidden = set()
        for s in steps:
            lv, shown = s["level"], s["shown"]
            self.assertIn(lv, (FACE_L, SCREEN_L, ANNOUNCE_L, RING_L, VOICE_L), s)
            if lv == SCREEN_L:
                self.assertEqual(shown, 1, s)
            if lv in (FACE_L, ANNOUNCE_L, RING_L):
                self.assertEqual(shown, 0, s)
            for kind, kv in s.get("raw", []):
                seq = int(kv.get("seq", 0))
                if kind == "HIDE_SCREEN":
                    hidden.add(seq)
                if kind == "SHOW_SCREEN":
                    self.assertNotIn(seq, hidden, "a hidden screen came back: %s" % (s,))

    # ---- power ----
    def pwr(self, *script):
        out = self.run_bin("pwr", stdin="\n".join(script) + "\n").splitlines()
        self.assertEqual(len(out), len(script), out)
        rows = []
        for line in out:
            f = line.split()
            rows.append({"stage": f[1], "changed": int(f[3]), "consumed": int(f[5]), "invalid": int(f[7])})
        return rows

    # ---- spec ----
    def spec(self, doc):
        text = doc if isinstance(doc, str) else json.dumps(doc, ensure_ascii=False)
        path = Path(self.tmp.name) / "spec.json"
        path.write_text(text, encoding="utf-8")
        out = self.run_bin("spec", path).rstrip("\n")
        if out.startswith("ERR "):
            return None, out[4:]
        self.assertTrue(out.startswith("OK "), out)
        return json.loads(out[3:]), None


class Tracer(HostCase):
    def test_list_spec_is_validated(self):
        sp, err = self.spec({"kind": "list", "title": "Groceries",
                             "items": [{"label": "Milk", "value": "2"}, {"label": "Eggs"}]})
        self.assertIsNone(err)
        self.assertEqual((sp["kind"], sp["n_items"], sp["flags"]), ("list", 2, 0))
        self.assertEqual(sp["items"], [["Milk", "2"], ["Eggs", ""]])
        self.assertEqual(sp["title"], "Groceries")

    def test_screen_wakes_from_dim_then_a_press_reclaims_it(self):
        rows = self.pwr("init 0 120000 600000", "tick 120000", "wake 130000")
        self.assertEqual([r["stage"] for r in rows], ["active", "dim", "active"])
        self.assertEqual([r["changed"] for r in rows], [0, 1, 1])
        s = self.arb("screen 130000 0 0", "press 140000", "voice 140010 1 7", "voice 150000 0 7")
        self.assertEqual(s[0]["verdict"], "SHOWN")
        self.assertEqual(s[0]["acts"], [("SHOW_SCREEN", 60000), ("BOX_START", 60000)])
        self.assertEqual(s[0]["level"], SCREEN_L)
        self.assertEqual(s[1]["acts"], [("HIDE_SCREEN", "dismissed"), ("START_TURN",)])
        self.assertEqual(s[2]["level"], VOICE_L)
        self.assertEqual(s[3]["level"], FACE_L)
        self.assertEqual(s[3]["acts"], [])


if __name__ == "__main__":
    unittest.main()
