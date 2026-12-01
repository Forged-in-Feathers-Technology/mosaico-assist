#!/usr/bin/env python3
"""Golden tests for scrub.py. Every sensitive value here is synthetic and built at run
time from labels, so no token-shaped literal is committed."""
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scrub  # noqa: E402

SCRIPT = HERE / "scrub.py"


def _b64(label, n=32):
    return base64.urlsafe_b64encode(hashlib.sha256(label.encode()).digest()[:n]).decode().rstrip("=")


def _hex(label, n=32):
    return hashlib.sha256(label.encode()).hexdigest()[:n]


def _ulid(label):
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    digest = hashlib.sha256(label.encode()).digest()
    return "01" + "".join(alphabet[b % 32] for b in digest[:24])


def _jwt(label):
    head = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"iss": _hex(label, 16), "exp": 1}).encode()).decode().rstrip("=")
    return "%s.%s.%s" % (head, body, _b64(label + "sig"))


# One value per kind of secret. Keys name what each value stands for.
PLANTED = {
    "access_token": _b64("access-token"),
    "bearer_value": _b64("bearer-value", 24) + "Zz9",
    "jwt": _jwt("llat"),
    "wifi_psk": "p" + _hex("psk", 15) + "w",
    "wifi_ssid": "Synthetic" + "Net" + _hex("ssid", 4),
    "ipv4": "192.168." + "41.77",
    "ipv6": "fd" + "12:3456:789a:1::" + "42",
    "mac": ":".join(_hex("mac", 12)[i:i + 2] for i in range(0, 12, 2)),
    "host": "synthetic-" + _hex("host", 5) + "." + "local",
    "friendly_name": "Zephyr Lantern " + _hex("fn", 3),
    "person": "Quentin Marlowe" + _hex("person", 3),
    "device_id": _hex("device"),
    "user_id": _hex("user"),
    "ulid": _ulid("entry"),
    "entity": "light.zephyr_lantern_" + _hex("ent", 3),
    "usb_serial": "1c" + _hex("serial", 10),
    "transcript": "turn off the zephyr lantern " + _hex("say", 4),
}
HELPER = "input_boolean.mosaico_test_lamp"


def planted_surviving(output, skip=()):
    return [name for name, value in PLANTED.items() if name not in skip and value in output]


def ha_payloads():
    """Synthetic run-start, intent-end, conversation/process, tts-end and MCP tools/list."""
    return [
        {"id": 7, "type": "event", "event": {
            "type": "run-start", "timestamp": "2026-11-24T21:13:09.250000+00:00",
            "data": {"pipeline": PLANTED["ulid"], "language": "en",
                     "runner_data": {"stt_binary_handler_id": 1, "timeout": 20.0},
                     "conversation_id": PLANTED["device_id"]}}},
        {"id": 7, "type": "event", "event": {
            "type": "intent-end", "timestamp": "2026-11-24T21:13:10.5Z",
            "data": {"processed_locally": True, "stt_output": {"text": PLANTED["transcript"]},
                     "intent_output": {
                         "response": {"response_type": "action_done", "language": "en",
                                      "speech": {"plain": {"speech": "Turned off " + PLANTED["friendly_name"]}},
                                      "data": {"success": [{"name": PLANTED["friendly_name"],
                                                            "type": "entity", "id": PLANTED["entity"]}],
                                               "failed": []}},
                         "conversation_id": PLANTED["ulid"]},
                     "user": PLANTED["person"], "user_id": PLANTED["user_id"],
                     "device_id": PLANTED["device_id"]}}},
        {"id": 8, "type": "conversation/process", "text": PLANTED["transcript"],
         "language": "en", "agent_id": "conversation.home_assistant",
         "result": {"response": {"response_type": "error", "data": {"code": "no_intent_match"}}},
         "target": {"entity_id": [PLANTED["entity"], HELPER]}},
        {"id": 9, "type": "event", "event": {
            "type": "tts-end", "timestamp": "2026-11-24T21:13:11.002+00:00",
            "data": {"tts_output": {"token": PLANTED["access_token"],
                                    "url": "http://%s:8123/api/tts_proxy/%s.mp3" % (PLANTED["host"], PLANTED["access_token"]),
                                    "mime_type": "audio/mpeg", "stream_response": False}}}},
        {"jsonrpc": "2.0", "id": 3, "result": {"tools": [
            {"name": "HassTurnOn", "description": "Turns on " + PLANTED["friendly_name"] + " at " + PLANTED["ipv4"],
             "inputSchema": {"type": "object", "properties": {
                 "name": {"type": "string", "enum": [PLANTED["friendly_name"], "Mosaico Test Lamp"]},
                 "area": {"type": "string"}}}}]}},
        {"type": "auth", "access_token": PLANTED["jwt"], "ssid": PLANTED["wifi_ssid"],
         "password": PLANTED["wifi_psk"], "ip": PLANTED["ipv4"], "mac": PLANTED["mac"],
         "bssid": PLANTED["mac"], "serial": PLANTED["usb_serial"], "ipv6": PLANTED["ipv6"],
         "hdr": "Authorization: Bearer " + PLANTED["bearer_value"],
         "state": {"input_boolean.mosaico_test_lamp": {"state": "on", "friendly_name": "Mosaico Test Lamp"},
                   PLANTED["entity"]: {"state": "on"}}},
    ]


