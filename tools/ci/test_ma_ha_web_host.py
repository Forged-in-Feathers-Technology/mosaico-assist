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


# D-09, D-13: a device that never saved a brain or a switch.
FRESH = {"brain": "auto", "brain_agent": "", "allow_locks": False, "allow_alarm": False,
         "allow_covers": False, "allow_scripts": False, "llm_key_set": False, "llm_provider": "",
         "presence_mode": "off", "presence_clear_s": 120,
         "presence_occupied_entity": "input_boolean.mosaico_occupied",
         "presence_control_entity": "input_boolean.mosaico_camera", "presence_pause": "stop",
         "screen_dim_s": 120, "screen_off_s": 600, "satellite_entity": "",
         "presence_state": "off", "satellite_state": "off", "satellite_discovered": ""}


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

    def get(self, local, token_set, pipeline, sens, cap=2048, remote="", active="local", brain=None, llm=None,
            extras=()):
        """brain is None (a fresh device) or (brain, agent, locks, alarm, covers, scripts); llm is None
        (the NULL the builder tolerates) or (key_set, provider)."""
        tail = []
        if brain is not None:
            b, agent, *sw = brain
            tail = [b, agent or "-", *("1" if x else "0" for x in sw)]
            if llm is not None:
                tail += ["1" if llm[0] else "0", llm[1] or "-"]
        rc, _, body = self.run_bin("get", local or "-", remote or "-", active, "1" if token_set else "0",
                                   pipeline or "-", sens, cap, *tail, *("+" + e for e in extras)).rstrip("\n").partition("\t")
        return int(rc), body

    def apply(self, local, remote, active, token_set, body, prior=None, extras=()):
        """The stored state after one POST body, through the real parser and ma_ha_cfg_core_apply.
        prior is the stored brain block "brain|agent|locks|alarm|covers|scripts" (default: a fresh device)."""
        raw = body if isinstance(body, str) else json.dumps(body)
        extra = [prior] if prior is not None else []
        line = self.run_bin("apply", local or "-", remote or "-", active, "1" if token_set else "0", raw, *extra,
                            *("+" + e for e in extras))
        row = dict(kv.partition("=")[::2] for kv in line.rstrip("\n").split("\t"))
        row["rc"] = int(row["rc"])
        for k in ("token_set", "erase", "set", "changed", "locks", "alarm", "covers", "scripts", "pchanged"):
            row[k] = row[k] == "1"
        row["brain"] = ["auto", "claw", "ha", "off"][int(row["brain"])]
        row["presence"] = ["off", "on", "ha"][int(row["presence"])]
        for k in ("echanged", "schanged"):
            row[k] = row[k] == "1"
        for k in ("clear", "pause", "dim", "off"):
            row[k] = int(row[k])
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

    def tresult(self, state, cause, ok, admin, http, ver, preferred, entries=(), cap=8192):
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
                         ["url_local", "url_remote", "active", "token_set", "pipeline", "sensitivity",
                          "brain", "brain_agent", "allow_locks", "allow_alarm", "allow_covers", "allow_scripts",
                          "presence_mode", "presence_clear_s", "presence_occupied_entity", "presence_control_entity",
                          "presence_pause", "screen_dim_s", "screen_off_s", "satellite_entity",
                          "presence_state", "satellite_state", "satellite_discovered",
                          "llm_key_set", "llm_provider"])
        self.assertEqual(json.loads(body), {"url_local": BASE, "url_remote": CLOUD, "active": "remote",
                                            "token_set": True, "pipeline": "abc123", "sensitivity": "quick",
                                            **FRESH})

    def test_get_never_has_a_token_key_or_the_planted_value(self):
        # The store fixture holds MARKER as the token; the view carries only token_set.
        _, body = self.get(BASE, True, "", "default", remote=CLOUD)
        self.assertNotIn("token\"", body.replace("token_set", ""))
        self.assertNotIn(MARKER, body)
        self.assertNotIn("PLANTED", body)

    def test_get_of_an_empty_store_is_defaults(self):
        _, body = self.get("", False, "", "default")
        self.assertEqual(json.loads(body), {"url_local": "", "url_remote": "", "active": "local",
                                            "token_set": False, "pipeline": "", "sensitivity": "default",
                                            **FRESH})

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


