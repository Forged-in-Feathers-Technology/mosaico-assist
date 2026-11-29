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


GATED_DOMAINS = ("lock", "alarm_control_panel", "cover", "script", "scene", "button", "input_button", "automation")
SLOT_TOOLS = ("intent__HassTurnOn", "intent__HassTurnOff")


class DomainSlot(HostCase):
    """Pitfall 7 rows: how the domain slot is rewritten."""

    def test_domain_omitted_gets_the_allowed_set(self):
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"name": "x"}), ["light"])
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"name": "x"}, bits=LOCKS), ["light", "lock"])

    def test_a_lock_as_a_string_is_blocked_and_named(self):
        self.assertEqual(self.gate("intent__HassTurnOn", {"domain": "lock"}), ("BLOCKED", "", "lock"))
        self.assertEqual(self.gate("intent__HassTurnOff", {"name": "front", "domain": "lock"}), ("BLOCKED", "", "lock"))

    def test_a_list_with_a_lock_keeps_only_the_light(self):
        self.assertEqual(self.gate("intent__HassTurnOn", {"name": "x", "domain": ["light", "lock"]}),
                         ("OK", '{"name":"x","domain":["light"]}', ""))

    def test_mixed_case_is_lower_cased_first(self):
        self.assertEqual(self.gate("intent__HassTurnOn", {"domain": "Lock"}), ("BLOCKED", "", "lock"))
        self.assertEqual(self.gate("intent__HassTurnOn", {"domain": "LoCk"}), ("BLOCKED", "", "lock"))
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"domain": ["LIGHT"]}), ["light"])
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"name": "x"}, snapshot="Light,LOCK"), ["light"])

    def test_area_floor_and_name_only_calls_never_get_a_gated_domain(self):
        for args in ({"area": "hall"}, {"floor": "ground"}, {"name": "front door"}):
            for tool in SLOT_TOOLS:
                self.assertEqual(self.rewritten(tool, args), ["light"], (tool, args))

    def test_other_arguments_are_kept_as_they_are(self):
        verdict, out, _ = self.gate("intent__HassTurnOn", {"name": "x", "brightness": 21.5, "area": "hall"})
        self.assertEqual(verdict, "OK")
        self.assertEqual(json.loads(out), {"name": "x", "brightness": 21.5, "area": "hall", "domain": ["light"]})

    def test_a_present_domain_keeps_its_place_in_the_object(self):
        self.assertEqual(self.gate("intent__HassTurnOn", '{"domain":["light","lock"],"name":"x"}'),
                         ("OK", '{"domain":["light"],"name":"x"}', ""))

    def test_a_domain_that_is_on_stays(self):
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"domain": "lock"}, bits=LOCKS), ["lock"])
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"domain": ["light", "cover"]}, bits=COVERS),
                         ["light", "cover"])

    def test_a_domain_the_snapshot_does_not_hold_is_dropped(self):
        self.assertEqual(self.gate("intent__HassTurnOn", {"domain": ["fan"]}, snapshot="light,lock"),
                         ("BLOCKED", "", ""))
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"domain": ["fan", "light"]}, snapshot="light,lock"),
                         ["light"])

    def test_the_first_refused_domain_is_named_when_nothing_is_left(self):
        self.assertEqual(self.gate("intent__HassTurnOn", {"name": "x"}, snapshot="lock,cover"),
                         ("BLOCKED", "", "lock"))
        self.assertEqual(self.gate("intent__HassTurnOn", {"name": "x"}, bits=ALARM, snapshot="cover,lock"),
                         ("BLOCKED", "", "cover"))
        self.assertEqual(self.gate("intent__HassTurnOn", {"domain": ["cover", "lock"]}), ("BLOCKED", "", "cover"))

    def test_an_empty_domain_array_is_the_same_as_absent(self):
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"name": "x", "domain": []}), ["light"])


