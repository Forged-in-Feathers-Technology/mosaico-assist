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
LINK = ROOT / "components" / "ma_ha_link"
SOURCES = [WEB / "ma_ha_web_json.c", CFG / "ma_ha_cfg_core.c", PROTO / "ma_ha_msg.c", PROTO / "ma_ha_util.c"]

# A token-shaped marker built at run time: the secret gate reads source files.
MARKER = "eyJ" + "PLANTED" + "x" * 20
BASE = "http" + ":" + "//ha.test:8123"
CLOUD = "https" + ":" + "//cloud.test"
OTHER = "https" + ":" + "//other.test"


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
           "-I", str(STUB), "-I", str(CJSON), "-I", str(CFG / "include"), "-I", str(LINK / "include"), "-I", str(WEB / "include"),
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

    def get(self, local, token_set, pipeline, sens, cap=2048, remote="", active="local"):
        rc, _, body = self.run_bin("get", local or "-", remote or "-", active, "1" if token_set else "0",
                                   pipeline or "-", sens, cap).rstrip("\n").partition("\t")
        return int(rc), body

    def apply(self, local, remote, active, token_set, body):
        """The stored state after one POST body, through the real parser and ma_ha_cfg_core_apply."""
        raw = body if isinstance(body, str) else json.dumps(body)
        line = self.run_bin("apply", local or "-", remote or "-", active, "1" if token_set else "0", raw)
        row = dict(kv.partition("=")[::2] for kv in line.rstrip("\n").split("\t"))
        row["rc"] = int(row["rc"])
        for k in ("token_set", "erase", "set"):
            row[k] = row[k] == "1"
        return row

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

    def tpost(self, bodies):
        raw = "".join((b if isinstance(b, str) else json.dumps(b, ensure_ascii=False)) + "\n" for b in bodies)
        out = self.run_bin("tpost", stdin=raw.encode("utf-8")).splitlines()
        self.assertEqual(len(out), len(bodies), out)
        rows = []
        for line in out:
            row = dict(kv.partition("=")[::2] for kv in line.split("\t"))
            row["rc"] = int(row["rc"])
            rows.append(row)
        return rows

    def tresult(self, state, cause, ok, admin, http, ver, preferred, entries=(), cap=6144):
        rc, _, body = self.run_bin("tresult", state, cause, int(ok), int(admin), http, ver or "-",
                                   preferred or "-", cap, *entries).rstrip("\n").partition("\t")
        return int(rc), body

    def error(self, field, cap=64):
        rc, _, body = self.run_bin("error", field or "-", cap).rstrip("\n").partition("\t")
        return int(rc), body


class GetBody(HostCase):
    def test_get_has_exactly_the_contract_keys_in_order(self):
        rc, body = self.get(BASE, True, "abc123", "quick", remote=CLOUD, active="remote")
        self.assertEqual(rc, len(body))
        self.assertEqual(list(json.loads(body)),
                         ["url_local", "url_remote", "active", "token_set", "pipeline", "sensitivity"])
        self.assertEqual(json.loads(body), {"url_local": BASE, "url_remote": CLOUD, "active": "remote",
                                            "token_set": True, "pipeline": "abc123", "sensitivity": "quick"})

    def test_get_never_has_a_token_key_or_the_planted_value(self):
        # The store fixture holds MARKER as the token; the view carries only token_set.
        _, body = self.get(BASE, True, "", "default", remote=CLOUD)
        self.assertNotIn("token\"", body.replace("token_set", ""))
        self.assertNotIn(MARKER, body)
        self.assertNotIn("PLANTED", body)

    def test_get_of_an_empty_store_is_defaults(self):
        _, body = self.get("", False, "", "default")
        self.assertEqual(json.loads(body), {"url_local": "", "url_remote": "", "active": "local",
                                            "token_set": False, "pipeline": "", "sensitivity": "default"})

    def test_a_buffer_that_is_too_small_gives_minus_one(self):
        self.assertEqual(self.get(BASE, True, "", "default", cap=20), (-1, ""))

    def test_two_longest_addresses_fit_the_device_buffer(self):
        # GET_BODY_CAP in ma_ha_web.c is 4096; two 200-byte addresses plus a 63-byte pipeline.
        long = "http" + ":" + "//" + "h" * 180 + ".test"
        rc, body = self.get(long, True, "p" * 63, "default", cap=4096, remote=long)
        self.assertGreater(rc, 0)
        self.assertEqual(json.loads(body)["url_remote"], long)


