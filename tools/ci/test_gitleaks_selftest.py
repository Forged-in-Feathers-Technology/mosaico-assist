#!/usr/bin/env python3
"""Planted-secret proof for the gitleaks gate (FND-06, T-01-19).

A scanner that finds nothing is only reassuring if it is known to find something. This
script builds throwaway git repositories under a temporary directory, plants synthetic
secrets in them, runs the real gitleaks binary with the repository's own .gitleaks.toml,
and fails unless every planted secret is reported and a clean repository passes.

  test_gitleaks_selftest.py GITLEAKS_BINARY      run the full proof (needs the binary)
  test_gitleaks_selftest.py --check-fixtures     check the planted values' shapes only

The values are generated at run time from the `secrets` module and written only inside the
temporary repository. They are random bytes: issued by no service, signed by nothing, and
shaped so that GitHub push protection does not mistake them for a provider token. Nothing
is ever planted in this repository, and the literals below contain no token.

Planted, each in its own commit:
  generic-api-key  `api_key = "<40 random letters and digits>"`
  jwt              a three-segment base64url value shaped like a Home Assistant long-lived
                   access token (header, payload with iss/iat/exp, random signature)
  bearer header    `Authorization: Bearer <40 random letters and digits>`

Checks: gitleaks exits 1; the report names the file and the planted commit of each secret;
the report, stdout and stderr contain none of the raw values (--redact); `gitleaks dir`
also exits 1 on the planted tree; a clean repository, including the scrub.py redaction
markers, exits 0 in both modes.

Exit codes: 0 proven, 1 a check failed, 2 usage error.
"""
import base64
import json
import math
import os
import re
import secrets
import string
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# The repository configuration is what CI uses. The override exists to show that the proof
# fails on a weakened configuration; never point it elsewhere in CI.
CONFIG = Path(os.environ.get("GITLEAKS_SELFTEST_CONFIG") or ROOT / ".gitleaks.toml")
ALNUM = string.ascii_letters + string.digits

GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
    GIT_AUTHOR_NAME="selftest", GIT_AUTHOR_EMAIL="selftest@example.invalid",
    GIT_COMMITTER_NAME="selftest", GIT_COMMITTER_EMAIL="selftest@example.invalid",
)

# What scrub.py writes instead of a secret. A clean repository must hold these without a
# finding, with no allow-list involved.
MARKER_LINES = (
    'api_key = "[[token]]"\n'
    "Authorization: Bearer [[token]]\n"
    "password: [[redacted:24]]\n"
    "host: [[host:1]]\n"
    "ssid: [[ssid]]\n"
)


def _b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _random(length):
    return "".join(secrets.choice(ALNUM) for _ in range(length))


def _wordless_random(length):
    """Random letters and digits in strict alternation. gitleaks drops a generic-api-key match whose
    value contains one of its stopwords ("view", "mini", ...); a free random run of letters spells
    one about 1.75% of the time (7 of 400 measured), which made the proof fail at random. With no two
    letters adjacent no stopword can appear, and the value keeps 30+ distinct symbols of entropy."""
    letters, digits = string.ascii_letters, string.digits
    return "".join(secrets.choice(letters if i % 2 == 0 else digits) for i in range(length))


