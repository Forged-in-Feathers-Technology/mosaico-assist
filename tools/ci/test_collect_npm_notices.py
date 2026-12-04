#!/usr/bin/env python3
"""Tests for tools/release/collect_npm_notices.py. No network: a fake `pnpm` on PATH, a temp
package tree, and tarballs built in memory whose integrity is computed here."""
import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "release" / "collect_npm_notices.py"
sys.path.insert(0, str(SCRIPT.parent))
import collect_npm_notices as cnn  # noqa: E402


def make_tarball(files, root="package"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo("%s/%s" % (root, name))
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def integrity(data):
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()


class Pnpm(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def package(self, name, files):
        path = self.dir / "tree" / name
        path.mkdir(parents=True)
        for filename, text in files.items():
            (path / filename).write_text(text)
        return str(path)

    def fake_pnpm(self, listing):
        bin_dir = self.dir / "bin"
        bin_dir.mkdir(exist_ok=True)
        (self.dir / "listing.json").write_text(json.dumps(listing))
        script = bin_dir / "pnpm"
        script.write_text('#!/bin/sh\ncat "%s"\n' % (self.dir / "listing.json"))
        script.chmod(0o755)
        return {**os.environ, "PATH": "%s:%s" % (bin_dir, os.environ["PATH"])}

    def run_pnpm(self, listing, out):
        env = self.fake_pnpm(listing)
        return subprocess.run([sys.executable, str(SCRIPT), "--from-pnpm", str(self.dir), "--out", str(out)],
                              capture_output=True, text=True, env=env)

    def listing(self):
        zed = self.package("zed", {"LICENSE": "Zed licence text\n"})
        alpha = self.package("alpha", {"LICENCE.md": "Alpha licence text\n", "README.md": "not a licence"})
        bare = self.package("bare", {"index.js": "x"})
        return {
            "MIT": [{"name": "zed", "versions": ["2.0.0"], "paths": [zed], "license": "MIT"},
                    {"name": "bare", "versions": ["0.1.0"], "paths": [bare], "license": "MIT"}],
            "ISC": [{"name": "alpha", "versions": ["1.0.0"], "paths": [alpha], "license": "ISC"}],
        }

    def test_sections_are_sorted_and_hold_the_licence_text(self):
        out = self.dir / "n.md"
        res = self.run_pnpm(self.listing(), out)
        self.assertEqual(res.returncode, 0, res.stderr)
        text = out.read_text()
        self.assertLess(text.index("## alpha 1.0.0"), text.index("## bare 0.1.0"))
        self.assertLess(text.index("## bare 0.1.0"), text.index("## zed 2.0.0"))
        self.assertIn("Alpha licence text", text)
        self.assertIn("Zed licence text", text)
        self.assertNotIn("not a licence", text)
        self.assertEqual(text.count("\n## "), 3)

    def test_package_without_a_licence_file_says_so(self):
        out = self.dir / "n.md"
        self.run_pnpm(self.listing(), out)
        section = out.read_text().split("## bare 0.1.0")[1].split("\n## ")[0]
        self.assertIn("no licence file in the package", section)
        self.assertIn("MIT", section)

    def test_rerun_is_byte_identical_and_has_no_absolute_paths(self):
        first, second = self.dir / "a.md", self.dir / "b.md"
        listing = self.listing()
        self.run_pnpm(listing, first)
        self.run_pnpm(listing, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertNotIn(str(self.dir), first.read_text())

    def test_two_versions_of_one_package_get_two_sections(self):
        one = self.package("v1", {"LICENSE": "one\n"})
        two = self.package("v2", {"LICENSE": "two\n"})
        listing = {"MIT": [{"name": "dup", "versions": ["1.0.0", "2.0.0"], "paths": [one, two], "license": "MIT"}]}
        out = self.dir / "n.md"
        self.assertEqual(self.run_pnpm(listing, out).returncode, 0)
        text = out.read_text()
        self.assertIn("## dup 1.0.0", text)
        self.assertIn("## dup 2.0.0", text)

    def test_text_containing_a_code_fence_does_not_break_out(self):
        pkg = self.package("fence", {"LICENSE": "before\n```\ninside\n```\nafter\n"})
        listing = {"MIT": [{"name": "fence", "versions": ["1.0.0"], "paths": [pkg], "license": "MIT"}]}
        out = self.dir / "n.md"
        self.run_pnpm(listing, out)
        text = out.read_text()
        self.assertIn("````", text)

    def test_mismatched_versions_and_paths_fail(self):
        pkg = self.package("x", {"LICENSE": "x\n"})
        listing = {"MIT": [{"name": "x", "versions": ["1.0.0", "2.0.0"], "paths": [pkg], "license": "MIT"}]}
        self.assertEqual(self.run_pnpm(listing, self.dir / "n.md").returncode, 2)


class PackageLock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.tarballs = self.dir / "tarballs"
        self.tarballs.mkdir()

    def lock(self, packages):
        path = self.dir / "package-lock.json"
        path.write_text(json.dumps({"lockfileVersion": 3, "packages": {"": {"name": "root"}, **packages}}))
        return path

    def stage(self, name, version, files, **entry):
        data = make_tarball(files)
        (self.tarballs / ("%s-%s.tgz" % (name.replace("/", "__"), version))).write_bytes(data)
        return {"version": version, "integrity": integrity(data),
                "resolved": "https://registry.npmjs.org/%s/-/%s-%s.tgz" % (name, name.split("/")[-1], version),
                **entry}, data

    def collect(self, lock, out=None):
        out = out or self.dir / "out.md"
        res = subprocess.run([sys.executable, str(SCRIPT), "--from-package-lock", str(lock),
                              "--tarball-dir", str(self.tarballs), "--out", str(out)],
                             capture_output=True, text=True)
        return res, out

    def test_production_entries_only_licence_read_from_the_tarball(self):
        prod, _ = self.stage("lit", "3.0.0", {"LICENSE": b"Lit licence\n", "package.json": b'{"license":"BSD-3-Clause"}'})
        dev, _ = self.stage("tsc", "5.0.0", {"LICENSE": b"Dev licence\n"}, dev=True)
        lock = self.lock({"node_modules/lit": prod, "node_modules/tsc": dev})
        res, out = self.collect(lock)
        self.assertEqual(res.returncode, 0, res.stderr)
        text = out.read_text()
        self.assertIn("## lit 3.0.0", text)
        self.assertIn("Lit licence", text)
        self.assertIn("BSD-3-Clause", text)
        self.assertNotIn("tsc", text)

    def test_scoped_and_nested_entries_collapse_to_one_section_per_version(self):
        entry, _ = self.stage("@scope/pkg", "1.0.0", {"LICENSE": b"Scoped\n", "package.json": b'{"license":"MIT"}'})
        lock = self.lock({"node_modules/@scope/pkg": entry, "node_modules/a/node_modules/@scope/pkg": entry})
        res, out = self.collect(lock)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(out.read_text().count("## @scope/pkg 1.0.0"), 1)

    def test_integrity_mismatch_refuses_before_reading_any_member(self):
        entry, _ = self.stage("lit", "3.0.0", {"LICENSE": b"Lit licence\n"})
        entry["integrity"] = integrity(b"something else")
        res, out = self.collect(self.lock({"node_modules/lit": entry}))
        self.assertEqual(res.returncode, 2)
        self.assertFalse(out.exists())
        self.assertNotIn("Lit licence", res.stdout + res.stderr)

    def test_missing_integrity_is_refused(self):
        entry, _ = self.stage("lit", "3.0.0", {"LICENSE": b"x\n"})
        del entry["integrity"]
        res, _ = self.collect(self.lock({"node_modules/lit": entry}))
        self.assertEqual(res.returncode, 2)

    def test_other_hosts_are_refused_even_when_the_tarball_is_present(self):
        entry, _ = self.stage("lit", "3.0.0", {"LICENSE": b"x\n"})
        entry["resolved"] = "https://evil.example/lit/-/lit-3.0.0.tgz"
        res, _ = self.collect(self.lock({"node_modules/lit": entry}))
        self.assertEqual(res.returncode, 2)
        self.assertIn("registry.npmjs.org", res.stderr)

    def test_http_and_lookalike_hosts_are_refused(self):
        for url in ("http://registry.npmjs.org/lit/-/lit-3.0.0.tgz",
                    "https://registry.npmjs.org.evil.example/lit/-/lit-3.0.0.tgz",
                    "https://user@registry.npmjs.org@evil.example/lit.tgz"):
            self.assertFalse(cnn.allowed_url(url), url)
        self.assertTrue(cnn.allowed_url("https://registry.npmjs.org/lit/-/lit-3.0.0.tgz"))

    def test_hostile_member_names_are_never_written_anywhere(self):
        entry, _ = self.stage("lit", "3.0.0", {"LICENSE": b"Fine\n", "../../escape": b"boom"})
        res, out = self.collect(self.lock({"node_modules/lit": entry}))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse((self.dir / "escape").exists())
        self.assertFalse((self.dir.parent / "escape").exists())

    def test_package_without_a_licence_member_says_so(self):
        entry, _ = self.stage("bare", "1.0.0", {"index.js": b"x", "package.json": b'{"license":"0BSD"}'})
        res, out = self.collect(self.lock({"node_modules/bare": entry}))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("no licence file in the package", out.read_text())


if __name__ == "__main__":
    unittest.main()