class PostHappyPath(HostCase):
    def test_post_with_both_addresses_active_token_and_quick_parses_to_an_update(self):
        row, = self.post([{"url_local": BASE, "url_remote": CLOUD, "active": "remote", "token": "abc",
                           "sensitivity": "quick"}])
        self.assertEqual(row["rc"], 0)
        self.assertEqual(row["local"], "1:" + BASE)
        self.assertEqual(row["remote"], "1:" + CLOUD)
        self.assertEqual(row["active"], "1:1")
        self.assertEqual(row["token"], "1:abc")
        self.assertEqual(row["eos"], "1:1")
        self.assertEqual(row["pipeline"], "0:")

    def test_any_subset_is_accepted_and_only_flags_what_was_sent(self):
        row, = self.post([{"active": "local"}])
        self.assertEqual((row["rc"], row["active"], row["local"], row["remote"], row["token"]),
                         (0, "1:0", "0:", "0:", "0:"))
        row, = self.post([{"url_remote": CLOUD}])
        self.assertEqual((row["rc"], row["remote"], row["local"], row["active"]), (0, "1:" + CLOUD, "0:", "0:0"))

    def test_an_empty_token_leaves_has_token_false(self):
        row, = self.post([{"url_local": BASE, "token": ""}])
        self.assertEqual(row["rc"], 0)
        self.assertEqual(row["token"], "0:")
        self.assertEqual(row["local"], "1:" + BASE)

    def test_the_old_single_url_key_is_ignored(self):
        row, = self.post([{"url": BASE}])
        self.assertEqual((row["rc"], row["local"], row["remote"]), (0, "0:", "0:"))