def make_fixtures():
    """Fresh synthetic secrets: a list of (rule family, file name, file text, planted value)."""
    api_key = _wordless_random(40)
    header = _b64u(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64u(json.dumps(
        {"iss": secrets.token_hex(16), "iat": 1700000000, "exp": 2000000000},
        separators=(",", ":")).encode())
    token = "%s.%s.%s" % (header, payload, _b64u(secrets.token_bytes(32)))
    bearer = _random(40)
    return [
        ("generic-api-key", "config.txt", 'api_key = "%s"\n' % api_key, api_key),
        ("jwt", "token.txt", "token: %s\n" % token, token),
        ("bearer-authorization-header", "request.txt",
         "GET /api/ HTTP/1.1\nAuthorization: Bearer %s\n" % bearer, bearer),
    ]


def _entropy(text):
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def fixture_problems(fixtures):
    """Why the planted values would not be what the self-test claims, as a list of strings."""
    problems = []
    by_family = {family: (name, text, value) for family, name, text, value in fixtures}
    for family in ("generic-api-key", "jwt", "bearer-authorization-header"):
        if family not in by_family:
            problems.append("missing fixture %s" % family)
    if problems:
        return problems

    _, text, value = by_family["generic-api-key"]
    if not re.fullmatch(r"[A-Za-z0-9]{32,}", value):
        problems.append("api key is not 32 or more letters and digits")
    if _entropy(value) < 3.5:
        problems.append("api key entropy %.2f is below 3.5" % _entropy(value))
    if not re.fullmatch(r'api_key = "[A-Za-z0-9]{32,}"\n', text):
        problems.append("api key line has the wrong shape")

    _, text, value = by_family["jwt"]
    segments = value.split(".")
    if len(segments) != 3 or not all(re.fullmatch(r"[A-Za-z0-9_-]+", s) for s in segments):
        problems.append("jwt is not three base64url segments")
    else:
        def decode(segment):
            return json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
        try:
            header, payload = decode(segments[0]), decode(segments[1])
        except ValueError:
            problems.append("jwt header or payload is not JSON")
        else:
            if header != {"alg": "HS256", "typ": "JWT"}:
                problems.append("jwt header is not the Home Assistant long-lived token header")
            if sorted(payload) != ["exp", "iat", "iss"] or not re.fullmatch(r"[0-9a-f]{32}", payload["iss"]):
                problems.append("jwt payload is not iss/iat/exp with a 32-hex iss")
        if not value.startswith("eyJ"):
            problems.append("jwt does not start with eyJ")
        if len(segments[2]) != 43:
            problems.append("jwt signature is not 43 characters (32 random bytes)")

    _, text, value = by_family["bearer-authorization-header"]
    if not re.fullmatch(r"[A-Za-z0-9]{40}", value) or _entropy(value) < 3.5:
        problems.append("bearer token is not 40 random letters and digits")
    if "Authorization: Bearer " + value not in text:
        problems.append("bearer line has the wrong shape")

    values = [value for _, _, _, value in fixtures]
    if len(set(values)) != len(values):
        problems.append("two planted values are identical")
    # Provider tokens that GitHub push protection recognises start with fixed prefixes.
    for prefix in ("ghp_", "gho_", "ghs_", "github_pat_", "AKIA", "sk_live_", "sk-ant-", "xox", "AIza"):
        for value in values:
            if value.startswith(prefix):
                problems.append("a planted value starts with the provider prefix %s" % prefix)
    return problems


# ------------------------------------------------------------------ git helpers

def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], env=GIT_ENV, capture_output=True,
                          text=True, check=True).stdout.strip()


def new_repo(path):
    Path(path).mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    return Path(path)


def commit_file(repo, name, text, message):
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def run_gitleaks(binary, mode, repo, report):
    """Run `gitleaks git` or `gitleaks dir`; returns (exit code, report findings, all output)."""
    result = subprocess.run(
        [str(binary), mode, "--no-banner", "--redact", "--exit-code", "1",
         "--config", str(CONFIG), "--report-format", "json", "--report-path", str(report), str(repo)],
        capture_output=True, text=True)
    report_text = Path(report).read_text() if Path(report).exists() else ""
    findings = json.loads(report_text) if report_text.strip() else []
    return result.returncode, findings, result.stdout + result.stderr + report_text


# ------------------------------------------------------------------- the proof