# The longest POST the page can send: both addresses, a 400-byte token, a pipeline id, a 63-byte agent id
# and every switch.
def full_post():
    long = "http" + ":" + "//" + "h" * 180 + ".test"
    return {"url_local": long, "url_remote": long, "active": "remote", "token": "t" * 400,
            "pipeline": "p" * 63, "sensitivity": "quick", "brain": "ha", "brain_agent": "a" * 63,
            "allow_locks": True, "allow_alarm": True, "allow_covers": True, "allow_scripts": True,
            "presence_mode": "ha", "presence_clear_s": 600,
            "presence_occupied_entity": "input_boolean." + "o" * 100,
            "presence_control_entity": "switch." + "c" * 100, "presence_pause": "hold",
            "screen_dim_s": 600, "screen_off_s": 3600,
            "satellite_entity": "assist_satellite." + "s" * 100}


class BrainAndSwitches(HostCase):
    """D-09, D-11, D-13, D-20: the fallback brain and the four SAFE-02 switches."""

    def test_a_posted_brain_and_switch_come_back_in_get(self):
        row, = self.post([{"brain": "claw", "allow_locks": True}])
        self.assertEqual((row["rc"], row["brain"], row["locks"], row["alarm"], row["covers"], row["scripts"]),
                         (0, "1:1", "1:1", "0:0", "0:0", "0:0"))
        # the stored view after that POST, then GET (the harness drives the same two real functions)
        st = self.apply(BASE, "", "local", True, {"brain": "claw", "allow_locks": True})
        self.assertEqual((st["brain"], st["locks"], st["alarm"], st["covers"], st["scripts"]),
                         ("claw", True, False, False, False))
        _, body = self.get(BASE, True, "", "default", brain=("claw", "", True, False, False, False))
        data = json.loads(body)
        self.assertEqual((data["brain"], data["allow_locks"], data["allow_alarm"], data["allow_covers"],
                          data["allow_scripts"]), ("claw", True, False, False, False))

    def test_every_brain_name_and_an_agent_roundtrip(self):
        for name in ("auto", "claw", "ha", "off"):
            st = self.apply(BASE, "", "local", True, {"brain": name, "brain_agent": "conversation.openai"})
            self.assertEqual((st["rc"], st["brain"], st["agent"]), (0, name, "conversation.openai"), name)
            _, body = self.get(BASE, True, "", "default",
                               brain=(name, "conversation.openai", False, False, False, False))
            self.assertEqual((json.loads(body)["brain"], json.loads(body)["brain_agent"]),
                             (name, "conversation.openai"))

    def test_a_fresh_device_is_auto_and_every_switch_is_off(self):
        _, body = self.get("", False, "", "default")
        data = json.loads(body)
        for k, v in FRESH.items():
            self.assertEqual(data[k], v, k)
        # the switches are JSON booleans, never 0 or 1
        self.assertIs(data["allow_scripts"], False)

    def test_a_stored_brain_byte_outside_0_to_3_reads_as_auto(self):
        self.assertEqual(self.run_bin("brain", "-").strip(), "auto")
        for stored, want in ((0, "auto"), (1, "claw"), (2, "ha"), (3, "off")):
            self.assertEqual(self.run_bin("brain", stored).strip(), want, stored)
        for stored in (4, 7, 128, 255):
            self.assertEqual(self.run_bin("brain", stored).strip(), "auto", stored)

    def test_each_bad_value_rejects_the_whole_post_with_its_field(self):
        valid = {"url_local": BASE, "pipeline": "p1", "brain": "ha", "brain_agent": "conversation.openai",
                 "allow_locks": True, "allow_alarm": False, "allow_covers": True, "allow_scripts": False}
        cases = [("brain", {"brain": "Claw"}), ("brain", {"brain": "none"}), ("brain", {"brain": ""}),
                 ("brain", {"brain": 1}), ("brain", {"brain": True}), ("brain", {"brain": None}),
                 ("brain_agent", {"brain_agent": "conversation.home_assistant"}),
                 ("brain_agent", {"brain_agent": "a" * 64}), ("brain_agent", {"brain_agent": 'a"b'}),
                 ("brain_agent", {"brain_agent": "a\\b"}), ("brain_agent", {"brain_agent": "a\nb"}),
                 ("brain_agent", {"brain_agent": "a\u0001b"}), ("brain_agent", {"brain_agent": 7}),
                 ("allow_locks", {"allow_locks": 1}), ("allow_locks", {"allow_locks": "true"}),
                 ("allow_alarm", {"allow_alarm": 0}), ("allow_alarm", {"allow_alarm": None}),
                 ("allow_covers", {"allow_covers": "true"}), ("allow_covers", {"allow_covers": [True]}),
                 ("allow_scripts", {"allow_scripts": 1}), ("allow_scripts", {"allow_scripts": "false"})]
        for field, patch in cases:
            row, = self.post([{**valid, **patch}])
            self.assertEqual((row["rc"], row["err"]), (-2, field), patch)
            for k in ("local", "remote", "token", "pipeline", "agent"):
                self.assertTrue(row[k].startswith("0:"), (k, patch))
            for k in ("brain", "locks", "alarm", "covers", "scripts"):
                self.assertEqual(row[k], "0:0", (k, patch))
            # and the stored view does not change
            st = self.apply(BASE, "", "local", True, {**valid, **patch}, prior="off|conversation.x|1|0|0|1")
            self.assertEqual((st["rc"], st["brain"], st["agent"], st["locks"], st["scripts"], st["changed"]),
                             (-2, "off", "conversation.x", True, True, False), patch)

    def test_the_agent_limits_are_inclusive_and_empty_clears(self):
        row, = self.post([{"brain_agent": "a" * 63}])
        self.assertEqual((row["rc"], row["agent"]), (0, "1:" + "a" * 63))
        row, = self.post([{"brain_agent": ""}])
        self.assertEqual((row["rc"], row["agent"]), (0, "1:"))

    def test_error_bodies_name_each_new_field(self):
        for f in ("brain", "brain_agent", "allow_locks", "allow_alarm", "allow_covers", "allow_scripts"):
            self.assertEqual(json.loads(self.error(f)[1]), {"error": f + "_invalid"})

    def test_no_mcp_server_field_in_get_or_post(self):
        # D-19 drops the switch: GET never carries it and a POST of it is ignored like any unknown key.
        _, body = self.get(BASE, True, "", "default", brain=("auto", "", False, False, False, False))
        self.assertNotIn("mcp", body)
        row, = self.post([{"mcp_server": True}])
        self.assertEqual(row["rc"], 0)
        self.assertEqual((row["brain"], row["locks"], row["alarm"], row["covers"], row["scripts"]),
                         ("0:0",) * 5)