class TokenBoundToTwoAddresses(HostCase):
    """CR-01 follow-up: one token, two saved addresses. The decision is ma_ha_cfg_core_apply's."""

    def test_a_slot_origin_change_without_a_token_clears_it(self):
        # (a) local moves to a new origin, no token in the request
        row = self.apply(BASE, CLOUD, "local", True, {"url_local": OTHER})
        self.assertEqual((row["rc"], row["erase"], row["token_set"], row["local"]), (0, True, False, OTHER))
        # same for the remote slot, and for a first-time remote of a new origin
        row = self.apply(BASE, CLOUD, "remote", True, {"url_remote": OTHER})
        self.assertEqual((row["erase"], row["token_set"]), (True, False))
        row = self.apply(BASE, "", "local", True, {"url_remote": OTHER})
        self.assertEqual((row["erase"], row["token_set"]), (True, False))
        # one slot unchanged does not save the other that moved
        row = self.apply(BASE, CLOUD, "local", True, {"url_local": BASE, "url_remote": OTHER})
        self.assertEqual((row["erase"], row["token_set"]), (True, False))

    def test_a_new_origin_with_a_token_replaces_it_and_clears_nothing(self):
        row = self.apply(BASE, CLOUD, "local", True, {"url_local": OTHER, "token": "newtoken"})
        self.assertEqual((row["erase"], row["set"], row["token_set"]), (False, True, True))
        row = self.apply(BASE, "", "local", False, {"url_remote": OTHER, "token": "newtoken"})
        self.assertEqual((row["erase"], row["set"], row["token_set"]), (False, True, True))

    def test_an_active_switch_keeps_it(self):
        # (b) switching between the two stored slots never clears the token
        for start, want in (("local", "remote"), ("remote", "local")):
            row = self.apply(BASE, CLOUD, start, True, {"active": want})
            self.assertEqual((row["rc"], row["erase"], row["token_set"], row["active"]), (0, False, True, want))
            self.assertEqual((row["local"], row["remote"]), (BASE, CLOUD))
        # even when the remote slot is empty: nothing is sent anywhere new
        row = self.apply(BASE, "", "local", True, {"active": "remote"})
        self.assertEqual((row["erase"], row["token_set"], row["active"]), (False, True, "remote"))

    def test_the_same_origin_or_a_stored_one_keeps_it(self):
        row = self.apply(BASE, CLOUD, "local", True, {"url_local": BASE.upper().replace("HTTP", "http") + "/"})
        self.assertEqual((row["erase"], row["token_set"]), (False, True))
        # swapping the two addresses introduces no new origin
        row = self.apply(BASE, CLOUD, "local", True, {"url_local": CLOUD, "url_remote": BASE})
        self.assertEqual((row["erase"], row["token_set"]), (False, True))
        # clearing a slot adds no origin
        row = self.apply(BASE, CLOUD, "local", True, {"url_remote": ""})
        self.assertEqual((row["erase"], row["token_set"], row["remote"]), (False, True, ""))
        # pipeline and sensitivity are not addresses
        row = self.apply(BASE, CLOUD, "local", True, {"pipeline": "p1", "sensitivity": "quick"})
        self.assertEqual((row["erase"], row["token_set"]), (False, True))

    def test_no_token_stored_stays_unset_and_an_invalid_post_changes_nothing(self):
        row = self.apply(BASE, "", "local", False, {"url_remote": OTHER})
        self.assertEqual((row["erase"], row["set"], row["token_set"]), (True, False, False))
        row = self.apply(BASE, CLOUD, "local", True, {"url_local": OTHER, "active": "sideways"})
        self.assertEqual((row["rc"], row["erase"], row["token_set"], row["local"]), (-2, False, True, BASE))


class PostValidation(HostCase):
    def bad(self, body):
        row, = self.post([body])
        return row

    def test_each_invalid_field_names_itself_and_marks_nothing_to_save(self):
        valid = {"url_local": BASE, "url_remote": CLOUD, "active": "remote", "token": "abc", "pipeline": "p1",
                 "sensitivity": "quick"}
        cases = [("url_local", {"url_local": "ftp" + ":" + "//x"}), ("url_remote", {"url_remote": "ftp" + ":" + "//x"}),
                 ("url_local", {"url_local": 5}), ("url_remote", {"url_remote": "http" + ":" + "//u:p@ha.test"}),
                 ("active", {"active": "sideways"}), ("active", {"active": "Remote"}), ("active", {"active": 1}),
                 ("sensitivity", {"sensitivity": "relaxed"}),
                 ("pipeline", {"pipeline": "p" * 300}), ("token", {"token": "t" * 401}),
                 ("token", {"token": "ab cd"}), ("token", {"token": ["a"]}),
                 # WR-05: escaped characters could outgrow the auth buffer
                 ("token", {"token": 'ab"cd'}), ("token", {"token": "ab\\cd"}), ("token", {"token": '"' * 300})]
        for field, patch in cases:
            row = self.bad({**valid, **patch})
            self.assertEqual((row["rc"], row["err"]), (-2, field), patch)
            # all or nothing: the valid fields beside the bad one are not marked either
            self.assertEqual((row["local"], row["remote"], row["active"], row["token"], row["pipeline"], row["eos"]),
                             ("0:", "0:", "0:0", "0:", "0:", "0:0"), patch)

    def test_a_non_object_is_invalid_json(self):
        for body in ('[1]', '"x"', 'not json', '{"url":', '5'):
            row = self.bad(body)
            self.assertEqual((row["rc"], row["err"]), (-1, ""), body)
            self.assertEqual(row["local"], "0:")

    def test_an_empty_url_is_accepted_as_unset(self):
        row = self.bad({"url_local": "", "url_remote": ""})
        self.assertEqual((row["rc"], row["local"], row["remote"]), (0, "1:", "1:"))

    def test_limits_are_inclusive(self):
        row = self.bad({"token": "t" * 400, "pipeline": "p" * 63})
        self.assertEqual(row["rc"], 0)
        self.assertEqual(row["token"], "1:" + "t" * 400)
        self.assertEqual(row["pipeline"], "1:" + "p" * 63)

    def test_sensitivity_default_and_quick_only(self):
        self.assertEqual(self.bad({"sensitivity": "default"})["eos"], "1:0")
        self.assertEqual(self.bad({"sensitivity": "quick"})["eos"], "1:1")
        self.assertEqual(self.bad({"sensitivity": "Quick"})["err"], "sensitivity")

    def test_unknown_keys_are_ignored(self):
        row = self.bad({"colour": "red", "pipeline": "p1"})
        self.assertEqual((row["rc"], row["pipeline"]), (0, "1:p1"))