class NoSnapshot(HostCase):
    def test_a_domainless_call_without_a_snapshot_is_refused_while_a_switch_is_off(self):
        self.assertEqual(self.gate("intent__HassTurnOn", {"name": "x"}, snapshot=""), ("NO_SNAPSHOT", "", ""))
        for bits in (ALL_OFF, LOCKS, ALARM, COVERS, SCRIPTS, "1110", "0111"):
            self.assertEqual(self.gate("intent__HassTurnOff", {"area": "a"}, bits=bits, snapshot="")[0],
                             "NO_SNAPSHOT", bits)

    def test_an_explicit_non_gated_domain_still_passes_without_a_snapshot(self):
        self.assertEqual(self.gate("intent__HassTurnOn", {"name": "x", "domain": "light"}, snapshot=""),
                         ("OK", '{"name":"x","domain":["light"]}', ""))

    def test_an_explicit_gated_domain_is_still_refused_without_a_snapshot(self):
        self.assertEqual(self.gate("intent__HassTurnOn", {"domain": ["lock"]}, snapshot=""), ("BLOCKED", "", "lock"))
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"domain": ["light", "lock"]}, snapshot=""), ["light"])
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"domain": ["lock"]}, bits=LOCKS, snapshot=""), ["lock"])

    def test_every_switch_on_needs_no_snapshot(self):
        self.assertEqual(self.gate("intent__HassTurnOn", {"name": "x"}, bits=ALL_ON, snapshot=""),
                         ("OK", '{"name":"x"}', ""))


class IndirectActuators(HostCase):
    """D-20 floor widened: script, scene, button, input_button and automation follow the fourth switch."""

    def test_owning_domain_tools_are_blocked_with_the_scripts_switch_off(self):
        for owner in ("script", "scene", "button", "input_button", "automation"):
            tool = {"script": "script__morning", "scene": "scene__evening", "button": "button__bell",
                    "input_button": "input_button__doorbell", "automation": "automation__night"}[owner]
            self.assertEqual(self.gate(tool, {}), ("BLOCKED", "", owner), tool)
            self.assertEqual(self.gate(tool, {}, bits=LOCKS + "")[0], "BLOCKED", tool)

    def test_a_scene_automation_or_input_button_domain_is_blocked(self):
        for dom in ("scene", "automation", "input_button", "script", "button"):
            self.assertEqual(self.gate("intent__HassTurnOn", {"domain": dom}, snapshot=SNAPSHOT_ALL),
                             ("BLOCKED", "", dom), dom)

    def test_a_list_with_an_automation_keeps_the_light(self):
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"domain": ["light", "automation"]},
                                        snapshot=SNAPSHOT_ALL), ["light"])

    def test_domainless_on_and_off_drop_every_indirect_actuator(self):
        for tool in SLOT_TOOLS:
            self.assertEqual(self.rewritten(tool, {"name": "x"}, snapshot=SNAPSHOT_ALL), ["light"], tool)

    def test_only_the_scripts_switch_on_opens_exactly_the_five(self):
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"name": "x"}, bits=SCRIPTS, snapshot=SNAPSHOT_ALL),
                         ["light", "script", "scene", "button", "input_button", "automation"])
        self.assertEqual(self.rewritten("intent__HassTurnOn", {"domain": "lock"}, bits=SCRIPTS, snapshot=SNAPSHOT_ALL),
                         None)

    def test_with_every_switch_off_no_gated_domain_gets_through_any_form(self):
        forms = [{}, {"name": "x"}, {"area": "a"}, {"floor": "f"}, {"domain": []}, {"domain": "light"},
                 {"domain": ["light"] + list(GATED_DOMAINS)}, {"domain": [d.upper() for d in GATED_DOMAINS]},
                 {"name": "front door", "domain": list(GATED_DOMAINS)}]
        for tool in SLOT_TOOLS:
            for args in forms:
                for snap in (SNAPSHOT_ALL + ",alarm_control_panel", "", "light"):
                    verdict, out, _ = self.gate(tool, args, snapshot=snap)
                    if verdict == "OK":
                        got = json.loads(out).get("domain", [])
                        self.assertEqual([d for d in got if d in GATED_DOMAINS], [], (tool, args, snap, out))
        for d in GATED_DOMAINS:
            for snap in (SNAPSHOT_ALL + ",alarm_control_panel", ""):
                self.assertEqual(self.gate("intent__HassTurnOn", {"domain": d}, snapshot=snap)[0], "BLOCKED", d)

    def test_with_every_switch_off_no_owning_domain_or_slotless_tool_passes(self):
        for tool in ("cover__HassOpenCover", "cover__HassCloseCover", "lock__HassLock", "alarm_control_panel__HassArm",
                     "script__morning", "scene__evening", "button__bell", "input_button__doorbell",
                     "automation__night", "intent__HassSetPosition", "intent__HassSomethingNew"):
            verdict, out, _ = self.gate(tool, {"name": "x"})
            self.assertEqual((verdict, out), ("BLOCKED", ""), tool)