def prove(binary):
    """Raise AssertionError with the first failed check; return a list of report lines."""
    lines = []
    fixtures = make_fixtures()
    problems = fixture_problems(fixtures)
    assert not problems, "fixtures are not what the proof claims: %s" % "; ".join(problems)
    assert CONFIG.is_file(), "%s is missing" % CONFIG

    with tempfile.TemporaryDirectory(prefix="ma-gitleaks-selftest-") as tmp:
        tmp = Path(tmp)

        # Planted repository: one commit per secret.
        planted = new_repo(tmp / "planted")
        commit_file(planted, "README.md", "# throwaway repository for the gitleaks self-test\n", "base")
        commits = {}
        for family, name, text, value in fixtures:
            commits[family] = commit_file(planted, name, text, "plant %s" % family)

        code, findings, output = run_gitleaks(binary, "git", planted, tmp / "git.json")
        assert code == 1, "gitleaks git exited %d on the planted repository, expected 1" % code
        for family, name, _, value in fixtures:
            hits = [f for f in findings if f["File"] == name and f["Commit"] == commits[family]]
            assert hits, "no finding for the %s secret in %s at commit %s; rules that fired: %s" % (
                family, name, commits[family][:7], sorted({f["RuleID"] for f in findings}))
            lines.append("planted %-28s found by rule %s" % (family, hits[0]["RuleID"]))
            assert value not in output, "the raw %s value appears in gitleaks' output despite --redact" % family
            assert all(f["Secret"] == "REDACTED" for f in hits), "a %s finding carries an unredacted secret" % family

        code, findings, output = run_gitleaks(binary, "dir", planted, tmp / "dir.json")
        assert code == 1, "gitleaks dir exited %d on the planted tree, expected 1" % code
        for family, name, _, value in fixtures:
            assert any(f["File"].endswith(name) for f in findings), "gitleaks dir missed the %s secret" % family
            assert value not in output, "the raw %s value appears in gitleaks dir output" % family
        lines.append("gitleaks git and gitleaks dir both exit 1 on the planted repository")

        # Clean repository: ordinary text and the scrub.py markers, no allow-list.
        clean = new_repo(tmp / "clean")
        commit_file(clean, "README.md", "# clean repository\n\nNo secrets here, only prose.\n", "base")
        commit_file(clean, "markers.txt", MARKER_LINES, "scrub markers")
        for mode in ("git", "dir"):
            code, findings, _ = run_gitleaks(binary, mode, clean, tmp / ("clean-%s.json" % mode))
            assert code == 0, "gitleaks %s exited %d on the clean repository: %s" % (
                mode, code, sorted({f["RuleID"] for f in findings}))
        lines.append("gitleaks git and gitleaks dir both exit 0 on a clean repository with scrub markers")
    return lines


# -------------------------------------------------------------------- unit tests

class FixtureShapes(unittest.TestCase):
    def test_many_draws_all_have_the_claimed_shapes(self):
        for _ in range(50):
            self.assertEqual(fixture_problems(make_fixtures()), [])

    def test_a_provider_shaped_value_is_rejected(self):
        fixtures = make_fixtures()
        family, name, text, value = fixtures[0]
        fixtures[0] = (family, name, text.replace(value, "ghp_" + value[4:]), "ghp_" + value[4:])
        self.assertTrue(any("provider prefix" in p for p in fixture_problems(fixtures)))

    def test_a_low_entropy_value_is_rejected(self):
        fixtures = make_fixtures()
        family, name, _, _ = fixtures[0]
        fixtures[0] = (family, name, 'api_key = "%s"\n' % ("a" * 40), "a" * 40)
        self.assertTrue(any("entropy" in p for p in fixture_problems(fixtures)))

    def test_a_malformed_jwt_is_rejected(self):
        fixtures = make_fixtures()
        family, name, _, _ = fixtures[1]
        fixtures[1] = (family, name, "token: abc.def\n", "abc.def")
        self.assertTrue(any("three base64url" in p for p in fixture_problems(fixtures)))

    def test_missing_family_is_reported(self):
        self.assertTrue(any("missing fixture" in p for p in fixture_problems(make_fixtures()[:1])))

    def test_literals_in_this_file_contain_no_token_shape(self):
        text = Path(__file__).read_text()
        self.assertIsNone(re.search(r"eyJ[A-Za-z0-9_-]{10,}", text))
        self.assertIsNone(re.search(r"[A-Za-z0-9]{32,}", text.replace("A-Za-z0-9", "")))


def main(argv):
    if argv == ["--check-fixtures"]:
        for attempt in range(1, 6):
            problems = fixture_problems(make_fixtures())
            if problems:
                print("FAIL: fixture check, draw %d: %s" % (attempt, "; ".join(problems)))
                return 1
        print("OK: planted fixtures match the intended shapes (5 draws; gitleaks was not run)")
        return 0
    if len(argv) != 1 or argv[0].startswith("-"):
        print(__doc__.split("Exit codes")[0].split("\n\n")[0], file=sys.stderr)
        print("usage: test_gitleaks_selftest.py GITLEAKS_BINARY | --check-fixtures", file=sys.stderr)
        return 2
    binary = Path(argv[0])
    if not binary.is_file() or not os.access(binary, os.X_OK):
        print("FAIL: %s is not an executable file" % binary)
        return 1
    try:
        lines = prove(binary)
    except AssertionError as err:
        print("FAIL: %s" % err)
        return 1
    for line in lines:
        print("OK: " + line)
    print("OK: gitleaks self-test proven with %s" % CONFIG.name)
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(main(sys.argv[1:]))
    unittest.main()