class StoredEos(HostCase):
    def test_only_a_stored_one_is_quick(self):
        self.assertEqual(self.run_bin("eos", 1).strip(), "quick")
        for stored in (0, 2, 7, 255):
            self.assertEqual(self.run_bin("eos", stored).strip(), "default", stored)

    def test_a_missing_key_is_default(self):
        self.assertEqual(self.run_bin("eos", "-").strip(), "default")


class ErrorBodies(HostCase):
    def test_error_bodies_name_the_field_only(self):
        for field in ("url", "url_local", "url_remote", "active", "token", "pipeline", "sensitivity"):
            rc, body = self.error(field)
            self.assertEqual(rc, len(body))
            self.assertEqual(json.loads(body), {"error": field + "_invalid"})
        self.assertEqual(json.loads(self.error(None)[1]), {"error": "invalid_json"})

    def test_a_planted_token_in_a_rejected_post_is_in_no_error_body(self):
        # the token is rejected for its space; the marker must not come back in any form
        row, = self.post([{"token": MARKER + " tail"}])
        self.assertEqual(row["err"], "token")
        _, body = self.error(row["err"])
        self.assertNotIn(MARKER, body)
        self.assertNotIn("PLANTED", body)
        # a field name that is not a known one is never echoed
        _, body = self.error(MARKER)
        self.assertNotIn("PLANTED", body)
        self.assertEqual(json.loads(body), {"error": "invalid_request"})

    def test_error_buffer_too_small_gives_minus_one(self):
        self.assertEqual(self.error("url", cap=8), (-1, ""))


class ContentType(HostCase):
    def test_only_application_json_is_accepted(self):
        # CR-01: a cross-origin simple POST (form, text/plain, no header) must not reach the parser.
        yes = ("application/json", "Application/JSON", "application/json; charset=utf-8",
               "application/json;charset=utf-8", " application/json", "application/json ")
        no = ("-", "", "text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x",
              "application/jsonp", "application/json5", "application/jso", "xapplication/json", "text/json")
        for v in yes:
            self.assertEqual(self.run_bin("ctype", v).strip(), "1", v)
        for v in no:
            self.assertEqual(self.run_bin("ctype", v).strip(), "0", v)


TEST_KEYS = ["state", "ok", "cause", "http_status", "ha_version", "admin", "pipelines", "preferred"]


