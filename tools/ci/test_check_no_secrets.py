#!/usr/bin/env python3
"""Tests for check_no_secrets.sh. Every case copies the script into a throwaway git
repository and plants synthetic values built at run time, so no token-shaped literal lives
in this file and nothing is ever planted in this repository."""
import base64
import json
import os
import secrets
import shutil
import string
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "check_no_secrets.sh"
ALNUM = string.ascii_letters + string.digits
GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
    GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
)


def b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def rand(n):
    return "".join(secrets.choice(ALNUM) for _ in range(n))


def jwt():
    header = b64u(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = b64u(json.dumps({"iss": secrets.token_hex(16), "exp": 2000000000}).encode())
    return "%s.%s.%s" % (header, payload, b64u(secrets.token_bytes(32)))


class Repo:
    def __init__(self, tmp):
        self.root = Path(tmp)
        subprocess.run(["git", "-C", str(self.root), "init", "-q", "-b", "main"], env=GIT_ENV, check=True)
        (self.root / "tools/ci").mkdir(parents=True)
        shutil.copy(SCRIPT, self.root / "tools/ci/check_no_secrets.sh")
        self.add("README.md", "# clean\n")
        self.commit()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], env=GIT_ENV, check=True,
                              capture_output=True, text=True).stdout

    def add(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.git("add", name)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x", "--allow-empty")

    def run(self, *args, local=None):
        env = dict(os.environ)
        env.pop("MA_LOCAL_DIR", None)
        if local:
            env["MA_LOCAL_DIR"] = str(local)
        return subprocess.run([str(self.root / "tools/ci/check_no_secrets.sh"), *args], env=env,
                              capture_output=True, text=True, cwd=self.root)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Repo(self._tmp.name)

    def assertClean(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK", result.stdout)

    def assertFlagged(self, result, rule, *planted):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("%s shape" % rule, result.stderr)
        self.assertIn("::error::", result.stderr)
        for value in planted:  # the matched text must never be echoed
            self.assertNotIn(value, result.stdout + result.stderr)


class Shapes(Base):
    def test_clean_repository_passes(self):
        self.assertClean(self.repo.run())

    def test_jwt_is_flagged_with_file_and_line_only(self):
        token = jwt()
        self.repo.add("docs/notes.md", "line one\nHA token: %s\n" % token)
        self.repo.commit()
        result = self.repo.run()
        self.assertFlagged(result, "jwt", token)
        self.assertIn("docs/notes.md:2", result.stderr)

    def test_bearer_header_is_flagged(self):
        value = rand(40)
        self.repo.add("req.txt", "Authorization: Bearer %s\n" % value)
        self.repo.commit()
        self.assertFlagged(self.repo.run(), "bearer", value)

    def test_wifi_psk_literal_is_flagged(self):
        value = rand(16)
        self.repo.add("net.conf", 'ssid = "x"\npsk = "%s"\n' % value)
        self.repo.commit()
        self.assertFlagged(self.repo.run(), "psk", value)

    def test_wifi_password_literal_in_code_is_flagged(self):
        value = rand(14)
        self.repo.add("main.c", 'static const char *wifi_password = "%s";\n' % value)
        self.repo.commit()
        self.assertFlagged(self.repo.run(), "psk", value)

    def test_documented_markers_and_placeholders_pass(self):
        self.repo.add("docs/ok.md", "\n".join([
            "Authorization: Bearer [[token]]",
            "Authorization: Bearer <your token here>",
            'Authorization: Bearer %s',
            'headers = {"Authorization": "Bearer " + token}',
            'psk = "[[redacted:24]]"',
            'wifi_password = "xxxxxxxxxxxx"',
            'psk = "${PSK}"',
            'wpa_passphrase = "<passphrase>"',
            "password: [[redacted:24]]",
            "",
        ]))
        self.repo.commit()
        self.assertClean(self.repo.run())

    def test_a_hash_is_not_a_secret(self):
        self.repo.add("docs/h.md", "sha256: %s\ncommit %s\n" % (secrets.token_hex(32), secrets.token_hex(20)))
        self.repo.commit()
        self.assertClean(self.repo.run())


class StagedMode(Base):
    def test_staged_flags_what_is_in_the_index_only(self):
        token = jwt()
        self.repo.add("staged.txt", "t: %s\n" % token)  # staged, not committed
        self.assertFlagged(self.repo.run("--staged"), "jwt", token)

    def test_staged_ignores_a_secret_in_an_untracked_file(self):
        (self.repo.root / "loose.txt").write_text("t: %s\n" % jwt())
        self.assertClean(self.repo.run("--staged"))

    def test_unknown_option_is_a_usage_error(self):
        self.assertEqual(self.repo.run("--wat").returncode, 2)


class PrivatePaths(Base):
    def test_tracked_local_and_planning_files_and_env_are_flagged(self):
        for name in (".local/board.json", ".planning/STATE.md", "app/.env"):
            with self.subTest(name=name):
                self.repo.add(name, "x\n")
                self.repo.commit()
                result = self.repo.run()
                self.assertEqual(result.returncode, 1)
                self.assertIn(name, result.stderr)
                self.repo.git("rm", "-q", "-f", name)
                self.repo.commit()


class BoardIdentifiers(Base):
    def setUp(self):
        super().setUp()
        self.local = Path(self._tmp.name) / "private"
        self.local.mkdir()
        self.mac = secrets.token_hex(6)
        self.serial = secrets.token_hex(6).upper()
        (self.local / "board.json").write_text(json.dumps({"mac": self.mac, "usb_serial": self.serial}))

    def spellings(self):
        pairs = [self.mac[i:i + 2] for i in range(0, 12, 2)]
        return [self.mac, ":".join(pairs), "-".join(pairs), ":".join(pairs).upper()]

    def test_every_spelling_of_the_mac_is_flagged_without_printing_it(self):
        for spelling in self.spellings():
            with self.subTest(spelling=spelling):
                self.repo.add("docs/log.md", "device %s booted\n" % spelling)
                self.repo.commit()
                result = self.repo.run(local=self.local)
                self.assertFlagged(result, "board", spelling, self.mac)
                self.assertIn("docs/log.md:1", result.stderr)

    def test_usb_serial_is_flagged(self):
        self.repo.add("docs/log.md", "usb %s\n" % self.serial.lower())
        self.repo.commit()
        self.assertFlagged(self.repo.run(local=self.local), "board", self.serial, self.serial.lower())

    def test_without_board_json_the_check_is_skipped(self):
        self.repo.add("docs/log.md", "device %s booted\n" % self.mac)
        self.repo.commit()
        self.assertClean(self.repo.run())  # no MA_LOCAL_DIR, no .local/board.json


if __name__ == "__main__":
    unittest.main()