def run_cli(*args, cwd=None):
    return subprocess.run([sys.executable, str(SCRIPT)] + [str(a) for a in args],
                          capture_output=True, text=True, cwd=cwd)


class GoldenHaJson(unittest.TestCase):
    def setUp(self):
        self.raw = ha_payloads()
        self.out = scrub.scrub_json(self.raw)
        self.out_text = json.dumps(self.out)

    def test_at_least_twelve_distinct_planted_values_exist(self):
        self.assertGreaterEqual(len(set(PLANTED.values())), 12)

    def test_no_planted_value_survives(self):
        self.assertEqual(planted_surviving(self.out_text), [])

    def test_planted_values_were_really_in_the_input(self):
        raw_text = json.dumps(self.raw)
        for name, value in PLANTED.items():
            self.assertIn(value, raw_text, name)

    def test_helper_survives_by_id_and_friendly_name(self):
        self.assertIn(HELPER, self.out_text)
        self.assertEqual(self.out[2]["target"]["entity_id"][1], HELPER)
        self.assertIn('"friendly_name": "Mosaico Test Lamp"', self.out_text)

    def test_structural_keys_and_enums_survive(self):
        ev = self.out[1]["event"]
        self.assertEqual(ev["type"], "intent-end")
        self.assertEqual(ev["data"]["intent_output"]["response"]["response_type"], "action_done")
        self.assertEqual(self.out[2]["result"]["response"]["data"]["code"], "no_intent_match")
        self.assertEqual(self.out[3]["event"]["data"]["tts_output"]["mime_type"], "audio/mpeg")
        self.assertEqual(self.out[4]["jsonrpc"], "2.0")
        self.assertEqual(self.out[4]["result"]["tools"][0]["name"], "HassTurnOn")
        self.assertEqual(self.out[2]["agent_id"], "conversation")
        self.assertEqual(self.out[0]["event"]["data"]["language"], "en")

    def test_numbers_booleans_and_timestamps_survive(self):
        d = self.out[0]["event"]
        self.assertEqual(d["data"]["runner_data"], {"stt_binary_handler_id": 1, "timeout": 20.0})
        self.assertEqual(d["timestamp"], "2026-11-24T21:13:09.250000+00:00")
        self.assertIs(self.out[1]["event"]["data"]["processed_locally"], True)

    def test_free_text_becomes_sized_hint(self):
        text = self.out[1]["event"]["data"]["stt_output"]["text"]
        self.assertEqual(text, "[[redacted:%d]]" % len(PLANTED["transcript"]))

    def test_default_deny_catches_a_field_no_rule_anticipated(self):
        # an unknown key holding a name: no regex rule knows it, default-deny still removes it
        out = scrub.scrub_json({"zzz_unknown_field": "Quentin Marlowe", "n": 4})
        self.assertEqual(out["n"], 4)
        self.assertNotIn("Quentin", json.dumps(out))

    def test_secrets_in_unexpected_keys_still_removed(self):
        out = scrub.scrub_json({"blob": PLANTED["jwt"], "other": PLANTED["device_id"], "x": [PLANTED["access_token"]]})
        text = json.dumps(out)
        for name in ("jwt", "device_id", "access_token"):
            self.assertNotIn(PLANTED[name], text)

    def test_keys_that_are_entity_ids_or_ids_are_scrubbed(self):
        out = scrub.scrub_json({PLANTED["entity"]: 1, PLANTED["device_id"]: 2, "plain_key": 3})
        self.assertEqual(len(out), 3)
        self.assertIn("plain_key", out)
        self.assertEqual(planted_surviving(json.dumps(out)), [])

    def test_an_empty_string_stays_empty(self):
        self.assertEqual(scrub.scrub_json({"s": "", "t": "x"})["s"], "")

    def test_subscribe_entities_diff_keys_survive_and_other_punctuation_keys_do_not(self):
        out = scrub.scrub_json({"c": {"input_boolean.mosaico_test_lamp": {"+": {"s": "on"}, "-": {"a": []}}},
                                "*": 1, "++": 2})
        self.assertEqual(list(out["c"][HELPER]), ["+", "-"])
        self.assertNotIn("*", out)
        self.assertNotIn("++", out)

    def test_equal_inputs_stay_equal_and_different_stay_different(self):
        out = scrub.scrub_json({"a": {"entity_id": "light.one"}, "b": {"entity_id": "light.one"},
                                "c": {"entity_id": "light.two"}})
        self.assertEqual(out["a"]["entity_id"], out["b"]["entity_id"])
        self.assertNotEqual(out["a"]["entity_id"], out["c"]["entity_id"])

    def test_input_is_not_modified(self):
        before = json.dumps(self.raw)
        scrub.scrub_json(self.raw)
        self.assertEqual(json.dumps(self.raw), before)

    def test_scrubbed_output_is_a_fixed_point(self):
        again = scrub.scrub_json(self.out)
        self.assertEqual(json.dumps(again), self.out_text)

    def test_extra_keep_keys_can_widen_but_only_for_safe_shapes(self):
        out = scrub.scrub_json({"stage_name": "stt-end", "n": "Quentin Marlowe"},
                               keep_keys={"stage_name": scrub._KEEP_LOWER})
        self.assertEqual(out["stage_name"], "stt-end")
        self.assertNotIn("Quentin", json.dumps(out))
        out = scrub.scrub_json({"stage_name": "Quentin Marlowe"}, keep_keys={"stage_name": scrub._KEEP_LOWER})
        self.assertNotIn("Quentin", json.dumps(out))

    def test_other_helper_is_honoured(self):
        out = scrub.scrub_json({"entity_id": "switch.bench_probe"}, helper="switch.bench_probe")
        self.assertEqual(out["entity_id"], "switch.bench_probe")
        out = scrub.scrub_json({"entity_id": HELPER}, helper="switch.bench_probe")
        self.assertNotEqual(out["entity_id"], HELPER)


