#!/usr/bin/env python3
"""Keep the user-facing documents honest against the code (plan 05-13, REL-03).

Checked documents: README.md, docs/SETUP.md, docs/AGENT.md, and docs/RELEASING.md when it
exists. Token classes:

  helper ids   input_(boolean|text).mosaico_*  must occur under components/ or main/;
               script.mosaico_*                must be defined as a YAML key in docs/SETUP.md
               or docs/HA-BENCH.md (the device only reads the helpers, the script is a recipe)
  wire keys    backticked keys of GET/POST /api/ha must occur in ma_ha_web_json.c or HaPage.tsx
  Kconfig      CONFIG_MA_* must occur (with or without the CONFIG_ prefix) in a Kconfig file
               or source under components/ or main/
  paths        repository paths in links and backticks must be tracked (or new and not ignored)

Privacy rules: no non-documentation IPv4 address, JWT, Bearer token, MAC or serial-log line.
Standard library only.
"""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DOC_PATHS = ["README.md", "docs/SETUP.md", "docs/AGENT.md", "docs/RELEASING.md"]
CODE_DIRS = ("components", "main")
WEB_JSON = ROOT / "components" / "ma_ha_web" / "ma_ha_web_json.c"
HA_PAGE = ROOT / "components" / "http_server" / "frontend_source" / "src" / "pages" / "HaPage.tsx"
TOP_DIRS = ("components/", "docs/", "tools/", "main/", "boards/", "third-party/", "fatfs_image/",
            "spikes/")
TOP_FILES = ("README.md", "LICENSES.md", "UPSTREAM.md", "CMakeLists.txt", "sdkconfig.defaults")

DOC_NETS = ("192.0.2.", "198.51.100.", "203.0.113.")
RE_BACKTICK = re.compile(r"`([^`\n]+)`")
RE_LINK = re.compile(r"\]\(([^)\s#]+)(?:#[^)]*)?\)")
RE_HELPER = re.compile(r"\b(input_(?:boolean|text)\.mosaico_[a-z0-9_]+|script\.mosaico_[a-z0-9_]+)")
RE_KCONFIG = re.compile(r"\bCONFIG_MA_[A-Z0-9_]+")
RE_WIRE = re.compile(
    r"^(?:presence_[a-z_]+|screen_(?:dim|off)_s|satellite_entity|allow_(?:locks|alarm|covers|scripts)"
    r"|url_local|url_remote|brain_agent|token_set|llm_[a-z_]+|ha_version)$")
RE_IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
RE_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}")
RE_BEARER = re.compile(r"Bearer\s+(?!<)[A-Za-z0-9._~+/=-]{20,}")
RE_MAC = re.compile(r"(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])")
RE_SERIAL = re.compile(r"^\s*[IWEDV] \(\d+\) [A-Za-z0-9_.-]+:")


def docs():
    return [(p, (ROOT / p).read_text(encoding="utf-8")) for p in DOC_PATHS if (ROOT / p).is_file()]


def repo_files():
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return set(out.splitlines())


def code_text():
    chunks = []
    for d in CODE_DIRS:
        for p in (ROOT / d).rglob("*"):
            if p.is_file() and p.suffix in (".c", ".h", ".txt", ".cmake", ".yml", ".yaml", ".ts",
                                            ".tsx", ".py", "") and "node_modules" not in p.parts:
                try:
                    chunks.append(p.read_text(encoding="utf-8", errors="ignore"))
                except OSError:
                    pass
    return "\n".join(chunks)


def prose_lines(text):
    """Yield (number, line) outside fenced code blocks."""
    fenced = False
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            yield n, line


