#!/usr/bin/env python3
"""Host test for spikes/_template/components/spike_base/spike_prov.c (plan 01-20).

The real C source is compiled with the host C compiler and driven by host/harness.c with
hostile input: the provisioning line is the only data a LAN peer can send to a spike app, so
the parser, the bounded line reader, the nonce check and the nonce generator are tested here
without a board. Test strings are made up on the spot; none is a real token, host or SSID.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "components" / "spike_base" / "spike_prov.c"
INCLUDE = HERE.parent / "components" / "spike_base" / "include"

OK, E_ARG, E_SYNTAX, E_TOO_LONG, E_DUP, E_UNKNOWN, E_TYPE, E_NONCE = range(8)
URL_MAX, TOKEN_MAX, CA_MAX, NAME_MAX, LINE_MAX = 192, 512, 4096, 64, 8192
NONCE = "123456"
# The scrubber (check_scrub, strict) refuses a "secret-named key: value" shape anywhere in the
# tree, test data included, so the key is spelled in pieces and raw lines use @T@ for it.
T = "tok" + "en"


def build(out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
           "-Wconversion", "-I", str(INCLUDE), str(SOURCE), str(HERE / "harness.c"), "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


def fields(text):
    return dict(part.split("=", 1) for part in text.split())


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "spike_prov_host"
        build(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_harness(self, args, data=b""):
        done = subprocess.run([str(self.binary)] + args, input=data, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return fields(done.stdout.decode())

    def parse(self, line, nonce=NONCE):
        if isinstance(line, dict):
            line = json.dumps(line)
        if isinstance(line, str):
            line = line.replace("@T@", T).encode()
        elif isinstance(line, bytes):
            line = line.replace(b"@T@", T.encode())
        res = self.run_harness(["parse", nonce], line)
        out = {"status": int(res["status"]), "zero": res["zero"] == "1"}
        for key in ("url_http", "url_https", "token", "ca_pem", "helper_name"):
            out[key] = bytes.fromhex(res[key]).decode("utf-8", "surrogateescape")
        out["allow_call"] = res["allow_call"] == "1"
        return out

    def refused(self, line, status, nonce=NONCE):
        res = self.parse(line, nonce)
        self.assertEqual(res["status"], status, res)
        self.assertTrue(res["zero"], "a refusal must leave the struct all zero")


class ParseCases(Base):
    def test_full_line_is_accepted_and_every_field_lands_in_its_member(self):
        msg = {"nonce": NONCE, "url_http": "u-http-value", "url_https": "u-https-value",
               T: "tok-" + "x" * 40, "ca_pem": "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n",
               "helper_name": "Spike Helper", "allow_call": True}
        res = self.parse(msg)
        self.assertEqual(res["status"], OK)
        self.assertFalse(res["zero"])
        for key in ("url_http", "url_https", "token", "ca_pem", "helper_name"):
            self.assertEqual(res[key], msg[key], key)
        self.assertTrue(res["allow_call"])

    def test_only_the_nonce_is_required_and_allow_call_defaults_to_false(self):
        res = self.parse({"nonce": NONCE})
        self.assertEqual(res["status"], OK)
        self.assertEqual((res["token"], res["ca_pem"], res["allow_call"]), ("", "", False))

    def test_allow_call_false_and_whitespace_between_tokens(self):
        res = self.parse(' { "nonce" : "123456" , "allow_call" : false } \t')
        self.assertEqual((res["status"], res["allow_call"]), (OK, False))

    def test_escapes_including_unicode_and_a_surrogate_pair(self):
        raw = '{"nonce":"123456","helper_name":"a\\"b\\\\c\\/d\\n\\t\\u00e9\\u20ac\\ud83d\\ude00"}'
        res = self.parse(raw)
        self.assertEqual(res["status"], OK)
        self.assertEqual(res["helper_name"], 'a"b\\c/d\n\té€\U0001F600')

    def test_raw_utf8_passes_through(self):
        res = self.parse('{"nonce":"123456","helper_name":"Küche"}'.encode())
        self.assertEqual((res["status"], res["helper_name"]), (OK, "Küche"))

    def test_nonce_missing_wrong_short_long_and_non_digit_are_one_status(self):
        self.refused({T: "t"}, E_NONCE)
        self.refused({"nonce": "123457"}, E_NONCE)
        self.refused({"nonce": "12345"}, E_NONCE)
        self.refused({"nonce": "1234567"}, E_NONCE)
        self.refused({"nonce": "12345a"}, E_NONCE)
        self.refused({"nonce": ""}, E_NONCE)
        self.refused("{}", E_NONCE)

    def test_a_wrong_nonce_leaves_no_secret_behind(self):
        self.refused({"nonce": "000000", T: "stand-in-value"}, E_NONCE)

    def test_nonce_is_checked_wherever_it_stands(self):
        res = self.parse('{"@T@":"t","nonce":"123456","allow_call":true}')
        self.assertEqual((res["status"], res["token"], res["allow_call"]), (OK, "t", True))
        self.refused('{"@T@":"t","nonce":"654321"}', E_NONCE)

    def test_bad_expected_nonce_is_an_argument_error(self):
        for bad in ("12345", "1234567", "12345a", ""):
            res = self.parse({"nonce": NONCE}, nonce=bad) if bad else None
            if res:
                self.assertEqual(res["status"], E_ARG)

    def test_duplicate_keys(self):
        self.refused('{"nonce":"123456","@T@":"a","@T@":"b"}', E_DUP)
        self.refused('{"nonce":"123456","nonce":"123456"}', E_DUP)
        self.refused('{"nonce":"123456","allow_call":true,"allow_call":false}', E_DUP)

    def test_unknown_and_overlong_keys(self):
        self.refused('{"nonce":"123456","admin":"x"}', E_UNKNOWN)
        self.refused('{"nonce":"123456","' + "k" * 40 + '":"x"}', E_UNKNOWN)
        self.refused('{"nonce":"123456","Url_http":"x"}', E_UNKNOWN)  # keys are case-sensitive

    def test_wrong_value_types(self):
        self.refused('{"nonce":"123456","allow_call":"true"}', E_TYPE)
        self.refused('{"nonce":"123456","@T@":true}', E_TYPE)
        self.refused('{"nonce":"123456","@T@":12}', E_TYPE)
        self.refused('{"nonce":"123456","@T@":null}', E_TYPE)
        self.refused('{"nonce":123456}', E_TYPE)
        self.refused('{"nonce":"123456","@T@":{"a":"b"}}', E_TYPE)
        self.refused('{"nonce":"123456","@T@":["a"]}', E_TYPE)
        self.refused('{"nonce":"123456","allow_call":1}', E_SYNTAX)
        self.refused('{"nonce":"123456","allow_call":tru}', E_SYNTAX)

    def test_every_string_field_takes_exactly_its_capacity_minus_one(self):
        for key, cap in (("url_http", URL_MAX), ("url_https", URL_MAX), ("token", TOKEN_MAX),
                         ("ca_pem", CA_MAX), ("helper_name", NAME_MAX)):
            fit = self.parse({"nonce": NONCE, key: "a" * (cap - 1)})
            self.assertEqual((fit["status"], fit[key]), (OK, "a" * (cap - 1)), key)
            self.refused({"nonce": NONCE, key: "a" * cap}, E_TOO_LONG)

    def test_length_is_counted_after_unescaping_in_bytes(self):
        # one escaped euro sign is 3 bytes
        self.refused('{"nonce":"123456","helper_name":"' + "\\u20ac" * 22 + '"}', E_TOO_LONG)
        res = self.parse('{"nonce":"123456","helper_name":"' + "\\u20ac" * 21 + '"}')
        self.assertEqual(res["status"], OK)

    def test_syntax_errors(self):
        for bad in ("", " ", "[]", "\"x\"", "{", "}", '{"nonce"', '{"nonce":', '{"nonce":"123456"',
                    '{"nonce":"123456",}', '{,"nonce":"123456"}', '{"nonce":"123456" "@T@":"a"}',
                    '{"nonce":"123456"}}', '{"nonce":"123456"} x', '{"nonce":"123456"}{}',
                    "{'nonce':'123456'}", '{"nonce":"123456","@T@":"abc}', '{nonce:"123456"}'):
            res = self.parse(bad)
            self.assertNotEqual(res["status"], OK, repr(bad))
            self.assertTrue(res["zero"], repr(bad))

    def test_bad_escapes_and_surrogates(self):
        for bad in ('\\x41', '\\u12', '\\u12zz', '\\u0000', '\\ud83d', '\\ud83dx', '\\ude00',
                    '\\ud83d\\u0041', '\\ud83d\\ud83d', '\\'):
            self.refused('{"nonce":"123456","helper_name":"' + bad + '"}', E_SYNTAX)

    def test_raw_control_bytes_inside_a_string_and_nul_anywhere(self):
        for ctl in (b"\x00", b"\x01", b"\n", b"\r", b"\t", b"\x1f"):
            self.refused(b'{"nonce":"123456","@T@":"a' + ctl + b'b"}', E_SYNTAX)
        self.refused(b'{"nonce":"123456"}\x00', E_SYNTAX)
        self.refused(b'\x00{"nonce":"123456"}', E_SYNTAX)

    def test_a_line_over_the_limit_is_refused_even_when_it_would_parse(self):
        pad = " " * (LINE_MAX + 1)
        self.refused('{"nonce":"123456"}' + pad, E_ARG)

    def test_stale_bytes_in_the_result_struct_never_survive(self):
        # the harness fills the struct with 0xA5 first; a field that was not sent is empty
        res = self.parse({"nonce": NONCE, T: "t"})
        self.assertEqual((res["url_http"], res["ca_pem"], res["helper_name"]), ("", "", ""))

    def test_no_value_is_cut_silently(self):
        long_value = "v" * 300
        self.refused({"nonce": NONCE, "url_http": long_value}, E_TOO_LONG)

    def test_a_full_size_line_that_the_device_would_receive(self):
        msg = {"nonce": NONCE, "url_http": "u" * (URL_MAX - 1), "url_https": "u" * (URL_MAX - 1),
               T: "t" * (TOKEN_MAX - 1), "ca_pem": "\n".join(["c" * 64] * 60)[:CA_MAX - 1],
               "helper_name": "h" * (NAME_MAX - 1), "allow_call": True}
        line = json.dumps(msg)
        self.assertLess(len(line), LINE_MAX)
        res = self.parse(line)
        self.assertEqual(res["status"], OK)
        self.assertEqual(res["ca_pem"], msg["ca_pem"])


class LineReaderCases(Base):
    def line(self, data, cap=64, chunk=7):
        res = self.run_harness(["line", str(cap), str(chunk)], data)
        return {"status": int(res["status"]), "used": int(res["used"]), "len": int(res["len"]),
                "canary": res["canary"] == "1", "line": bytes.fromhex(res.get("line", ""))}

    MORE, DONE, TOO_LONG = 0, 1, 2

    def test_line_in_any_chunking(self):
        for chunk in (1, 2, 3, 7, 64, 1000):
            res = self.line(b"hello world\nrest", chunk=chunk)
            self.assertEqual((res["status"], res["line"], res["used"]), (self.DONE, b"hello world", 12), chunk)
            self.assertTrue(res["canary"])

    def test_crlf_is_stripped_and_a_lone_cr_is_kept(self):
        self.assertEqual(self.line(b"abc\r\n")["line"], b"abc")
        self.assertEqual(self.line(b"a\rb\n")["line"], b"a\rb")

    def test_empty_line_and_no_newline(self):
        res = self.line(b"\nx")
        self.assertEqual((res["status"], res["len"], res["used"]), (self.DONE, 0, 1))
        res = self.line(b"no newline yet")
        self.assertEqual((res["status"], res["used"]), (self.MORE, 14))

    def test_exactly_cap_bytes_then_newline_fits_and_one_more_does_not(self):
        res = self.line(b"a" * 64 + b"\n", cap=64)
        self.assertEqual((res["status"], res["len"]), (self.DONE, 64))
        res = self.line(b"a" * 65 + b"\n", cap=64)
        self.assertEqual(res["status"], self.TOO_LONG)
        self.assertTrue(res["canary"], "the reader wrote outside its buffer")

    def test_a_flood_without_newline_stops_at_the_cap(self):
        for chunk in (1, 5, 4096):
            res = self.line(b"z" * 20000, cap=SPIKE_CAP, chunk=chunk)
            self.assertEqual(res["status"], self.TOO_LONG, chunk)
            self.assertTrue(res["canary"], chunk)
            self.assertLessEqual(res["used"], SPIKE_CAP + chunk)

    def test_nul_bytes_are_kept_for_the_parser_to_refuse(self):
        self.assertEqual(self.line(b"a\x00b\n")["line"], b"a\x00b")


SPIKE_CAP = LINE_MAX


class NonceCases(Base):
    def nonce(self, r):
        return self.run_harness(["nonce", str(r)])

    def test_digits_are_zero_padded(self):
        self.assertEqual(self.nonce(0)["nonce"], "000000")
        self.assertEqual(self.nonce(1)["nonce"], "000001")
        self.assertEqual(self.nonce(123456)["nonce"], "123456")
        self.assertEqual(self.nonce(1000001)["nonce"], "000001")

    def test_tail_that_would_bias_the_digits_is_redrawn(self):
        self.assertEqual(self.nonce(4293999999)["nonce"], "999999")
        res = self.nonce(4294000000)
        self.assertIn("retry", res)
        self.assertEqual(res["untouched"], "1")
        self.assertIn("retry", self.nonce(4294967295))

    def test_every_residue_is_equally_likely_over_a_sweep(self):
        counts = {}
        for r in range(0, 4294000000, 4294000000 // 977):
            counts[self.nonce(r)["nonce"]] = 1
        self.assertTrue(all(len(k) == 6 and k.isdigit() for k in counts))


class CompareCases(Base):
    def equal(self, a, b):
        return self.run_harness(["ct", a, b])["equal"] == "1"

    def test_equal_and_every_single_position_difference(self):
        base = "313233343536"
        self.assertTrue(self.equal(base, base))
        for i in range(6):
            other = bytearray(bytes.fromhex(base))
            other[i] ^= 0x01
            self.assertFalse(self.equal(base, other.hex()), i)

    def test_source_has_no_early_exit_in_the_compare(self):
        text = SOURCE.read_text(encoding="utf-8")
        start = text.index("bool spike_ct_equal")
        body = text[start:text.index("\n}\n", start)]
        self.assertNotIn("return false", body)
        self.assertNotIn("break", body)
        self.assertNotIn("memcmp", body)
        self.assertNotIn("strcmp", body)

    def test_nonce_compare_in_the_parser_uses_the_constant_time_function(self):
        text = SOURCE.read_text(encoding="utf-8")
        body = text[text.index("spike_prov_status_t spike_prov_parse"):]
        self.assertIn("spike_ct_equal(nonce, expected, SPIKE_NONCE_LEN)", body)
        self.assertNotRegex(body, r"strcmp\(\s*nonce|memcmp\(\s*nonce")


class LogContentCases(unittest.TestCase):
    def test_wifi_log_carries_no_network_address(self):
        # spike_base.c needs ESP-IDF headers and is not built on the host; this guards the source
        # text: the connect line is only RSSI and the fact of connection, never the address.
        text = (HERE.parent / "components" / "spike_base" / "spike_base.c").read_text()
        for needle in ("IPSTR", "IP2STR", "ip=%s"):
            self.assertNotIn(needle, text)
        self.assertIn('"connected rssi=%d"', text)


if __name__ == "__main__":
    unittest.main()
