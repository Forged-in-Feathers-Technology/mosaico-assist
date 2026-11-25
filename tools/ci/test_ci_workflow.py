#!/usr/bin/env python3
"""Invariants of .github/workflows/ci.yml, checked as text (standard library only) so the
test runs on any runner, plus a mutation case for each rule to show the rule can fail."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/ci.yml"

DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
USES_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*(\S+)(.*)$", re.MULTILINE)
GATE_SCRIPTS = (
    "python3 -m unittest discover -s tools/ci",
    "python3 -m unittest discover -s tools/board",
    "tools/ci/check_fork.py",
    "tools/ci/check_decisions.py",
    "tools/ci/check_licenses.py",
    "tools/ci/check_scrub.py",
    "tools/ci/check_no_secrets.sh",
    "tools/ci/fetch_gitleaks.sh",
    "tools/ci/run_gitleaks.sh",
    "tools/ci/test_gitleaks_selftest.py",
)


def comment_free(text):
    """The workflow without comment lines, so a rule is not satisfied by a comment."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def job_text(text, job):
    match = re.search(r"^  %s:\n(.*?)(?=^  \S[^\n]*:\n|\Z)" % re.escape(job), text, re.MULTILINE | re.DOTALL)
    return match.group(1) if match else ""


def problems(text, docker_build_text="", upstream_text=""):
    """Everything wrong with a workflow text, as a list of short strings."""
    out = []
    code = comment_free(text)

    for ref, rest in USES_RE.findall(code):
        sha = ref.split("@", 1)[1] if "@" in ref else ""
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            out.append("action %s is not pinned by a full commit SHA" % ref)
        elif not re.search(r"#\s*v\d", rest):
            out.append("action %s has no version comment" % ref)
    # the header comment records where each SHA came from
    for ref, _ in USES_RE.findall(code):
        sha = ref.split("@", 1)[1] if "@" in ref else ""
        if sha and sha not in text.split("name: CI")[0]:
            out.append("the SHA of %s is not recorded in the header comment" % ref)

    if not re.search(r"^permissions:\n  contents: read\n(?!  )", code, re.MULTILINE):
        out.append("top-level permissions must be exactly contents: read")
    if re.search(r"^\s{4,}permissions:", code, re.MULTILINE):
        out.append("a job widens permissions")
    if re.search(r"\bsecrets\.|\bsecrets:", code):
        out.append("the workflow references secrets")
    if "FIRMWARE_API" in text:
        out.append("a vendor firmware upload variable is present")
    if re.search(r"pull_request_target|continue-on-error|workflow_run", code):
        out.append("pull_request_target, workflow_run or continue-on-error is used")
    if "cancel-in-progress: true" not in code or "github.ref" not in code:
        out.append("concurrency per ref with cancel-in-progress is missing")

    on_block = code.split("\npermissions:")[0]
    for trigger in ("push:", "pull_request:", "workflow_dispatch:"):
        if trigger not in on_block:
            out.append("trigger %s is missing" % trigger)
    if not re.search(r"push:\n\s+branches: \[main\]", on_block):
        out.append("push must be limited to main")

    digests = set(DIGEST_RE.findall(code))
    if len(digests) != 1:
        out.append("expected exactly one container digest, found %d" % len(digests))
    elif not re.search(r"image: espressif/idf@%s\n" % re.escape(next(iter(digests))), code):
        out.append("the container image is not espressif/idf@<digest>")
    for label, other in (("docker_build.sh", docker_build_text), ("UPSTREAM.md", upstream_text)):
        if other and digests and not digests <= set(DIGEST_RE.findall(other)):
            out.append("the container digest differs from the one in %s" % label)

    gates, build = job_text(code, "gates"), job_text(code, "build")
    for needle in GATE_SCRIPTS:
        if needle not in gates:
            out.append("the gates job does not run %s" % needle)
    if "needs: gates" not in build:
        out.append("the build job does not wait for the gates")
    if "tools/ci/build_inside.sh" not in build:
        out.append("the build job does not run build_inside.sh")
    if "submodules: recursive" not in build:
        out.append("the build job does not check out submodules")
    # The lock's manifest_hash contains the absolute path of the tree, so the build runs at
    # /work like every local build (run 45657492298 failed the lock check at the runner path).
    if not re.search(r'cp -a "\$GITHUB_WORKSPACE/\." /work/', build):
        out.append("the build job does not copy the whole checkout (with .git) to /work")
    if not re.search(r"name: Build \(tools/ci/build_inside\.sh\)\n\s+working-directory: /work\n", build):
        out.append("the build step does not run in working-directory /work")
    if "MA_BUILD_ROOT_FOR_TESTS" in code:
        out.append("the workflow sets the test-only build root override")
    if "/work/build-ci/" not in build or "if: always()" not in build:
        out.append("the records and the log are not collected from /work/build-ci")
    for name, body in (("gates", gates), ("build", build)):
        for step in re.split(r"\n      - name:", body)[1:]:
            if "run:" in step and "::error" not in step:
                out.append("a %s step prints no ::error:: on failure: %s" % (name, step.split("\n", 1)[0].strip()))
    return out


class RealWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text()
        cls.docker = (ROOT / "tools/host/docker_build.sh").read_text()
        cls.upstream = (ROOT / "UPSTREAM.md").read_text()

    def test_no_problems(self):
        self.assertEqual(problems(self.text, self.docker, self.upstream), [])

    def test_parses_as_yaml_when_pyyaml_is_available(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed")
        document = yaml.safe_load(self.text)
        self.assertEqual(set(document["jobs"]), {"gates", "build"})
        self.assertEqual(document["permissions"], {"contents": "read"})

    def test_artifact_paths_hold_records_only(self):
        paths = re.findall(r"path: \|?\n?((?:\s+\S+\n)+)", comment_free(self.text))
        joined = " ".join(paths)
        for forbidden in (".bin", ".elf", ".irisfw", ".map"):
            self.assertNotIn(forbidden, joined)


class EachRuleCanFail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text()

    def mutated(self, old, new, count=1):
        self.assertIn(old, self.text)
        return self.text.replace(old, new, count)

    def expect(self, text, fragment):
        found = problems(text)
        self.assertTrue(any(fragment in p for p in found), "%r not in %r" % (fragment, found))

    def test_unpinned_action(self):
        self.expect(self.mutated("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", "actions/checkout@v7"),
                    "not pinned by a full commit SHA")

    def test_pin_without_version_comment(self):
        self.expect(self.mutated(" # v7.0.2", "", 1), "no version comment")

    def test_widened_permissions(self):
        self.expect(self.mutated("permissions:\n  contents: read", "permissions:\n  contents: write"), "permissions")

    def test_job_level_permissions(self):
        self.expect(self.mutated("    timeout-minutes: 30\n", "    timeout-minutes: 30\n    permissions:\n      id-token: write\n"),
                    "widens permissions")

    def test_secret_reference(self):
        self.expect(self.mutated("MA_IMAGE_DIGEST:", "TOKEN: ${{ secrets.X }}\n      MA_IMAGE_DIGEST:"), "secrets")

    def test_vendor_upload_variable(self):
        self.expect(self.text + "\n# FIRMWARE_API_URL\n", "vendor firmware upload")

    def test_tag_instead_of_digest(self):
        self.expect(self.mutated("espressif/idf@sha256:0e714292d8b4e6e75cb42e25461716221448858e125d96dbfea09732964c412d",
                                 "espressif/idf:release-v6.2"), "container image is not")

    def test_digest_differs_from_the_build_script(self):
        fake = "IMAGE_DIGEST=\"sha256:%s\"" % ("0" * 64)
        found = problems(self.text, docker_build_text=fake)
        self.assertTrue(any("differs" in p for p in found), found)

    def test_dropped_gate(self):
        self.expect(self.mutated("python3 tools/ci/check_licenses.py", "true"), "does not run tools/ci/check_licenses.py")

    def test_build_not_gated(self):
        self.expect(self.mutated("    needs: gates\n", ""), "wait for the gates")

    def test_step_without_error_annotation(self):
        text = self.mutated('{ echo "::error title=Fork discipline::', '{ echo "x', 1)
        self.expect(text, "prints no ::error::")

    def test_pull_request_target(self):
        self.expect(self.mutated("  pull_request:\n", "  pull_request_target:\n  pull_request:\n"), "pull_request_target")

    def test_build_not_copied_to_work(self):
        self.expect(self.mutated('cp -a "$GITHUB_WORKSPACE/." /work/', 'true'), "to /work")

    def test_build_runs_at_the_runner_path(self):
        self.expect(self.mutated("        working-directory: /work\n", ""), "working-directory /work")

    def test_override_set_in_the_workflow(self):
        self.expect(self.mutated("MA_IMAGE_DIGEST:", "MA_BUILD_ROOT_FOR_TESTS: /__w\n      MA_IMAGE_DIGEST:"),
                    "test-only build root override")

    def test_records_not_collected_from_work(self):
        self.expect(self.mutated("/work/build-ci/", "/tmp/build-ci/", 99), "collected from /work/build-ci")

    def test_push_to_every_branch(self):
        self.expect(self.mutated("branches: [main]", "branches: ['**']"), "limited to main")


if __name__ == "__main__":
    unittest.main()