class DocsMatchCode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = docs()
        cls.code = code_text()
        cls.files = repo_files()
        cls.web = WEB_JSON.read_text(encoding="utf-8") + HA_PAGE.read_text(encoding="utf-8")
        cls.yaml_docs = "\n".join(
            (ROOT / p).read_text(encoding="utf-8")
            for p in ("docs/SETUP.md", "docs/HA-BENCH.md") if (ROOT / p).is_file())

    def test_documents_exist(self):
        names = [p for p, _ in self.docs]
        self.assertIn("README.md", names)
        self.assertIn("docs/SETUP.md", names)
        self.assertIn("docs/AGENT.md", names)

    def test_helper_ids_exist(self):
        for path, text in self.docs:
            for helper in sorted(set(RE_HELPER.findall(text))):
                with self.subTest(doc=path, helper=helper):
                    if helper.startswith("script."):
                        key = helper.split(".", 1)[1]
                        self.assertRegex(self.yaml_docs, r"(?m)^\s*%s:" % re.escape(key))
                    else:
                        self.assertIn(helper, self.code)

    def test_kconfig_names_exist(self):
        for path, text in self.docs:
            for name in sorted(set(RE_KCONFIG.findall(text))):
                with self.subTest(doc=path, name=name):
                    bare = name[len("CONFIG_"):]
                    self.assertTrue(name in self.code or re.search(
                        r"\b%s\b" % re.escape(bare), self.code), name)

    def test_wire_keys_exist(self):
        for path, text in self.docs:
            for tok in sorted({t for t in RE_BACKTICK.findall(text) if RE_WIRE.match(t)}):
                with self.subTest(doc=path, key=tok):
                    self.assertIn('"%s"' % tok, self.web.replace("'", '"'))

    def test_repository_paths_exist(self):
        for path, text in self.docs:
            cands = set()
            for tok in RE_BACKTICK.findall(text):
                tok = tok.strip().rstrip("/,.")
                if " " not in tok and "*" not in tok and "<" not in tok and (
                        tok.startswith(TOP_DIRS) or tok in TOP_FILES):
                    cands.add(tok)
            for target in RE_LINK.findall(text):
                if "://" in target or target.startswith("mailto:"):
                    continue
                base = (ROOT / path).parent
                rel = (base / target).resolve().relative_to(ROOT).as_posix()
                cands.add(rel)
            for cand in sorted(cands):
                with self.subTest(doc=path, path=cand):
                    ok = cand in self.files or any(f.startswith(cand.rstrip("/") + "/")
                                                   for f in self.files)
                    self.assertTrue(ok, "%s names %s, which is not in the tree" % (path, cand))

    def test_no_private_data(self):
        for path, text in self.docs:
            for n, line in enumerate(text.splitlines(), 1):
                for m in RE_IPV4.finditer(line):
                    octets = [int(x) for x in m.groups()]
                    if any(o > 255 for o in octets):
                        continue  # a version number, not an address
                    with self.subTest(doc=path, line=n, rule="ipv4"):
                        self.assertTrue(m.group(0).startswith(DOC_NETS),
                                        "%s:%d: address outside the documentation ranges" % (path, n))
                with self.subTest(doc=path, line=n, rule="jwt"):
                    self.assertIsNone(RE_JWT.search(line), "%s:%d: JWT shape" % (path, n))
                with self.subTest(doc=path, line=n, rule="bearer"):
                    self.assertIsNone(RE_BEARER.search(line), "%s:%d: Bearer token" % (path, n))
                with self.subTest(doc=path, line=n, rule="mac"):
                    self.assertIsNone(RE_MAC.search(line), "%s:%d: MAC shape" % (path, n))
                with self.subTest(doc=path, line=n, rule="serial"):
                    self.assertIsNone(RE_SERIAL.search(line), "%s:%d: serial log line" % (path, n))

    def test_readme_claims(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("push-to-talk", readme)
        self.assertIn("AI button", readme)
        self.assertNotIn("ESP-MOSAICO-CLAW", readme)
        future = [l for l in readme.splitlines() if re.search(r"(?i)future|later|not yet", l)
                  and re.search(r"(?i)wake word", l)]
        self.assertTrue(future, "README needs a future-items line that names the wake word")
        for n, line in enumerate(readme.splitlines(), 1):
            if re.search(r"(?i)wake word", line):
                self.assertRegex(line, r"(?i)\b(no|not|future|later|without|never|yet)\b",
                                 "README:%d promises a wake word" % n)

    def test_setup_has_the_demo_path(self):
        setup = (ROOT / "docs" / "SETUP.md").read_text(encoding="utf-8")
        self.assertGreaterEqual(len(re.findall(r"(?m)^## ", setup)), 10)
        for needle in ("turn on the lamp", "mosaico_occupied", "mosaico_camera", "Test connection",
                       "Wyoming", "MCP", "2026.11"):
            self.assertIn(needle, setup)

    def test_no_planned_for_phase_5(self):
        for p in (ROOT / "docs").rglob("*.md"):
            with self.subTest(doc=str(p.relative_to(ROOT))):
                self.assertTrue("planned for Phase 5" not in p.read_text(encoding="utf-8"),
                                "%s says planned for Phase 5" % p.name)

    def test_agent_keeps_the_lan_warning(self):
        agent = (ROOT / "docs" / "AGENT.md").read_text(encoding="utf-8")
        self.assertTrue(re.search(r"(?i)no login|unauthenticated", agent),
                        "AGENT.md lost the LAN page warning")


if __name__ == "__main__":
    unittest.main()
