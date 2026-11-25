#!/usr/bin/env python3
"""Tests for check_scrub.py: the skipped public-digest lines are skipped, and a secret
planted in the same files, on the same keys, or with the same shapes is still caught.
Values are generated at run time; nothing token-shaped is written in this file."""
import base64
import json
import secrets
import string
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_scrub as cs  # noqa: E402

ALNUM = string.ascii_letters + string.digits
PIN = secrets.token_hex(20)          # a commit SHA pinned in UPSTREAM.md
OTHER_SHA = secrets.token_hex(20)    # a 40-hex value that is not pinned anywhere
DIGEST = secrets.token_hex(32)       # a public digest listed for reproducibility.json
OTHER_DIGEST = secrets.token_hex(32)

LOCK = """dependencies:
  esp-mosaico-bsp:
    dependencies:
    - git: https://github.com/esp-mosaico/esp-mosaico-bsp.git
      name: espressif/spi_nand_flash
      version: %(pin)s
    source:
      git: https://github.com/esp-mosaico/esp-mosaico-bsp.git
      type: git
    version: %(pin)s
direct_dependencies:
- esp-mosaico-bsp
manifest_hash: %(digest)s
target: esp32s31
version: 3.0.0
""" % {"pin": PIN, "digest": secrets.token_hex(32)}

REPRO = json.dumps({
    "lock_equal": True,
    "parts": [{"file": "app/app.bin", "sha256_a": DIGEST, "sha256_b": DIGEST, "equal": True}],
}, indent=2) + "\n"

UPSTREAM = "| component | pin | where enforced |\n| --- | --- | --- |\n| esp-mosaico-bsp | %s | check |\n" % PIN
DIGESTS = "# listed\ndocs/evidence/build/reproducibility.json %s\n" % DIGEST


def b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_jwt():
    return "%s.%s.%s" % (b64u(b'{"alg":"HS256","typ":"JWT"}'),
                         b64u(json.dumps({"iss": secrets.token_hex(16), "exp": 2000000000}).encode()),
                         b64u(secrets.token_bytes(32)))