class PresenceMode(HostCase):
    """D-19, D-20: presence is off until the device's own page says otherwise."""

    def test_presence_default_off_d19(self):
        # a fresh store: GET says off, the stored-byte reader says off for a missing key
        _, body = self.get("", False, "", "default")
        self.assertEqual(json.loads(body)["presence_mode"], "off")
        self.assertEqual(self.run_bin("presmode", "-").strip(), "off")

    def test_a_posted_mode_is_stored_and_read_back_without_a_reconnect(self):
        st = self.apply(BASE, "", "local", True, {"presence_mode": "on"})
        self.assertEqual((st["rc"], st["presence"], st["pchanged"], st["changed"]), (0, "on", True, False))
        _, body = self.get(BASE, True, "", "default", extras=("presence_mode=1",))
        self.assertEqual(json.loads(body)["presence_mode"], "on")
        # the same value again changes nothing
        st = self.apply(BASE, "", "local", True, {"presence_mode": "on"}, extras=("presence_mode=1",))
        self.assertEqual((st["presence"], st["pchanged"]), ("on", False))

    def test_every_mode_name_parses_and_anything_else_is_presence_mode_invalid(self):
        for name, val in (("off", 0), ("on", 1), ("ha", 2)):
            row, = self.post([{"presence_mode": name}])
            self.assertEqual((row["rc"], row["presence"]), (0, "1:%d" % val), name)
        for bad in ("auto", "On", "", "true", 1, True, None):
            row, = self.post([{"url_local": BASE, "presence_mode": bad}])
            self.assertEqual((row["rc"], row["err"], row["presence"], row["local"]),
                             (-2, "presence_mode", "0:0", "0:"), bad)
        self.assertEqual(json.loads(self.error("presence_mode")[1]), {"error": "presence_mode_invalid"})

    def test_an_invalid_mode_leaves_the_stored_one_unchanged(self):
        st = self.apply(BASE, "", "local", True, {"presence_mode": "auto"}, extras=("presence_mode=2",))
        self.assertEqual((st["rc"], st["presence"], st["pchanged"]), (-2, "ha", False))

    def test_a_stored_byte_outside_0_to_2_reads_as_off(self):
        for stored, want in ((0, "off"), (1, "on"), (2, "ha")):
            self.assertEqual(self.run_bin("presmode", stored).strip(), want, stored)
        for stored in (3, 7, 128, 255):
            self.assertEqual(self.run_bin("presmode", stored).strip(), "off", stored)

    def test_a_save_of_only_presence_never_reconnects(self):
        st = self.apply(BASE, CLOUD, "remote", True, {"presence_mode": "ha"})
        self.assertEqual((st["changed"], st["erase"], st["set"], st["pchanged"]), (False, False, False, True))