class LiveContextShape(unittest.TestCase):
    """Plan 03-01: a shape-redacted GetLiveContext answer survives, nothing real does."""
    LINES = ("Live Context: An overview of the areas and the devices in this smart home:\n"
             "- names: Name 1\n  domain: lock\n  state: 'locked'\n  areas: Area 1\n"
             "  attributes:\n    brightness: [[value]]\n    - [[value]]\n"
             "- names: Name 2\n  domain: light\n  state: 'off'\n")

    def test_the_redacted_form_is_kept_plain_and_json_wrapped(self):
        wrapped = json.dumps({"success": True, "result": self.LINES})
        bare = json.dumps({"result": self.LINES})   # the form HA really sends (live probe 03-01)
        for text in (self.LINES, wrapped, bare):
            out = scrub.scrub_json({"result": {"content": [{"type": "text", "text": text}]}})
            self.assertEqual(out["result"]["content"][0]["text"], text)

    def test_a_real_value_in_any_position_is_not_kept(self):
        real = "Quentin Marlowe"
        bad = [
            self.LINES.replace("Name 1", real), self.LINES.replace("Area 1", real),
            self.LINES.replace("[[value]]", real, 1), self.LINES.replace("'locked'", real),
            self.LINES.replace("domain: lock", "domain: Lock Up"),
            self.LINES + real + "\n", self.LINES.replace("- names", "- " + real + ": x"),
            self.LINES.replace("names: Name 1", "friendly_name: Name 1"),
            self.LINES.replace("brightness:", "Quentin:"),
            json.dumps({"success": True, "result": self.LINES, "extra": real}),
            json.dumps({"success": True, "result": real}), "what is a good name for a cat",
            json.dumps({"result": real}), json.dumps({"success": "yes", "result": self.LINES}),
            json.dumps({"result": self.LINES, "extra": real}),
        ]
        for text in bad:
            self.assertFalse(scrub.live_context_shape_ok(text), text[:60])
            out = scrub.scrub_json({"text": text})
            self.assertNotIn("Quentin", json.dumps(out))
            self.assertRegex(out["text"], r"^\[\[redacted:\d+\]\]$")

    def test_other_keys_are_unchanged(self):
        out = scrub.scrub_json({"utterance": self.LINES, "message": "what is a good name for a cat"})
        self.assertRegex(out["utterance"], r"^\[\[redacted:\d+\]\]$")
        self.assertRegex(out["message"], r"^\[\[redacted:\d+\]\]$")


