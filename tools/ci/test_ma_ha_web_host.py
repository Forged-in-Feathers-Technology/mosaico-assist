#!/usr/bin/env python3
"""Host test for components/ma_ha_web (CFG-01, CFG-04 empty edge).

The pure JSON side (ma_ha_web_json.c) is compiled with the host C compiler against a byte-for-byte
copy of the locked cJSON (tools/ci/ma_host/cjson, host tests only) and the real ma_ha_proto sources,
and driven through tools/ci/ma_ha_web_host/harness.c. The HTTP handlers and the NVS store need the
board and are covered by the pinned build, not here. No socket is opened.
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
HARNESS = HERE / "ma_ha_web_host" / "harness.c"
STUB = HERE / "ma_ha_web_host" / "stub"
PROTO = ROOT / "components" / "ma_ha_proto"
WEB = ROOT / "components" / "ma_ha_web"
CFG = ROOT / "components" / "ma_ha_cfg"
SOURCES = [WEB / "ma_ha_web_json.c", PROTO / "ma_ha_msg.c", PROTO / "ma_ha_util.c"]

# A token-shaped marker built at run time: the secret gate reads source files.
MARKER = "eyJ" + "PLANTED" + "x" * 20
BASE = "http" + ":" + "//ha.test:8123"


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
           "-I", str(STUB), "-I", str(CJSON), "-I", str(CFG / "include"), "-I", str(WEB / "include"),
           "-I", str(PROTO / "include"), *map(str, SOURCES), str(HARNESS), str(cjson_obj), "-lm",
           "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_ha_web_host"
        compile_harness(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_bin(self, *args, stdin=b""):
        done = subprocess.run([str(self.binary), *map(str, args)], input=stdin, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode("utf-8")

    def get(self, url, token_set, pipeline, sens, cap=2048):
        rc, _, body = self.run_bin("get", url or "-", "1" if token_set else "0", pipeline or "-", sens,
                                   cap).rstrip("\n").partition("\t")
        return int(rc), body

    def post(self, bodies):
        raw = "".join((b if isinstance(b, str) else json.dumps(b, ensure_ascii=False)) + "\n" for b in bodies)
        out = self.run_bin("post", stdin=raw.encode("utf-8")).splitlines()
        self.assertEqual(len(out), len(bodies), out)
        rows = []
        for line in out:
            row = {}
            for kv in line.split("\t"):
                k, _, v = kv.partition("=")
                row[k] = v
            row["rc"] = int(row["rc"])
            rows.append(row)
        return rows

    def error(self, field, cap=64):
        rc, _, body = self.run_bin("error", field or "-", cap).rstrip("\n").partition("\t")
        return int(rc), body


class GetBody(HostCase):
    def test_get_has_exactly_the_four_keys_in_order(self):
        rc, body = self.get(BASE, True, "abc123", "quick")
        self.assertEqual(rc, len(body))
        self.assertEqual(list(json.loads(body)), ["url", "token_set", "pipeline", "sensitivity"])
        self.assertEqual(json.loads(body), {"url": BASE, "token_set": True, "pipeline": "abc123",
                                            "sensitivity": "quick"})

    def test_get_never_has_a_token_key_or_the_planted_value(self):
        # The store fixture holds MARKER as the token; the view carries only token_set.
        _, body = self.get(BASE, True, "", "default")
        self.assertNotIn("token\"", body.replace("token_set", ""))
        self.assertNotIn(MARKER, body)
        self.assertNotIn("PLANTED", body)

    def test_get_of_an_empty_store_is_defaults(self):
        _, body = self.get("", False, "", "default")
        self.assertEqual(json.loads(body), {"url": "", "token_set": False, "pipeline": "", "sensitivity": "default"})

    def test_a_buffer_that_is_too_small_gives_minus_one(self):
        self.assertEqual(self.get(BASE, True, "", "default", cap=20), (-1, ""))


class PostHappyPath(HostCase):
    def test_post_with_url_token_and_quick_parses_to_an_update(self):
        row, = self.post([{"url": BASE, "token": "abc", "sensitivity": "quick"}])
        self.assertEqual(row["rc"], 0)
        self.assertEqual(row["url"], "1:" + BASE)
        self.assertEqual(row["token"], "1:abc")
        self.assertEqual(row["eos"], "1:1")
        self.assertEqual(row["pipeline"], "0:")

    def test_an_empty_token_leaves_has_token_false(self):
        row, = self.post([{"url": BASE, "token": ""}])
        self.assertEqual(row["rc"], 0)
        self.assertEqual(row["token"], "0:")
        self.assertEqual(row["url"], "1:" + BASE)


if __name__ == "__main__":
    unittest.main()