class Phase4Settings(HostCase):
    """D-15, D-18, D-22, D-24 and the UI-SPEC wire contract: the clear delay, the helpers, the screen
    times, the manual satellite and the hidden pause strategy."""

    def test_get_of_a_fresh_store_has_every_default(self):
        _, body = self.get("", False, "", "default")
        data = json.loads(body)
        for k, v in FRESH.items():
            self.assertEqual(data[k], v, k)

    def test_clear_delay_is_a_closed_set_of_numbers(self):
        for ok in (30, 60, 120, 300, 600):
            st = self.apply(BASE, "", "local", True, {"presence_clear_s": ok})
            self.assertEqual((st["rc"], st["clear"]), (0, ok))
        st = self.apply(BASE, "", "local", True, {"presence_clear_s": 300})
        self.assertEqual((st["clear"], st["pchanged"], st["changed"]), (300, True, False))
        for bad in (45, 0, 3600, -60, 120.5, "120", True, None):
            row, = self.post([{"presence_mode": "on", "presence_clear_s": bad}])
            self.assertEqual((row["rc"], row["err"], row["presence"]), (-2, "presence_clear_s", "0:0"), bad)
        self.assertEqual(json.loads(self.error("presence_clear_s")[1]), {"error": "presence_clear_s_invalid"})

    def test_helper_entities_use_the_shared_rule_with_their_domains(self):
        for field, good, bad in (
                ("presence_occupied_entity", ("input_boolean.mosaico_occupied", ""),
                 ("switch.cam", "light.kitchen", "Input_Boolean.x", "input_boolean.", "input_boolean.a-b")),
                ("presence_control_entity", ("switch.camera", "input_boolean.cam", ""),
                 ("light.kitchen", "sensor.x", ".x", "switch", 7)),
                ("satellite_entity", ("assist_satellite.mosaico_assist_9da4", ""),
                 ("sensor.x", "input_boolean.x", "assist_satellite.", "assist_satellite.a b"))):
            for v in good:
                row, = self.post([{field: v}])
                self.assertEqual(row["rc"], 0, (field, v))
            for v in bad:
                row, = self.post([{"presence_mode": "on", field: v}])
                self.assertEqual((row["rc"], row["err"], row["presence"]), (-2, field, "0:0"), (field, v))
            self.assertEqual(json.loads(self.error(field)[1]), {"error": field + "_invalid"})

    def test_an_empty_entity_saves_as_empty(self):
        row, = self.post([{"presence_control_entity": ""}])
        self.assertEqual((row["rc"], row["ctl"]), (0, "1:"))
        st = self.apply(BASE, "", "local", True, {"presence_control_entity": ""})
        self.assertEqual((st["ctl"], st["echanged"]), ("", True))

    def test_the_longest_entity_ids(self):
        ok = "switch." + "c" * 120   # 127 bytes
        self.assertEqual(self.post([{"presence_control_entity": ok}])[0]["rc"], 0)
        self.assertEqual(self.post([{"presence_control_entity": ok + "c"}])[0]["err"], "presence_control_entity")

    def test_pause_strategy_stop_or_hold_default_stop(self):
        row, = self.post([{"presence_pause": "hold"}])
        self.assertEqual((row["rc"], row["pause"]), (0, "1:1"))
        _, body = self.get(BASE, True, "", "default", extras=("presence_pause=1",))
        self.assertEqual(json.loads(body)["presence_pause"], "hold")
        for bad in ("pause", "Hold", 1, ""):
            self.assertEqual(self.post([{"presence_pause": bad}])[0]["err"], "presence_pause", bad)
        st = self.apply(BASE, "", "local", True, {"presence_pause": "hold"})
        self.assertEqual((st["pause"], st["pchanged"], st["changed"]), (1, True, False))

    def test_screen_times_closed_sets_and_never(self):
        for dim in (0, 30, 60, 120, 300, 600):
            self.assertEqual(self.post([{"screen_dim_s": dim}])[0]["rc"], 0, dim)
        for off in (0, 300, 600, 1800, 3600):
            self.assertEqual(self.post([{"screen_off_s": off}])[0]["rc"], 0, off)
        for bad in (45, 90, 7200, -1, "60", None):
            self.assertEqual(self.post([{"screen_dim_s": bad}])[0]["err"], "screen_dim_s", bad)
        for bad in (60, 120, 900, 7200, "300", None):
            self.assertEqual(self.post([{"screen_off_s": bad}])[0]["err"], "screen_off_s", bad)

    def test_off_at_or_before_dim_is_screen_off_s_invalid(self):
        row, = self.post([{"screen_dim_s": 600, "screen_off_s": 300}])
        self.assertEqual((row["rc"], row["err"], row["dim"], row["off"]), (-2, "screen_off_s", "0:0", "0:0"))
        self.assertEqual(self.post([{"screen_dim_s": 300, "screen_off_s": 300}])[0]["err"], "screen_off_s")
        self.assertEqual(self.post([{"screen_dim_s": 0, "screen_off_s": 300}])[0]["rc"], 0)
        self.assertEqual(self.post([{"screen_dim_s": 600, "screen_off_s": 0}])[0]["rc"], 0)
        self.assertEqual(self.post([{"screen_dim_s": 300, "screen_off_s": 600}])[0]["rc"], 0)
        self.assertEqual(json.loads(self.error("screen_off_s")[1]), {"error": "screen_off_s_invalid"})

    def test_the_cross_check_uses_the_stored_value_for_the_field_not_posted(self):
        # stored dim 120: an off of 300 is fine, but a stored dim of 600 refuses it
        self.assertEqual(self.apply(BASE, "", "local", True, {"screen_off_s": 300})["rc"], 0)
        st = self.apply(BASE, "", "local", True, {"screen_off_s": 300}, extras=("screen_dim_s=600",))
        self.assertEqual((st["rc"], st["err"], st["off"]), (-2, "screen_off_s", 600))
        # a posted dim replaces the stored one in the check
        st = self.apply(BASE, "", "local", True, {"screen_dim_s": 30, "screen_off_s": 300},
                        extras=("screen_dim_s=600",))
        self.assertEqual((st["rc"], st["dim"], st["off"], st["schanged"]), (0, 30, 300, True))
        # a posted dim past the stored off: not this POST's off field, so it is not refused here
        st = self.apply(BASE, "", "local", True, {"screen_dim_s": 600}, extras=("screen_off_s=300",))
        self.assertEqual(st["rc"], 0)

    def test_one_invalid_field_saves_nothing_even_next_to_valid_ones(self):
        row, = self.post([{"presence_mode": "on", "presence_clear_s": 45, "screen_dim_s": 60,
                           "satellite_entity": "assist_satellite.x"}])
        self.assertEqual((row["rc"], row["err"]), (-2, "presence_clear_s"))
        for k in ("presence", "clear", "dim", "sat"):
            self.assertTrue(row[k].startswith("0:"), k)
        st = self.apply(BASE, "", "local", True, {"presence_mode": "on", "presence_clear_s": 45},
                        extras=("presence_mode=0",))
        self.assertEqual((st["rc"], st["presence"], st["clear"], st["pchanged"]), (-2, "off", 120, False))

    def test_effects_are_split_and_none_reconnects(self):
        st = self.apply(BASE, CLOUD, "local", True, {"presence_occupied_entity": "input_boolean.other"})
        self.assertEqual((st["echanged"], st["pchanged"], st["schanged"], st["changed"]),
                         (True, False, False, False))
        st = self.apply(BASE, CLOUD, "local", True, {"satellite_entity": "assist_satellite.x"})
        self.assertEqual((st["sat"], st["echanged"], st["changed"]), ("assist_satellite.x", True, False))
        st = self.apply(BASE, CLOUD, "local", True, {"screen_dim_s": 60, "screen_off_s": 1800})
        self.assertEqual((st["schanged"], st["echanged"], st["pchanged"], st["changed"]),
                         (True, False, False, False))
        # the same values change nothing
        st = self.apply(BASE, CLOUD, "local", True, {"presence_clear_s": 120, "screen_off_s": 600,
                                                     "presence_occupied_entity": "input_boolean.mosaico_occupied"})
        self.assertEqual((st["echanged"], st["pchanged"], st["schanged"], st["changed"]),
                         (False, False, False, False))

    def test_the_new_fields_read_back_in_get(self):
        _, body = self.get(BASE, True, "", "default",
                           extras=("presence_clear_s=300", "presence_occupied_entity=input_boolean.a",
                                   "presence_control_entity=-", "screen_dim_s=0", "screen_off_s=3600",
                                   "satellite_entity=assist_satellite.x"))
        data = json.loads(body)
        self.assertEqual((data["presence_clear_s"], data["presence_occupied_entity"],
                          data["presence_control_entity"], data["screen_dim_s"], data["screen_off_s"],
                          data["satellite_entity"]),
                         (300, "input_boolean.a", "", 0, 3600, "assist_satellite.x"))
        self.assertIsInstance(data["screen_dim_s"], int)


