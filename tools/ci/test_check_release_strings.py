"""Tests for tools/ci/check_release_strings.py (SAFE-05).

Every planted value is generated at run time with `secrets` and assembled from pieces, so
no secret-shaped literal is committed (tools/ci/check_no_secrets.sh and gitleaks read this
file). Temporary directories only; the scanner runs as a subprocess so exit codes are real.

    python3 -m unittest discover -s tools/ci -p 'test_check_release_strings.py'
"""
import importlib.util
import json
import os
import secrets
import shutil
import string
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCANNER = HERE / "check_release_strings.py"
HAVE_STRINGS = shutil.which("strings") is not None
ENGINES = ("python", "gnu") if HAVE_STRINGS else ("python",)
NO_STRINGS = "GNU strings is not installed here"

SPEC = importlib.util.spec_from_file_location("check_release_strings", SCANNER)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

IRISFW = "mosaico-assist-1.0.0.irisfw"
BASE64 = string.ascii_letters + string.digits + "+/"


def run_text(prefix, count=24):
    """A printable run of filler that has no rule shape."""
    return prefix + "_" + "".join(secrets.choice(string.ascii_lowercase) for _ in range(count))


def blob(*runs):
    """Bytes holding each run between NUL bytes (so strings sees them as separate runs)."""
    return b"\x00\x01" + b"\x00".join(r.encode("ascii") if isinstance(r, str) else r for r in runs) + b"\x00\x02"


def pem_header(kind="RSA PRIVATE KEY"):
    return "-----" + "BEGIN " + kind + "-----"


def pem_end(kind="RSA PRIVATE KEY"):
    return "-----" + "END " + kind + "-----"


def fake_jwt():
    def segment():
        return "eyJ" + secrets.token_urlsafe(24)
    return segment() + "." + segment() + "." + secrets.token_urlsafe(24)


CLEAN_APP = blob(
    run_text("clean_app_run"),
    # mbedTLS PEM parser constants: headers and END lines, no body (RESEARCH Pitfall 4)
    pem_header("RSA PRIVATE KEY"), pem_end("RSA PRIVATE KEY"),
    pem_header("EC PRIVATE KEY"), pem_end("EC PRIVATE KEY"),
    pem_header("PRIVATE KEY"), pem_end("PRIVATE KEY"),
    pem_header("ENCRYPTED PRIVATE KEY"), pem_end("ENCRYPTED PRIVATE KEY"),
    '"Authorization": "Bearer <token>"',
    "password token secret api_key field names",
    "https://mosaico.local/setup/mock",
)


def zip_bytes(members):
    import io
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members:
            archive.writestr(zipfile.ZipInfo(name), data)
    return buffer.getvalue()


def clean_irisfw(extra_members=None):
    members = [
        ("manifest.json", b'{"release": "1.0.0", "schema": "esp-iris-system-update/0.2"}'),
        ("ota_0.bin", blob(run_text("irisfw_app_run"))),
        ("system.bin", blob(run_text("irisfw_system_run"))),
        ("ui_apps.bin", blob(run_text("irisfw_ui_run"))),
    ]
    return zip_bytes(members + list(extra_members or []))


class ScannerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.dist = self.tmp / "dist"
        self.dist.mkdir()

    def put(self, name, data):
        path = self.dist / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def clean_dist(self):
        self.put("Mosaico-Claw.bin", CLEAN_APP)
        self.put("system.bin", blob(run_text("system_run")))
        self.put("ui_apps.bin", blob(run_text("ui_run")))
        self.put("flasher_args.json", b'{"flash_files": {"0x210000": "Mosaico-Claw.bin"}}')
        self.put("build-manifest.json", b'{"project_version": "1.0.0", "schema": 1}')
        self.put("manifest-update.json", b'{"version": "1.0.0", "name": "mosaico-assist update"}')
        self.put("SHA256SUMS", ("0" * 64 + "  system.bin\n").encode("ascii"))
        self.put(IRISFW, clean_irisfw())

    def scan(self, *extra, engine="python", env_extra=None, directory=None):
        env = dict(os.environ, MA_LOCAL_DIR=str(self.tmp))  # never the real board.json
        env.update(env_extra or {})
        command = [sys.executable, str(SCANNER), str(directory or self.dist), "--engine", engine] + list(extra)
        return subprocess.run(command, capture_output=True, text=True, env=env, timeout=120)

    def assertFinding(self, result, rule, where=None):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        lines = [l for l in result.stdout.splitlines() if l.startswith(rule + ": ")]
        self.assertTrue(lines, "no %s finding in:\n%s" % (rule, result.stdout))
        if where:
            self.assertTrue(any(where in l for l in lines), "no %s finding naming %s:\n%s" % (rule, where, lines))
        return lines[0]