class Tree(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write("UPSTREAM.md", UPSTREAM)
        self.write("tools/ci/scrub_public_digests.txt", DIGESTS)
        self.write("dependencies.lock", LOCK)
        self.write("docs/evidence/build/reproducibility.json", REPRO)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_check(self, *names):
        names = names or ("dependencies.lock", "docs/evidence/build/reproducibility.json")
        return cs.check(self.root, list(names))

    def rules(self, findings):
        return sorted({f.split("[", 1)[1].split("]", 1)[0] for f in findings})


class PublicDigestsAreSkipped(Tree):
    def test_unmodified_files_are_clean_and_the_skips_are_counted(self):
        findings, skipped = self.run_check()
        self.assertEqual(findings, [])
        self.assertEqual(skipped, 4)  # two lock lines with the pin, two digests

    def test_scrub_itself_flags_those_lines(self):
        # The wrapper skips them; the checker it wraps does not, and is not changed.
        import scrub
        self.assertTrue(scrub.check_file(self.root / "dependencies.lock"))
        self.assertTrue(scrub.check_file(self.root / "docs/evidence/build/reproducibility.json"))


class PlantedSecretsAreStillCaught(Tree):
    def append(self, name, text):
        path = self.root / name
        path.write_text(path.read_text() + text)

    def test_unpinned_40_hex_on_a_version_line_in_the_lock(self):
        self.append("dependencies.lock", "  extra:\n    version: %s\n" % OTHER_SHA)
        findings, _ = self.run_check("dependencies.lock")
        self.assertEqual(self.rules(findings), ["hex-secret"])

    def test_hex_secret_on_another_key_in_the_lock(self):
        self.append("dependencies.lock", "  extra:\n    api_key: %s\n" % secrets.token_hex(32))
        findings, _ = self.run_check("dependencies.lock")
        self.assertTrue(findings)  # another scrub rule (secret) catches a key named like a secret

    def test_pinned_sha_with_trailing_text_is_not_a_whole_line_match(self):
        self.append("dependencies.lock", "  extra:\n    version: %s # token\n" % PIN)
        findings, _ = self.run_check("dependencies.lock")
        self.assertEqual(self.rules(findings), ["hex-secret"])

    def test_jwt_in_the_lock(self):
        self.append("dependencies.lock", "  extra:\n    note: %s\n" % make_jwt())
        findings, _ = self.run_check("dependencies.lock")
        self.assertTrue(findings)
        self.assertNotIn("hex-secret", self.rules(findings))

    def test_bearer_header_in_the_lock(self):
        value = "".join(secrets.choice(ALNUM) for _ in range(40))
        self.append("dependencies.lock", "  extra:\n    note: 'Authorization: Bearer %s'\n" % value)
        findings, _ = self.run_check("dependencies.lock")
        self.assertTrue(findings)

    def test_unlisted_digest_on_a_sha256_key(self):
        text = (self.root / "docs/evidence/build/reproducibility.json").read_text()
        self.write("docs/evidence/build/reproducibility.json", text.replace(DIGEST, OTHER_DIGEST, 1))
        findings, _ = self.run_check("docs/evidence/build/reproducibility.json")
        self.assertEqual(self.rules(findings), ["hex-secret"])
        self.assertEqual(len(findings), 1)

    def test_hex_secret_on_another_key_in_the_digest_file(self):
        self.write("docs/evidence/build/reproducibility.json",
                   json.dumps({"password": secrets.token_hex(32)}) + "\n")
        findings, _ = self.run_check("docs/evidence/build/reproducibility.json")
        self.assertTrue(findings)  # another scrub rule (secret) catches a key named like a secret

    def test_listed_digest_under_a_different_key(self):
        self.write("docs/evidence/build/reproducibility.json", json.dumps({"api_key": DIGEST}, indent=2) + "\n")
        findings, _ = self.run_check("docs/evidence/build/reproducibility.json")
        self.assertTrue(findings)  # another scrub rule (secret) catches a key named like a secret

    def test_listed_digest_in_another_file_is_not_skipped(self):
        self.write("docs/evidence/build/other.json", '{\n  "sha256_a": "%s"\n}\n' % DIGEST)
        findings, _ = self.run_check("docs/evidence/build/other.json")
        self.assertEqual(self.rules(findings), ["hex-secret"])

    def test_pinned_sha_in_the_digest_file_is_not_skipped(self):
        self.write("docs/evidence/build/reproducibility.json", "{\n  \"x\": {\n    \"version\": \"%s\"\n  }\n}\n" % PIN)
        findings, _ = self.run_check("docs/evidence/build/reproducibility.json")
        self.assertEqual(self.rules(findings), ["hex-secret"])

    def test_jwt_in_the_digest_file(self):
        self.write("docs/evidence/build/reproducibility.json", json.dumps({"note": make_jwt()}, indent=2) + "\n")
        findings, _ = self.run_check("docs/evidence/build/reproducibility.json")
        self.assertTrue(findings)

    def test_removing_the_digest_listing_makes_the_file_fail(self):
        self.write("tools/ci/scrub_public_digests.txt", "# nothing listed\n")
        findings, skipped = self.run_check("docs/evidence/build/reproducibility.json")
        self.assertEqual(len(findings), 2)
        self.assertEqual(skipped, 0)

    def test_removing_the_pin_makes_the_lock_fail(self):
        self.write("UPSTREAM.md", "no pins\n")
        findings, skipped = self.run_check("dependencies.lock")
        self.assertEqual(len(findings), 2)
        self.assertEqual(skipped, 0)


class CommandLine(unittest.TestCase):
    def test_empty_scope_is_not_a_clean_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "-C", tmp, "init", "-q"], check=True)
            result = subprocess.run([sys.executable, "-I", str(HERE / "check_scrub.py"), "--root", tmp],
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("nothing in scope", result.stderr)

    def test_exit_one_and_a_finding_line_for_a_planted_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "x.md").write_text("Authorization: Bearer %s\n" % "".join(secrets.choice(ALNUM) for _ in range(40)))
            result = subprocess.run([sys.executable, "-I", str(HERE / "check_scrub.py"), "--root", tmp, "x.md"],
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("x.md:1:", result.stdout)


if __name__ == "__main__":
    unittest.main()