class StatusFields(HostCase):
    """The read-only presence and satellite status from the boot-time provider, never camera data."""

    def status(self, presence=None, satellite=None, discovered=None):
        ex = []
        if presence is not None:
            ex.append("presence_state=" + (presence or "-"))
        if satellite is not None:
            ex.append("satellite_state=" + (satellite or "-"))
        if discovered is not None:
            ex.append("satellite_discovered=" + (discovered or "-"))
        _, body = self.get(BASE, True, "", "default", extras=ex)
        return json.loads(body)

    def test_the_providers_values_are_reported(self):
        d = self.status("occupied", "added", "assist_satellite.x")
        self.assertEqual((d["presence_state"], d["satellite_state"], d["satellite_discovered"]),
                         ("occupied", "added", "assist_satellite.x"))
        for p in ("off", "wait", "clear", "occupied", "nocam", "error", "ask", "denied"):
            self.assertEqual(self.status(p, "off", "")["presence_state"], p)
        for sat in ("off", "waiting", "added"):
            self.assertEqual(self.status("off", sat, "")["satellite_state"], sat)

    def test_no_provider_reads_off_off_and_empty(self):
        d = json.loads(self.get(BASE, True, "", "default")[1])
        self.assertEqual((d["presence_state"], d["satellite_state"], d["satellite_discovered"]), ("off", "off", ""))

    def test_a_value_outside_the_sets_is_replaced_by_off_never_echoed(self):
        d = self.status("Occupied", "adding", "light.kitchen")
        self.assertEqual((d["presence_state"], d["satellite_state"], d["satellite_discovered"]), ("off", "off", ""))
        d = self.status("frame_0xFF", "paused", "assist_satellite.A b")
        self.assertEqual((d["presence_state"], d["satellite_state"], d["satellite_discovered"]), ("off", "off", ""))
        d = self.status("", "", "")
        self.assertEqual((d["presence_state"], d["satellite_state"]), ("off", "off"))
        _, body = self.get(BASE, True, "", "default", extras=("presence_state=frame_0xFF",))
        self.assertNotIn("frame_0xFF", body)

    def test_malformed_consent_names_read_as_off(self):
        # D-13: `asking` is not a wire name; an over-long value (past the 12-byte field) and an
        # empty one collapse to off too.
        for bad in ("asking", "denied_by_user_0123456789", ""):
            self.assertEqual(self.status(bad, "off", "")["presence_state"], "off", bad)

    def test_the_get_body_has_no_camera_data_key(self):
        d = self.status("occupied", "added", "assist_satellite.x")
        for key in d:
            for bad in ("frame", "image", "camera_data", "jpeg", "pixel"):
                self.assertNotIn(bad, key)

    def test_the_provider_registration_is_in_the_header_and_the_handler_reads_it(self):
        self.assertIn("ma_ha_web_set_status_provider", (WEB / "include" / "ma_ha_web.h").read_text())
        self.assertIn("s_status_fn", (WEB / "ma_ha_web.c").read_text())