class NumbersByteEqual(unittest.TestCase):
    def test_timing_fields_are_byte_equal_in_file_output(self):
        raw = ('{"id": 5, "type": "event", "event": {"type": "stt-end", "t_mono_s": 1732483929.123456, '
               '"end_of_speech_ms": 1234.5000, "first_audio_ms": 2.50e3, "frames": 042x, "n": 7}}')
        raw = raw.replace("042x", "42")
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp, "in.json"), Path(tmp, "out.json")
            src.write_text(raw)
            self.assertEqual(run_cli("--mode", "ha-json", src, dst).returncode, 0)
            out = dst.read_text()
        for literal in ("1732483929.123456", "1234.5000", "2.50e3", '"frames": 42', '"n": 7'):
            self.assertIn(literal, out)
        # numbers are only changed by being kept: strip the strings and compare the number tokens
        import re
        num = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
        self.assertEqual(num.findall(raw), num.findall(out))

    def test_jsonl_roundtrip_one_line_per_document(self):
        lines = ['{"type": "event", "event": {"type": "run-start", "t": 0.10}}',
                 '{"type": "event", "event": {"type": "run-end", "t": 3.0}}']
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp, "in.jsonl"), Path(tmp, "out.jsonl")
            src.write_text("\n".join(lines) + "\n")
            self.assertEqual(run_cli("--mode", "ha-json", src, dst).returncode, 0)
            self.assertEqual(dst.read_text().splitlines(), lines)