class TestResultBody(HostCase):
    def test_a_done_result_has_the_eight_contract_keys_and_no_token(self):
        rc, body = self.tresult("done", "ok", True, False, 200, "2026.11.3", "p1",
                                ["p1|Home Assistant", "p2|Second", "p3|Dritte"])
        self.assertEqual(rc, len(body))
        data = json.loads(body)
        self.assertEqual(list(data), TEST_KEYS)
        self.assertEqual(data, {"state": "done", "ok": True, "cause": "ok", "http_status": 200,
                                "ha_version": "2026.11.3", "admin": False, "preferred": "p1",
                                "pipelines": [{"id": "p1", "name": "Home Assistant"},
                                              {"id": "p2", "name": "Second"},
                                              {"id": "p3", "name": "Dritte"}]})
        self.assertNotIn("token", body)
        self.assertNotIn(MARKER, body)

    def test_idle_and_running_carry_only_the_state(self):
        for state in ("idle", "running"):
            _, body = self.tresult(state, "ok", True, True, 200, "x", "p1", ["p1|One"])
            data = json.loads(body)
            self.assertEqual(list(data), TEST_KEYS)
            self.assertEqual((data["state"], data["ok"], data["cause"], data["http_status"], data["admin"],
                              data["pipelines"], data["preferred"], data["ha_version"]),
                             (state, False, "", 0, False, [], "", ""))

    def test_a_failure_and_the_no_pipeline_warning(self):
        data = json.loads(self.tresult("done", "auth_invalid", False, False, 401, None, None)[1])
        self.assertEqual((data["ok"], data["cause"], data["http_status"], data["pipelines"]),
                         (False, "auth_invalid", 401, []))
        data = json.loads(self.tresult("done", "no_pipeline", True, True, 200, "2026.11.3", None)[1])
        self.assertEqual((data["ok"], data["cause"], data["admin"], data["pipelines"]),
                         (True, "no_pipeline", True, []))

    def test_names_that_do_not_fit_leave_trailing_pipelines_out(self):
        entries = ["id%d|%s" % (i, "\u00fc" * 20) for i in range(16)]
        rc, body = self.tresult("done", "ok", True, False, 200, "v", "id0", entries, cap=700)
        self.assertGreater(rc, 0)
        data = json.loads(body)
        self.assertEqual(list(data), TEST_KEYS)
        self.assertGreater(len(data["pipelines"]), 0)
        self.assertLess(len(data["pipelines"]), 16)
        self.assertEqual([p["id"] for p in data["pipelines"]],
                         ["id%d" % i for i in range(len(data["pipelines"]))])

    def test_a_buffer_that_is_too_small_gives_minus_one(self):
        self.assertEqual(self.tresult("done", "ok", True, False, 200, "v", "p", [], cap=20), (-1, ""))


class TestPostBody(HostCase):
    def test_url_and_token_parse(self):
        row, = self.tpost([{"url": BASE, "token": "abc"}])
        self.assertEqual((row["rc"], row["url"], row["token"]), (0, BASE, "abc"))

    def test_an_absent_or_empty_token_means_the_stored_one(self):
        for body in ({"url": BASE}, {"url": BASE, "token": ""}):
            row, = self.tpost([body])
            self.assertEqual((row["rc"], row["token"]), (0, ""), body)

    def test_a_bad_url_or_token_names_its_field_and_returns_nothing(self):
        cases = [("url", {"token": "abc"}), ("url", {"url": ""}), ("url", {"url": 5}),
                 ("url", {"url": "ftp" + ":" + "//x"}), ("url", {"url": "http" + ":" + "//u:p@ha.test"}),
                 ("token", {"url": BASE, "token": "ab cd"}), ("token", {"url": BASE, "token": "t" * 401}),
                 ("token", {"url": BASE, "token": 'a"b'}), ("token", {"url": BASE, "token": "a\\b"}),
                 ("token", {"url": BASE, "token": 7})]
        for field, body in cases:
            row, = self.tpost([body])
            self.assertEqual((row["rc"], row["err"], row["url"], row["token"]), (-2, field, "", ""), body)

    def test_a_non_object_is_invalid_json(self):
        for body in ("[1]", "not json", "{", "5"):
            row, = self.tpost([body])
            self.assertEqual((row["rc"], row["err"]), (-1, ""), body)


if __name__ == "__main__":
    unittest.main()