class ConnectionChanged(HostCase):
    """UI-SPEC save rule: only a connection field reconnects the link."""

    def test_brain_agent_and_switch_saves_do_not_reconnect(self):
        for body in ({"brain": "claw"}, {"brain_agent": "conversation.openai"}, {"allow_locks": True},
                     {"allow_alarm": True}, {"allow_covers": True}, {"allow_scripts": True},
                     {"brain": "off", "brain_agent": "x", "allow_locks": True, "allow_scripts": True}):
            row = self.apply(BASE, CLOUD, "local", True, body)
            self.assertEqual((row["rc"], row["changed"], row["erase"], row["set"]), (0, False, False, False), body)

    def test_each_connection_field_reconnects(self):
        for body in ({"url_local": OTHER, "token": "tok"}, {"url_remote": BASE}, {"active": "remote"},
                     {"token": "newtoken"}, {"pipeline": "p9"}, {"sensitivity": "quick"},
                     {"url_local": OTHER}):   # the last one also erases the token
            row = self.apply(BASE, CLOUD, "local", True, body)
            self.assertEqual((row["rc"], row["changed"]), (0, True), body)

    def test_the_same_values_do_not_reconnect(self):
        row = self.apply(BASE, CLOUD, "local", True, {"url_local": BASE, "url_remote": CLOUD, "active": "local",
                                                      "sensitivity": "default", "pipeline": ""})
        self.assertEqual((row["rc"], row["changed"]), (0, False))

    def test_a_mixed_save_reconnects_once_and_keeps_the_brain_fields(self):
        row = self.apply(BASE, CLOUD, "local", True, {"active": "remote", "brain": "ha", "allow_scripts": True},
                         prior="auto|-|0|0|0|0")
        self.assertEqual((row["changed"], row["brain"], row["scripts"], row["active"]), (True, "ha", True, "remote"))

    def test_an_untouched_field_keeps_its_stored_value(self):
        row = self.apply(BASE, CLOUD, "local", True, {"allow_locks": False}, prior="claw|conversation.x|1|1|1|1")
        self.assertEqual((row["brain"], row["agent"], row["locks"], row["alarm"], row["covers"], row["scripts"]),
                         ("claw", "conversation.x", False, True, True, True))