class TextAndSerial(unittest.TestCase):
    def serial_log(self):
        p = PLANTED
        return "\n".join([
            "I (1203) wifi:connected with %s, aid = 1, channel 6" % p["wifi_ssid"],
            "I (1250) esp_netif: sta ip: %s, mask: 255.255.255.0, gw: 192.168.41.1" % p["ipv4"],
            "I (1260) net: v6 %s" % p["ipv6"],
            "I (1300) wifi: bssid = %s, base mac %s" % (p["mac"], p["mac"].upper()),
            "I (1400) usb: serial %s" % p["usb_serial"],
            "I (1500) ha: GET http://%s:8123/api/websocket" % p["host"],
            "I (1550) ha: auth header Authorization: Bearer %s" % p["bearer_value"],
            "I (1560) ha: access_token=%s" % p["access_token"],
            "I (1570) ha: token %s" % p["jwt"],
            "I (1600) prov: ssid=%s password=%s" % (p["wifi_ssid"], p["wifi_psk"]),
            "I (1700) ha: user=%s device_id=%s" % ("Quentin", p["device_id"]),
            "I (1710) ha: friendly_name=\"%s\" entity %s" % (p["friendly_name"], p["entity"]),
            "I (1720) ha: entry %s user_id: %s" % (p["ulid"], p["user_id"]),
            "I (1730) build: /home/%s/work/mosaico" % "quentin",
            "I (1740) url: https://admin:%s@%s/x" % (_hex("urlpw", 10), p["host"]),
            "I (1800) dbg: helper %s stays" % HELPER,
            "I (1900) dbg: t_us=123456 label=boot int_free=204800",
        ])

    def test_serial_mode_removes_all_planted_values(self):
        out = scrub.scrub_text(self.serial_log(), "serial")
        left = planted_surviving(out, skip=("person", "transcript"))
        self.assertEqual(left, [])
        self.assertNotIn("quentin", out.lower())

    def test_serial_keeps_helper_numbers_and_structure(self):
        out = scrub.scrub_text(self.serial_log(), "serial")
        self.assertIn(HELPER, out)
        self.assertIn("t_us=123456 label=boot int_free=204800", out)
        self.assertIn("mask: 255.255.255.0", out)
        self.assertEqual(len(out.splitlines()), len(self.serial_log().splitlines()))

    def test_equal_values_get_equal_markers_in_one_file(self):
        out = scrub.scrub_text("a 10.20.30.40 b 10.20.30.40 c 10.20.30.41", "text")
        first, second, third = [w for w in out.split() if w.startswith("[[ip")]
        self.assertEqual(first, second)
        self.assertNotEqual(first, third)

    def test_serial_marker_numbering_is_per_run_not_persistent(self):
        a = scrub.scrub_text("x 10.20.30.41", "text")
        b = scrub.scrub_text("y 10.20.30.42", "text")
        self.assertEqual(a.split()[1], b.split()[1])  # both [[ip:1]]

    def test_pem_private_key_removed_and_line_count_kept(self):
        body = "\n".join(_b64("pem%d" % i, 12) for i in range(3))   # lines too short for any other rule
        text = "a\n-----BEGIN PRIVATE KEY-----\n%s\n-----END PRIVATE KEY-----\nb" % body
        out = scrub.scrub_text(text, "text")
        self.assertNotIn(_b64("pem0", 12), out)
        self.assertNotIn(_b64("pem2", 12), out)
        self.assertEqual(out.count("\n"), text.count("\n"))

    def test_deny_literal_is_removed_case_insensitively(self):
        out = scrub.scrub_text("Network is SyntheticHome here", "text", deny=["syntheticHOME"])
        self.assertNotIn("Synthetic", out)

    def test_email_removed_but_noreply_kept(self):
        out = scrub.scrub_text("mail zed.quill@homebox.example.test and noreply@anthropic.com", "text")
        self.assertNotIn("zed.quill", out)
        self.assertIn("noreply@anthropic.com", out)

    def test_wifi_ssid_with_spaces_is_removed_whole(self):
        out = scrub.scrub_text("ssid: My Synthetic Home Net\nnext", "text")
        self.assertNotIn("Synthetic", out)
        self.assertNotIn("Home", out)
        self.assertTrue(out.endswith("next"))

    def test_json_looking_text_in_a_log_line(self):
        line = 'D (9) ws: {"access_token": "%s", "friendly_name": "%s"}' % (PLANTED["access_token"], PLANTED["friendly_name"])
        out = scrub.scrub_text(line, "serial")
        self.assertEqual(planted_surviving(out), [])


class FalsePositives(unittest.TestCase):
    """Prose and paths the repository will really contain must pass --check."""
    CLEAN = [
        "See `spikes/03-ha-payloads/fixtures/run-start-01.jsonl` and tools/ci/check_decisions.py.",
        "CONFIG_ESP_WS_CLIENT_REDIRECT_SAME_HOST_ONLY=y and CONFIG_ESP32S3_SPIRAM_SUPPORT_THING_X",
        "components/ma_memprobe/include/ma_memprobe_internal_largest_block_helper.h",
        "snake_case_identifier_that_is_quite_long_but_harmless_in_documentation",
        "pinned at commit 2b10d1278a547f5dc92efbe516144b4ae85f80cb for the IDF",
        "container sha256:0e714292d8b4e6e75cb42e25461716221448858e125d96dbfea09732964c412d",
        "integrity sha512-" + _b64("sri", 32) + _b64("sri2", 32) + "==",
        "https://github.com/espressif/esp-idf and https://home-assistant.io/integrations/",
        "calls time.monotonic() and update.json; see sensor.py and light.c",
        "The helper is `input_boolean.mosaico_test_lamp`; netmask 255.255.255.0 on 127.0.0.1 and 0.0.0.0",
        "Authorization: Bearer <token> and Bearer token authentication",
        "password: <token>  psk=[[token]]  ssid: [[ssid:1]]",
        "mac [[mac:1]] ip [[ip:2]] host [[host:1]] id [[id:3]] [[redacted:12]]",
        "/home/runner/work and ~/.local/bin/uv and .local/ha.env",
        "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>",
        "12:34:56 on 2026-11-24, std::string, a::b",
        "http://localhost:8123 and http://<ha-host>:8123 and ${HA_URL}",
    ]

    def test_clean_prose_is_left_alone(self):
        for line in self.CLEAN:
            with self.subTest(line=line):
                self.assertEqual(scrub.scrub_text(line, "text"), line)

    def test_secret_shaped_values_inside_otherwise_clean_prose_still_go(self):
        out = scrub.scrub_text("token " + PLANTED["access_token"] + " in prose", "text")
        self.assertNotIn(PLANTED["access_token"], out)
        out = scrub.scrub_text("md5 " + _hex("md5") + " but unlabeled " + _hex("dev"), "text")
        self.assertIn(_hex("md5"), out)       # hash context keeps it
        self.assertNotIn(_hex("dev"), out)    # a bare 32-hex is a device id


class CheckGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write_raw_jsonl(self, name="raw.jsonl"):
        path = self.dir / name
        path.write_text("\n".join(json.dumps(d) for d in ha_payloads()) + "\n")
        return path

    def test_check_fails_on_raw_payload_and_passes_on_scrubbed(self):
        raw = self.write_raw_jsonl()
        bad = run_cli("--check", raw)
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
        scrubbed = self.dir / "scrubbed.jsonl"
        self.assertEqual(run_cli("--mode", "ha-json", raw, scrubbed).returncode, 0)
        good = run_cli("--check", scrubbed)
        self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
        self.assertEqual(planted_surviving(scrubbed.read_text()), [])

    def test_the_default_helper_is_the_real_test_helper_and_nothing_else_survives(self):
        # The id Home Assistant derives from the helper's name; --check and check_scrub use the
        # default. The first guess (without the ending) is an ordinary entity id: it must fail.
        self.assertEqual(scrub.DEFAULT_HELPER, "input_boolean.mosaico_test_lamp")
        kept = self.dir / "kept.jsonl"
        kept.write_text(json.dumps({"type": "result", "result": {"entity_id": scrub.DEFAULT_HELPER}}) + "\n")
        self.assertEqual(run_cli("--check", kept).returncode, 0)
        other = self.dir / "other.jsonl"
        other.write_text(json.dumps({"type": "result", "result": {"entity_id": "input_boolean.mosaico_test"}}) + "\n")
        self.assertEqual(run_cli("--check", other).returncode, 1)
        for name in ("light.mosaico_test_lamp", "input_boolean.mosaico_test_lamp_2"):
            third = self.dir / "third.jsonl"
            third.write_text(json.dumps({"type": "result", "result": {"entity_id": name}}) + "\n")
            self.assertEqual(run_cli("--check", third).returncode, 1, name)

    def test_documented_project_ids_survive_in_text_and_nothing_near_them_does(self):
        kept = self.dir / "kept.md"
        kept.write_text("Set `input_text.mosaico_question`, read input_text.mosaico_answer, run "
                        "script.mosaico_ask and assist_satellite.announce.\n")
        self.assertEqual(run_cli("--check", kept).returncode, 0)
        for name in ("input_text.mosaico_question_2", "input_text.kitchen_question",
                     "script.mosaico_ask2", "light.mosaico_question"):
            other = self.dir / "other.md"
            other.write_text("Set %s now.\n" % name)
            self.assertEqual(run_cli("--check", other).returncode, 1, name)

    def test_check_never_prints_the_matched_value(self):
        raw = self.write_raw_jsonl()
        result = run_cli("--check", raw)
        shown = result.stdout + result.stderr
        self.assertEqual(planted_surviving(shown), [])

    def test_ha_payload_without_any_regex_match_still_fails_check(self):
        # only default-deny can catch this one: names and free text, nothing token-shaped
        path = self.dir / "names.json"
        path.write_text(json.dumps({"type": "result", "id": 2, "success": True,
                                    "result": {"speech": "Quentin turned on the lamp", "who": "Quentin Marlowe"}}))
        self.assertEqual(run_cli("--check", path).returncode, 1)

    def test_analysis_json_that_is_not_a_ha_payload_is_text_checked_only(self):
        path = self.dir / "score.json"
        path.write_text(json.dumps({"model": "wn10_mosaico", "false_accepts_count": 3, "verdict": "pass"}))
        self.assertEqual(run_cli("--check", path).returncode, 0)
        path.write_text(json.dumps({"model": "wn10_mosaico", "note": "ip " + PLANTED["ipv4"]}))
        self.assertEqual(run_cli("--check", path).returncode, 1)

    def test_check_text_file_and_log_modes(self):
        log = self.dir / "dev.log"
        log.write_text("serial %s\n" % PLANTED["usb_serial"])
        self.assertEqual(run_cli("--check", log).returncode, 1)
        # the same bare serial in a .txt is only caught with its context word, which is present here
        txt = self.dir / "dev.txt"
        txt.write_text("serial %s\n" % PLANTED["usb_serial"])
        self.assertEqual(run_cli("--check", txt).returncode, 1)
        txt.write_text("rev 2b10d1278a54 is fine\n")
        self.assertEqual(run_cli("--check", txt).returncode, 0)

    def test_binary_and_missing_files(self):
        binary = self.dir / "x.bin"
        binary.write_bytes(b"\x00\x01\x02")
        self.assertEqual(run_cli("--check", binary).returncode, 1)
        self.assertEqual(run_cli("--check", self.dir / "nope.txt").returncode, 2)

    def test_check_findings_name_rule_and_line(self):
        path = self.dir / "a.txt"
        path.write_text("fine\nip %s\n" % PLANTED["ipv4"])
        result = run_cli("--check", path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("a.txt:2: [ipv4]", result.stdout)

    def test_ha_json_mode_refuses_non_json_input_and_writes_nothing(self):
        src, dst = self.dir / "in.txt", self.dir / "out.json"
        src.write_text('{"type": "event"}\nthis line is Quentin talking\n')
        result = run_cli("--mode", "ha-json", src, dst)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(dst.exists())
        self.assertNotIn("Quentin", result.stderr)

    def test_refuses_to_overwrite_its_input(self):
        src = self.write_raw_jsonl()
        before = src.read_bytes()
        self.assertEqual(run_cli("--mode", "ha-json", src, src).returncode, 2)
        self.assertEqual(src.read_bytes(), before)

    def test_cli_serial_mode_end_to_end(self):
        src, dst = self.dir / "dev.raw.log", self.dir / "dev.log"
        src.write_text(TextAndSerial().serial_log() + "\n")
        self.assertEqual(run_cli("--mode", "serial", src, dst).returncode, 0)
        self.assertEqual(run_cli("--check", dst).returncode, 0)
        self.assertEqual(run_cli("--check", src).returncode, 1)

    def test_cli_deny_option(self):
        src, dst = self.dir / "a.txt", self.dir / "b.txt"
        src.write_text("household SyntheticHome\n")
        self.assertEqual(run_cli("--mode", "text", "--deny", "SyntheticHome", src, dst).returncode, 0)
        self.assertNotIn("Synthetic", dst.read_text())
        self.assertEqual(run_cli("--check", src, "--deny", "SyntheticHome").returncode, 1)


class AtomicWrite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_exception_mid_write_leaves_no_target_and_no_temp(self):
        target = self.dir / "out.jsonl"

        def chunks():
            yield "first half\n"
            raise RuntimeError("interrupted")

        with self.assertRaises(RuntimeError):
            scrub.write_atomic(target, chunks())
        self.assertFalse(target.exists())
        self.assertEqual(os.listdir(self.dir), [])

    def test_exception_mid_write_keeps_an_existing_target_untouched(self):
        target = self.dir / "out.jsonl"
        target.write_text("old good content\n")

        def chunks():
            yield "partial"
            raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            scrub.write_atomic(target, chunks())
        self.assertEqual(target.read_text(), "old good content\n")
        self.assertEqual(os.listdir(self.dir), ["out.jsonl"])

    def test_failure_at_rename_leaves_nothing(self):
        target = self.dir / "out.txt"
        with mock.patch("scrub.os.replace", side_effect=OSError("disk gone")):
            with self.assertRaises(OSError):
                scrub.write_atomic(target, ["data"])
        self.assertEqual(os.listdir(self.dir), [])

    def test_success_writes_complete_file_without_temp(self):
        target = self.dir / "out.txt"
        scrub.write_atomic(target, ["a", "b", "c"])
        self.assertEqual(target.read_text(), "abc")
        self.assertEqual(os.listdir(self.dir), ["out.txt"])

    def test_main_interrupted_run_leaves_no_target(self):
        src, dst = self.dir / "in.json", self.dir / "out.json"
        src.write_text(json.dumps({"type": "event"}))
        with mock.patch("scrub.os.fsync", side_effect=OSError("sync failed")):
            code = scrub.main(["--mode", "ha-json", str(src), str(dst)])
        self.assertEqual(code, 2)
        self.assertFalse(dst.exists())
        self.assertEqual(sorted(os.listdir(self.dir)), ["in.json"])

    def test_output_that_would_fail_its_own_check_is_not_written(self):
        src, dst = self.dir / "in.txt", self.dir / "out.txt"
        src.write_text("anything\n")
        leftover = [(1, "ipv4", "matches the ipv4 rule")]
        with mock.patch("scrub.verify_output", return_value=leftover):
            code = scrub.main(["--mode", "text", str(src), str(dst)])
        self.assertEqual(code, 1)
        self.assertFalse(dst.exists())


class RuleByRule(unittest.TestCase):
    """Inputs only one rule can catch, and the marker kind it must produce."""

    def test_short_segment_jwt_is_a_token(self):
        jwt = "eyJhbGciOi.eyJzdWIiOjE.c2lnbmF0"          # every piece under 32 characters
        out = scrub.scrub_text("x " + jwt + " y", "text")
        self.assertEqual(out, "x [[token]] y")

    def test_short_bearer_value_is_a_token(self):
        out = scrub.scrub_text("Authorization: Bearer a1b2c3d4", "text")
        self.assertEqual(out, "Authorization: Bearer [[token]]")

    def test_bearer_prose_words_are_not_values(self):
        self.assertEqual(scrub.scrub_text("Bearer authentication", "text"), "Bearer authentication")

    def test_device_id_is_an_id_not_a_token(self):
        out = scrub.scrub_text("dev " + PLANTED["device_id"], "text")
        self.assertRegex(out, r"^dev \[\[id:1\]\]$")

    def test_json_entity_id_in_unrelated_key_is_an_entity(self):
        out = scrub.scrub_json({"zzz": "light.kitchen_strip"})
        self.assertRegex(out["zzz"], r"^\[\[entity:1\]\]$")

    def test_json_ulid_in_unrelated_key_is_an_id(self):
        out = scrub.scrub_json({"zzz": PLANTED["ulid"]})
        self.assertRegex(out["zzz"], r"^\[\[id:1\]\]$")

    def test_json_token_keys_give_token_marker(self):
        out = scrub.scrub_json({"access_token": "short1", "password": "pw"})
        self.assertEqual(out, {"access_token": "[[token]]", "password": "[[token]]"})

    def test_json_ssid_and_person_keys(self):
        out = scrub.scrub_json({"ssid": "Net A", "user": "Ann"})
        self.assertRegex(out["ssid"], r"^\[\[ssid:1\]\]$")
        self.assertRegex(out["user"], r"^\[\[person:1\]\]$")

    def test_text_rule_markers(self):
        cases = {
            "wifi:connected with Net B, aid = 1": "wifi:connected with [[ssid:1]], aid = 1",
            "ssid=Net B": "ssid=[[ssid:1]]",
            "http://10.9.8.7:8123/x": "http://[[ip:1]]:8123/x",
            "http://synth-box.example-lan.test:8123/x": "http://[[host:1]]:8123/x",
            "hostname: synthbox": "hostname: [[host:1]]",
            "https://ha.synth.duckdns.org/": "https://[[host:1]]/",
            "see light.kitchen_strip now": "see [[entity:1]] now",
            "aa-bb-cc-dd-ee-ff": "[[mac:1]]",
            "user_id: abc": "user_id: [[id:1]]",
            "pass http://admin:pw1@host.synth.test/": "pass http://[[token]]@[[host:1]]/",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(scrub.scrub_text(raw, "text"), expected)

    def test_serial_bare_serial_becomes_mac_but_text_needs_context(self):
        self.assertEqual(scrub.scrub_text("dev " + PLANTED["usb_serial"], "serial"), "dev [[mac:1]]")
        self.assertEqual(scrub.scrub_text("dev " + PLANTED["usb_serial"], "text"), "dev " + PLANTED["usb_serial"])


class Surface(unittest.TestCase):
    def test_declared_markers_exist(self):
        for kind in ("token", "host", "ip", "mac", "ssid", "entity", "person", "id"):
            self.assertIn(kind, scrub.REDACTIONS)

    def test_public_names(self):
        for name in ("scrub_json", "scrub_text", "REDACTIONS", "main", "scrub"):
            self.assertTrue(hasattr(scrub, name), name)


if __name__ == "__main__":
    unittest.main()