class CleanTests(ScannerCase):
    def test_clean_dist_passes_with_the_real_images_known_constants(self):
        # the four mbedTLS PEM header constants with END lines and no body, the Bearer
        # placeholder, credential-ish field names and an mDNS host name are not findings
        self.clean_dist()
        for engine in ENGINES:
            with self.subTest(engine=engine):
                result = self.scan(engine=engine)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("check_release_strings: PASS (8 assets, 4 members, ", result.stdout)

    @unittest.skipUnless(HAVE_STRINGS, NO_STRINGS)
    def test_gnu_and_python_engines_give_the_same_runs(self):
        data = b"\xff" * 5 + b"short\x00" + b"exactly8" + b"\x01" + b"tab\tinside run ok" + b"\x80" + \
            b"x" * 300 + b"\n" + b"seven77" + b"\x00" + b"last run here"
        self.assertEqual(MODULE.runs_python(data), MODULE.runs_gnu(data, shutil.which("strings")))

    def test_no_assets_is_not_a_pass(self):
        result = self.scan()
        self.assertFinding(result, "empty-scan")

    def test_report_holds_counts_and_no_text(self):
        self.clean_dist()
        report = self.tmp / "report.json"
        result = self.scan("--json-out", str(report))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(data["verdict"], "PASS")
        self.assertGreater(data["assets"]["Mosaico-Claw.bin"]["runs"], 5)
        self.assertEqual(sorted(data["assets"][IRISFW]["members"]),
                         ["manifest.json", "ota_0.bin", "system.bin", "ui_apps.bin"])
        self.assertNotIn("clean_app_run", report.read_text(encoding="utf-8"))


class PlantedSecretTests(ScannerCase):
    def test_jwt_in_an_irisfw_member_names_asset_member_and_offset_and_never_the_value(self):
        self.clean_dist()
        token = fake_jwt()
        prefix = b"\x00" * 7 + blob(run_text("before_jwt"))
        member = prefix + token.encode("ascii") + b"\x00tail"
        offset = len(prefix)
        self.put(IRISFW, zip_bytes([
            ("manifest.json", b'{"release": "1.0.0"}'), ("system.bin", member)]))
        report = self.tmp / "report.json"
        for engine in ENGINES:
            with self.subTest(engine=engine):
                result = self.scan("--json-out", str(report), engine=engine)
                line = self.assertFinding(result, "jwt", IRISFW + "!system.bin")
                self.assertEqual(line, "jwt: %s!system.bin:%d" % (IRISFW, offset))
                for text in (result.stdout, result.stderr, report.read_text(encoding="utf-8")):
                    self.assertNotIn(token, text)
                    self.assertNotIn(token[3:20], text)

    def test_pem_header_with_a_body_is_a_finding_but_without_one_is_not(self):
        self.clean_dist()
        body = "".join(secrets.choice(BASE64) for _ in range(64))
        self.put("system.bin", blob(pem_header("PRIVATE KEY"), body, pem_end("PRIVATE KEY")))
        result = self.scan()
        self.assertFinding(result, "pem-body", "system.bin")
        self.assertNotIn(body, result.stdout + result.stderr)

    def test_pem_body_after_other_runs_within_three_is_found_and_the_base64_table_is_not_a_body(self):
        self.clean_dist()
        body = "".join(secrets.choice(BASE64) for _ in range(70))
        self.put("system.bin", blob(pem_header(), "filler one here", "filler two here", body))
        self.assertFinding(self.scan(), "pem-body")
        table = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        self.put("system.bin", blob(pem_header(), pem_end(), table, "table = " + table))
        self.assertEqual(self.scan().returncode, 0)

    def test_bearer_with_a_long_token_is_a_finding(self):
        self.clean_dist()
        token = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32))
        self.put("system.bin", blob("Authorization: Bearer " + token))
        result = self.scan()
        self.assertFinding(result, "bearer", "system.bin")
        self.assertNotIn(token, result.stdout + result.stderr)

    def test_build_path_is_a_finding(self):
        self.clean_dist()
        self.put("Mosaico-Claw.bin", blob("/wo" + "rk/build-ci/x.c"))
        self.assertFinding(self.scan(), "build-path", "Mosaico-Claw.bin")

    def test_cloud_key_shapes_are_findings(self):
        self.clean_dist()
        upper = string.ascii_uppercase + string.digits
        aws = "AK" + "IA" + "".join(secrets.choice(upper) for _ in range(16))
        github = "gh" + "p_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))
        for value in (aws, github):
            with self.subTest(shape=value[:4]):
                self.put("system.bin", blob("key=" + value))
                result = self.scan()
                self.assertFinding(result, "cloud-key", "system.bin")
                self.assertNotIn(value, result.stdout + result.stderr)

    def test_psk_literal_is_a_finding_and_a_placeholder_is_not(self):
        self.clean_dist()
        literal = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(14))
        self.put("system.bin", blob("wifi_" + "password" + '="' + literal + '"'))
        self.assertFinding(self.scan(), "psk")
        self.put("system.bin", blob("wifi_" + "password" + '="%s' + '" format string'))
        self.assertEqual(self.scan().returncode, 0)

    def test_board_identifier_is_a_finding_when_a_board_file_is_given(self):
        self.clean_dist()
        mac = secrets.token_hex(6)
        pairs = ":".join(mac[i:i + 2] for i in range(0, 12, 2))
        (self.tmp / "elsewhere").mkdir()
        board = self.tmp / "elsewhere" / "board.json"
        board.write_text(json.dumps({"mac": mac, "usb_serial": "x"}), encoding="utf-8")
        self.put("system.bin", blob("device " + pairs.upper() + " seen"))
        result = self.scan("--board-json", str(board))
        self.assertFinding(result, "board", "system.bin")
        self.assertNotIn(pairs, (result.stdout + result.stderr).lower())
        self.assertEqual(self.scan().returncode, 0)  # no board file given: the rule is off