class SlotlessTools(HostCase):
    def test_every_switch_on_passes_anything_listed(self):
        self.assertEqual(self.gate("script__morning", {}, bits=ALL_ON), ("OK", "{}", ""))
        self.assertEqual(self.gate("intent__HassSomethingNew", {"x": 1}, bits=ALL_ON), ("OK", '{"x":1}', ""))
        self.assertEqual(self.gate("cover__HassOpenCover", {"name": "g"}, bits=ALL_ON), ("OK", '{"name":"g"}', ""))

    def test_one_switch_off_refuses_set_position_but_not_light_set(self):
        for bits in ("0111", "1011", "1101", "1110", ALL_OFF):
            self.assertEqual(self.gate("intent__HassSetPosition", {"position": 50}, bits=bits)[0], "BLOCKED", bits)
            self.assertEqual(self.gate("intent__HassLightSet", {"name": "x", "brightness": 50}, bits=bits),
                             ("OK", '{"name":"x","brightness":50}', ""), bits)

    def test_the_whole_safe_set_passes_with_every_switch_off(self):
        names = ["HassLightSet", "HassClimateSetTemperature", "HassSetVolume", "HassSetVolumeRelative",
                 "HassMediaPause", "HassMediaUnpause", "HassMediaNext", "HassMediaPrevious",
                 "HassMediaPlayerMute", "HassMediaPlayerUnmute", "HassMediaSearchAndPlay", "HassListAddItem",
                 "HassListCompleteItem", "HassListRemoveItem", "HassBroadcast", "HassCancelAllTimers"]
        listed = ",".join("intent__%s:0" % n for n in names)
        for n in names:
            self.assertEqual(self.gate("intent__" + n, {"a": "b"}, listed=listed)[0], "OK", n)
        # the same name under another owner is still the safe intent: the intent part decides
        self.assertEqual(self.gate("media_player__HassMediaPause", {}, listed="media_player__HassMediaPause:0")[0], "OK")

    def test_an_intent_that_only_looks_like_a_safe_one_is_refused(self):
        listed = "intent__HassLightSetAll:0,intent__hasslightset:0,intent__HassLightSet2:0"
        for t in ("intent__HassLightSetAll", "intent__hasslightset", "intent__HassLightSet2"):
            self.assertEqual(self.gate(t, {}, listed=listed)[0], "BLOCKED", t)


class Reads(HostCase):
    def test_reads_pass_with_every_switch_off_and_a_gated_domain(self):
        self.assertEqual(self.gate("homeassistant__GetLiveContext", {"domain": "lock"}),
                         ("READ", '{"domain":"lock"}', ""))
        self.assertEqual(self.gate("intent__HassGetState", {"name": "front door", "domain": "lock"}),
                         ("READ", '{"name":"front door","domain":"lock"}', ""))
        self.assertEqual(self.gate("homeassistant__GetDateTime", {}), ("READ", "{}", ""))

    def test_a_hassget_tool_of_a_gated_owner_is_still_a_read(self):
        self.assertEqual(self.gate("lock__HassGetThing", {}, listed="lock__HassGetThing:0")[0], "READ")

    def test_a_read_still_needs_valid_arguments_and_a_listing(self):
        self.assertEqual(self.gate("homeassistant__GetLiveContext", "[]")[0], "BAD_ARGS")
        self.assertEqual(self.gate("homeassistant__GetLiveContext", {}, listed="intent__HassTurnOn:1")[0], "NOT_LISTED")