class BodySize(HostCase):
    def test_the_fullest_post_fits_the_body_cap(self):
        raw = json.dumps(full_post())
        self.assertGreater(len(raw), 1000)
        self.assertLessEqual(len(raw), 2048)   # MA_HA_WEB_BODY_MAX
        row, = self.post([raw])
        self.assertEqual((row["rc"], row["brain"], row["agent"], row["scripts"]),
                         (0, "1:2", "1:" + "a" * 63, "1:1"))

    def test_the_body_cap_value(self):
        header = (WEB / "include" / "ma_ha_web_json.h").read_text()
        self.assertIn("#define MA_HA_WEB_BODY_MAX 2048", header)
        # the largest accepted body still fits the GET buffer the page reads back (GET_BODY_CAP, ma_ha_web.c)
        cap = int([ln for ln in (WEB / "ma_ha_web.c").read_text().splitlines()
                   if ln.startswith("#define GET_BODY_CAP")][0].split()[2])
        p = full_post()
        _, body = self.get(p["url_local"], True, p["pipeline"], "quick", cap=cap, remote=p["url_remote"],
                           active="remote", brain=("ha", p["brain_agent"], True, True, True, True))
        self.assertTrue(body)


class LlmFields(HostCase):
    """D-10, D-11: the page sees whether a key is stored and the provider, never the key."""

    def test_key_set_and_provider(self):
        for key, prov in ((True, "openai"), (False, "trial"), (True, "custom_2")):
            _, body = self.get(BASE, True, "", "default", brain=("auto", "", False, False, False, False),
                               llm=(key, prov))
            data = json.loads(body)
            self.assertEqual((data["llm_key_set"], data["llm_provider"]), (key, prov))
            self.assertEqual(list(data)[-2:], ["llm_key_set", "llm_provider"])

    def test_no_llm_struct_reads_as_no_key_and_no_provider(self):
        data = json.loads(self.get("", False, "", "default")[1])
        self.assertEqual((data["llm_key_set"], data["llm_provider"]), (False, ""))

    def test_a_provider_with_other_characters_is_not_written(self):
        for prov in ('a"b', "a b", "a\\b", "a/b", "a.b"):
            _, body = self.get(BASE, True, "", "default", brain=("auto", "", False, False, False, False),
                               llm=(True, prov))
            data = json.loads(body)
            self.assertEqual((data["llm_key_set"], data["llm_provider"]), (True, ""), prov)

    def test_the_key_and_the_wifi_password_are_not_in_the_source_of_the_get(self):
        # the GET handler reads app_config_t and zeroes it; the key never reaches a log line or a body
        web = (WEB / "ma_ha_web.c").read_text()
        self.assertEqual(web.count("app_config_load"), 1)
        self.assertIn("memset(cfg, 0, sizeof(*cfg))", web)
        for line in web.splitlines():
            if "ESP_LOG" in line:
                self.assertNotIn("llm_api_key", line)
                self.assertNotIn("wifi_password", line)