class AssetRuleTests(ScannerCase):
    def test_denied_names_are_findings_and_never_scanned_as_assets(self):
        for name in ("Mosaico-Claw.elf", "Mosaico-Claw.map", "key.pem", "sdkconfig", ".env",
                     "bootloader.bin", "partition-table.bin", "ota_data_initial.bin"):
            with self.subTest(name=name):
                self.setUp()
                self.clean_dist()
                self.put(name, blob(run_text("denied_asset_run")))
                self.assertFinding(self.scan(), "asset-denied", name)

    def test_unknown_name_and_subdirectory_are_asset_name_findings(self):
        self.clean_dist()
        self.put("notes.txt", b"hello hello hello")
        self.put("sub/system.bin", blob(run_text("in_subdirectory")))
        result = self.scan()
        self.assertFinding(result, "asset-name", "notes.txt")
        self.assertIn("asset-name: sub", result.stdout)

    def test_an_asset_with_no_runs_is_a_finding_never_a_pass(self):
        self.clean_dist()
        self.put("system.bin", b"")
        self.assertFinding(self.scan(), "empty-scan", "system.bin")
        self.put("system.bin", b"\x00\x01\x02" * 100)
        self.assertFinding(self.scan(), "empty-scan", "system.bin")
        self.put("system.bin", blob(run_text("system_run")))
        self.put(IRISFW, zip_bytes([("manifest.json", b'{"release": "1.0.0"}'), ("ui_apps.bin", b"\x00" * 64)]))
        self.assertFinding(self.scan(), "empty-scan", IRISFW + "!ui_apps.bin")


class CannotJudgeTests(ScannerCase):
    def test_seventeen_members_is_exit_two(self):
        self.clean_dist()
        self.put(IRISFW, zip_bytes([("m%d.bin" % i, blob(run_text("member"))) for i in range(17)]))
        result = self.scan()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("cannot", result.stderr)

    def test_a_member_name_with_dot_dot_or_slash_is_exit_two(self):
        self.clean_dist()
        for name in ("../x", "sub/x.bin"):
            with self.subTest(name=name):
                self.put(IRISFW, zip_bytes([("manifest.json", b'{"release": "1.0.0"}'),
                                            (name, blob(run_text("member")))]))
                self.assertEqual(self.scan().returncode, 2)

    def test_a_zip_over_the_uncompressed_cap_is_exit_two(self):
        self.clean_dist()
        import io
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for number in range(3):
                archive.writestr("big%d.bin" % number, b"a" * (24 * 1024 * 1024))
        self.put(IRISFW, buffer.getvalue())
        self.assertEqual(self.scan().returncode, 2)

    def test_an_irisfw_that_is_not_a_zip_is_exit_two(self):
        self.clean_dist()
        self.put(IRISFW, b"this is not a zip archive at all")
        self.assertEqual(self.scan().returncode, 2)

    @unittest.skipUnless(HAVE_STRINGS, NO_STRINGS)
    def test_engine_gnu_without_strings_is_exit_two_and_never_falls_back(self):
        self.clean_dist()
        result = self.scan(engine="gnu", env_extra={"PATH": ""})
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("cannot", result.stderr)
        self.assertNotIn("PASS", result.stdout)

    def test_usage_errors_are_64(self):
        result = subprocess.run([sys.executable, str(SCANNER)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 64)
        result = subprocess.run([sys.executable, str(SCANNER), str(self.dist), "--engine", "perl"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 64)


if __name__ == "__main__":
    unittest.main()