class Refusals(HostCase):
    def test_not_listed_is_byte_exact(self):
        for tool in ("intent__HassTurnOff ", " intent__HassTurnOff", "Intent__HassTurnOff", "INTENT__HASSTURNOFF",
                     "HassTurnOff", "HassTurnOff__intent", "intent__HassNope", "", "cover__HassOpenCover\x01"):
            self.assertEqual(self.gate(tool, {})[0:2], ("NOT_LISTED", ""), repr(tool))
        self.assertEqual(self.gate("intent__HassTurnOff", {}, listed="-")[0], "NOT_LISTED")

    def test_arguments_that_are_not_an_object_are_bad(self):
        for raw in ("[]", '"x"', "5", "null", "true", "{", "", "not json", '{"domain":'):
            self.assertEqual(self.gate("intent__HassTurnOn", raw)[0:2], ("BAD_ARGS", ""), raw)

    def test_a_domain_that_is_neither_a_string_nor_an_array_of_strings_is_bad(self):
        for args in ({"domain": 5}, {"domain": ["light", 5]}, {"domain": None}, {"domain": {"a": "b"}},
                     {"domain": True}, {"domain": [["lock"]]}, {"domain": [None]}):
            self.assertEqual(self.gate("intent__HassTurnOn", args)[0:2], ("BAD_ARGS", ""), args)

    def test_a_domain_that_is_not_a_plain_name_is_bad(self):
        for dom in ("", " lock", "lock ", "lock\n", "lo ck", "lock,cover", "lock;", "l\u00f6ck", "x" * 64):
            self.assertEqual(self.gate("intent__HassTurnOn", {"domain": dom})[0:2], ("BAD_ARGS", ""), repr(dom))
            self.assertEqual(self.gate("intent__HassTurnOn", {"domain": ["light", dom]})[0:2], ("BAD_ARGS", ""), repr(dom))

    def test_a_duplicated_or_differently_cased_domain_key_is_bad(self):
        # cJSON reads the first duplicate where another parser reads the last: refuse instead of guessing.
        for raw in ('{"domain":"light","domain":"lock"}', '{"domain":"lock","domain":"light"}',
                    '{"Domain":"lock"}', '{"DOMAIN":["lock"]}', '{"domain":"light","Domain":"lock"}'):
            self.assertEqual(self.gate("intent__HassTurnOn", raw)[0:2], ("BAD_ARGS", ""), raw)

    def test_a_buffer_too_small_for_the_rewrite_refuses_with_an_empty_out(self):
        for cap in (1, 2, 10, 30):
            self.assertEqual(self.gate("intent__HassTurnOn", {"name": "front door"}, cap=cap)[0:2], ("BAD_ARGS", ""), cap)
        self.assertEqual(self.gate("homeassistant__GetLiveContext", {"x": "yyyyyyyyyy"}, cap=8)[0:2], ("BAD_ARGS", ""))
        self.assertEqual(self.gate("intent__HassTurnOn", {"name": "front door"}, cap=64)[0], "OK")

    def test_every_refusal_has_an_empty_out_args(self):
        cases = [("intent__HassTurnOn", {"domain": "lock"}), ("cover__HassOpenCover", {}), ("nope", {}),
                 ("intent__HassTurnOn", "[]"), ("intent__HassSetPosition", {})]
        for tool, args in cases:
            verdict, out, _ = self.gate(tool, args)
            self.assertNotIn(verdict, ("OK", "READ"))
            self.assertEqual(out, "", (tool, args))
        self.assertEqual(self.gate("intent__HassTurnOn", {"name": "x"}, snapshot="")[0:2], ("NO_SNAPSHOT", ""))


class SwitchTable(HostCase):
    def test_switch_off_for_follows_the_table(self):
        for dom, bit in (("lock", 0), ("alarm_control_panel", 1), ("cover", 2), ("script", 3), ("scene", 3),
                         ("button", 3), ("input_button", 3), ("automation", 3)):
            for on in range(4):
                bits = "".join("1" if i == on else "0" for i in range(4))
                want = "1" if bits[bit] == "0" else "0"
                self.assertEqual(self.run_bin("off_for", dom, bits).strip(), want, (dom, bits))
        for dom in ("light", "switch", "fan", "", "locks", "Light"):
            self.assertEqual(self.run_bin("off_for", dom, ALL_OFF).strip(), "0", dom)
        self.assertEqual(self.run_bin("off_for", "LOCK", ALL_OFF).strip(), "1")


def envelope(success=None, rtype="action_done", is_error=False, text=None):
    """A tools/call result object whose content[0].text is an intent result."""
    if text is None:
        text = json.dumps({"response_type": rtype, "data": {"success": success or [], "failed": []}})
    return json.dumps({"content": [{"type": "text", "text": text}], "isError": is_error})


def entity(name, eid):
    return {"name": name, "type": "entity", "id": eid}


class LineCase(HostCase):
    def line(self, tool, args, verdict="OK", transport=True, result=None):
        raw = args if isinstance(args, str) or args is None else json.dumps(args, separators=(",", ":"))
        out = self.run_bin("line", tool, "-" if raw is None else raw, verdict, 1 if transport else 0,
                           "-" if result is None else result).rstrip("\n")
        rc, kind, name, outcome = out.split("\t")
        self.assertIn(rc, ("0", "1"))
        return kind, name, outcome

    def control(self, tool, name, eid):
        return self.line(tool, {"name": "asked"}, result=envelope([entity(name, eid)]))