class StoredEos(HostCase):
    def test_only_a_stored_one_is_quick(self):
        self.assertEqual(self.run_bin("eos", 1).strip(), "quick")
        for stored in (0, 2, 7, 255):
            self.assertEqual(self.run_bin("eos", stored).strip(), "default", stored)

    def test_a_missing_key_is_default(self):
        self.assertEqual(self.run_bin("eos", "-").strip(), "default")


class ErrorBodies(HostCase):
    def test_error_bodies_name_the_field_only(self):
        for field in ("url", "url_local", "url_remote", "active", "token", "pipeline", "sensitivity", "brain",
                      "brain_agent", "allow_locks", "allow_alarm", "allow_covers", "allow_scripts"):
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


TEST_KEYS = ["state", "ok", "cause", "http_status", "ha_version", "admin", "pipelines", "preferred",
             "agents", "agents_ok"]


class TestResultBody(HostCase):
    def test_a_done_result_has_the_ten_contract_keys_and_no_token(self):
        rc, body = self.tresult("done", "ok", True, False, 200, "2026.11.3", "p1",
                                ["p1|Home Assistant", "p2|Second", "p3|Dritte"])
        self.assertEqual(rc, len(body))
        data = json.loads(body)
        self.assertEqual(list(data), TEST_KEYS)
        self.assertEqual(data, {"state": "done", "ok": True, "cause": "ok", "http_status": 200,
                                "ha_version": "2026.11.3", "admin": False, "preferred": "p1",
                                "pipelines": [{"id": "p1", "name": "Home Assistant"},
                                              {"id": "p2", "name": "Second"},
                                              {"id": "p3", "name": "Dritte"}],
                                "agents": [], "agents_ok": False})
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
            self.assertEqual((data["agents"], data["agents_ok"]), ([], False))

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

    def test_agents_are_listed_with_agents_ok(self):
        rc, body = self.tresult("done", "ok", True, False, 200, "v", "p1",
                                ["p1|One", "@ok", "@conversation.openai|OpenAI", "@conversation.ollama|Ollama"])
        self.assertEqual(rc, len(body))
        data = json.loads(body)
        self.assertEqual(list(data), TEST_KEYS)
        self.assertEqual(data["agents"], [{"id": "conversation.openai", "name": "OpenAI"},
                                          {"id": "conversation.ollama", "name": "Ollama"}])
        self.assertIs(data["agents_ok"], True)
        self.assertNotIn("conversation.home_assistant", body)
        self.assertIn('"agents":[{"id":"conversation.openai","name":"OpenAI"},'
                      '{"id":"conversation.ollama","name":"Ollama"}]', body)

    def test_agents_ok_false_writes_an_empty_array(self):
        # the agent list failed or was never asked: agents stay empty whatever the buffer held
        for entries in ([], ["@conversation.openai|OpenAI"]):
            data = json.loads(self.tresult("done", "ok", True, False, 200, "v", "p", entries)[1])
            self.assertEqual((data["agents"], data["agents_ok"]), ([], False), entries)

    def test_a_failed_test_has_no_agents(self):
        data = json.loads(self.tresult("done", "auth_invalid", False, False, 401, None, None)[1])
        self.assertEqual((data["agents"], data["agents_ok"]), ([], False))

    def test_names_that_do_not_fit_drop_agents_before_pipelines(self):
        pipes = ["id%d|%s" % (i, "p" * 20) for i in range(3)]
        agents = ["@conversation.a%d|%s" % (i, "\u00fc" * 30) for i in range(8)]
        full = len(self.tresult("done", "ok", True, False, 200, "v", "id0", pipes + ["@ok"] + agents)[1])
        rc, body = self.tresult("done", "ok", True, False, 200, "v", "id0", pipes + ["@ok"] + agents,
                                cap=full - 150)
        self.assertGreater(rc, 0)
        data = json.loads(body)
        self.assertEqual(len(data["pipelines"]), 3)
        self.assertLess(len(data["agents"]), 8)
        self.assertEqual([a["id"] for a in data["agents"]],
                         ["conversation.a%d" % i for i in range(len(data["agents"]))])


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