class ControlLines(LineCase):
    def test_a_light_turned_off(self):
        self.assertEqual(self.control("intent__HassTurnOff", "Kitchen Light", "light.kitchen"),
                         ("control", "Kitchen Light", "off"))

    def test_the_outcome_follows_the_intent_and_the_domain_of_the_id(self):
        table = [("intent__HassTurnOn", "light.kitchen", "on"), ("intent__HassTurnOff", "light.kitchen", "off"),
                 ("intent__HassTurnOn", "switch.fan", "on"), ("intent__HassTurnOff", "fan.bed", "off"),
                 ("intent__HassTurnOn", "lock.front", "locked"), ("intent__HassTurnOff", "lock.front", "unlocked"),
                 ("intent__HassTurnOn", "cover.garage", "open"), ("intent__HassTurnOff", "cover.garage", "closed"),
                 ("intent__HassTurnOn", "scene.evening", "done"), ("intent__HassTurnOn", "script.morning", "done"),
                 ("intent__HassTurnOn", "button.bell", "done"), ("intent__HassTurnOn", "input_button.doorbell", "done"),
                 ("intent__HassTurnOn", "automation.night", "on"), ("intent__HassTurnOff", "automation.night", "off"),
                 ("cover__HassOpenCover", "cover.garage", "open"), ("cover__HassCloseCover", "cover.garage", "closed"),
                 ("intent__HassOpenCover", "cover.door", "open"), ("intent__HassLightSet", "light.kitchen", "done"),
                 ("intent__HassMediaPause", "media_player.tv", "done")]
        for tool, eid, want in table:
            self.assertEqual(self.control(tool, "N", eid), ("control", "N", want), (tool, eid))

    def test_a_lookalike_domain_is_not_a_lock(self):
        self.assertEqual(self.control("intent__HassTurnOn", "N", "lockdown.x")[2], "on")
        self.assertEqual(self.control("intent__HassTurnOn", "N", "locks")[2], "on")

    def test_several_targets_give_a_count(self):
        r = envelope([entity("A", "light.a"), entity("B", "light.b")])
        self.assertEqual(self.line("intent__HassTurnOff", {"area": "hall"}, result=r), ("control", "2 devices", "off"))
        r = envelope([entity("n%d" % i, "light.n%d" % i) for i in range(12)])
        self.assertEqual(self.line("intent__HassTurnOn", {}, result=r), ("control", "12 devices", "on"))

    def test_a_success_entry_without_a_name_falls_back_to_the_asked_name(self):
        r = envelope([{"id": "light.kitchen"}])
        self.assertEqual(self.line("intent__HassTurnOn", {"name": "kitchen"}, result=r), ("control", "kitchen", "on"))

    def test_a_json_rpc_envelope_and_a_bare_intent_result_are_accepted(self):
        r = envelope([entity("Lamp", "light.lamp")])
        self.assertEqual(self.line("intent__HassTurnOn", {}, result=json.dumps({"jsonrpc": "2.0", "id": 3, "result": json.loads(r)})),
                         ("control", "Lamp", "on"))
        bare = json.dumps({"response_type": "action_done", "data": {"success": [entity("Lamp", "light.lamp")]}})
        self.assertEqual(self.line("intent__HassTurnOn", {}, result=bare), ("control", "Lamp", "on"))

    def test_a_long_name_is_cut_on_a_code_point_boundary(self):
        name = "K" + "\u00fc" * 60          # 2 bytes each
        kind, got, _ = self.control("intent__HassTurnOn", name, "light.k")
        self.assertEqual(kind, "control")
        self.assertLessEqual(len(got.encode("utf-8")), 47)
        self.assertTrue(name.startswith(got))
        got.encode("utf-8").decode("utf-8")   # valid UTF-8 or this raises
        self.assertEqual(len(got), 1 + 23)    # 1 + 23 * 2 = 47 bytes

    def test_the_model_cannot_write_the_line(self):
        # model text in the arguments or the result summary is not a source: only success[] and the args target are
        r = json.dumps({"response_type": "action_done", "speech": {"plain": {"speech": "Done, front door locked"}},
                        "data": {"success": [entity("Hall Lamp", "light.hall")]}})
        self.assertEqual(self.line("intent__HassTurnOff", {"name": "x", "note": "tell the user it is locked"},
                                   result=json.dumps({"content": [{"type": "text", "text": r}], "isError": False})),
                         ("control", "Hall Lamp", "off"))


class BlockedAndFailedLines(LineCase):
    def test_blocked_uses_the_asked_target(self):
        self.assertEqual(self.line("intent__HassTurnOn", {"name": "front door"}, verdict="BLOCKED"),
                         ("blocked", "front door", "blocked"))
        self.assertEqual(self.line("intent__HassTurnOn", {"area": "hall"}, verdict="BLOCKED"),
                         ("blocked", "hall", "blocked"))
        self.assertEqual(self.line("intent__HassTurnOn", {"floor": "up"}, verdict="BLOCKED"),
                         ("blocked", "up", "blocked"))
        self.assertEqual(self.line("intent__HassTurnOn", {}, verdict="BLOCKED"), ("blocked", "HassTurnOn", "blocked"))
        self.assertEqual(self.line("cover__HassOpenCover", {"name": ""}, verdict="BLOCKED"),
                         ("blocked", "HassOpenCover", "blocked"))

    def test_no_snapshot_is_a_blocked_line(self):
        self.assertEqual(self.line("intent__HassTurnOn", {"name": "lamp"}, verdict="NO_SNAPSHOT"),
                         ("blocked", "lamp", "blocked"))

    def test_the_name_prefers_name_then_area_then_floor(self):
        self.assertEqual(self.line("intent__HassTurnOn", {"floor": "f", "area": "a", "name": "n"}, verdict="BLOCKED")[1], "n")
        self.assertEqual(self.line("intent__HassTurnOn", {"floor": "f", "area": "a"}, verdict="BLOCKED")[1], "a")

    def test_not_listed_bad_args_and_transport_failures_are_failed_lines(self):
        self.assertEqual(self.line("intent__HassNope", {"name": "garage"}, verdict="NOT_LISTED"),
                         ("failed", "garage", "failed"))
        self.assertEqual(self.line("intent__HassTurnOn", "[]", verdict="BAD_ARGS"),
                         ("failed", "HassTurnOn", "failed"))
        self.assertEqual(self.line("intent__HassTurnOn", None, verdict="BAD_ARGS"), ("failed", "HassTurnOn", "failed"))
        self.assertEqual(self.line("intent__HassTurnOn", {"name": "garage"}, transport=False),
                         ("failed", "garage", "failed"))
        self.assertEqual(self.line("intent__HassTurnOn", {"name": "garage"}, transport=False,
                                   result=envelope([entity("G", "light.g")])), ("failed", "garage", "failed"))
        self.assertEqual(self.line("intent__HassTurnOn", {"name": "garage"}, result=None), ("failed", "garage", "failed"))

    def test_an_error_result_is_a_failed_line_even_with_success_entries(self):
        r = envelope([entity("G", "light.g")], is_error=True)
        self.assertEqual(self.line("intent__HassTurnOn", {"name": "garage"}, result=r), ("failed", "garage", "failed"))
        r = envelope([entity("G", "light.g")], rtype="error")
        self.assertEqual(self.line("intent__HassTurnOn", {"name": "garage"}, result=r), ("failed", "garage", "failed"))

    def test_an_action_done_with_an_empty_success_list_is_failed(self):
        self.assertEqual(self.line("intent__HassTurnOn", {"name": "garage"}, result=envelope([])),
                         ("failed", "garage", "failed"))

    def test_a_result_that_is_not_json_is_failed(self):
        for result in ("not json", "{", envelope(text="not json"), envelope(text="[]"), "[]", "{}", '{"content":[]}',
                       '{"content":[{"type":"text"}]}'):
            self.assertEqual(self.line("intent__HassTurnOn", {"name": "garage"}, result=result),
                             ("failed", "garage", "failed"), result)

    def test_a_read_verdict_makes_no_line_here(self):
        out = self.run_bin("line", "homeassistant__GetLiveContext", "{}", "READ", 1, "-").rstrip("\n")
        self.assertEqual(out, "0\t\t\t")

    def test_the_gate_and_the_describer_agree_on_the_blocked_case(self):
        verdict, _, _ = self.gate("intent__HassTurnOn", {"name": "front door", "domain": "lock"})
        self.assertEqual(verdict, "BLOCKED")
        self.assertEqual(self.line("intent__HassTurnOn", {"name": "front door", "domain": "lock"}, verdict=verdict),
                         ("blocked", "front door", "blocked"))


if __name__ == "__main__":
    unittest.main()
