"""Tests for tools/release/assemble_dist.py (REL-02, SAFE-05).

A fake build directory in the real flasher_args.json shape; no docker, no board, no network.
The scan runs with MA_RELEASE_STRINGS_ENGINE=python so the tests do not need GNU strings.
Planted values are generated at run time with `secrets` and assembled from pieces.

    python3 -m unittest discover -s tools/ci -p 'test_assemble_dist.py'
"""
import hashlib
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
ASSEMBLER = REPO / "tools" / "release" / "assemble_dist.py"
sys.path.insert(0, str(REPO / "tools" / "board"))

import policy  # noqa: E402

REAL_ARGS = json.loads((REPO / "docs/evidence/build/flasher_args.json").read_text(encoding="utf-8"))
EIGHT = ["Mosaico-Claw.bin", "SHA256SUMS", "build-manifest.json", "flasher_args.json",
         "manifest-update.json", "mosaico-assist-1.2.3.irisfw", "system.bin", "ui_apps.bin"]


def printable(label):
    return b"\x00\x01" + ("%s run %s" % (label, secrets.token_hex(8))).encode("ascii") + b"\x00\x02"


def make_irisfw(release):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"release": release, "schema": "esp-iris-system-update/0.2"}))
        for name in ("ota_0.bin", "system.bin", "ui_apps.bin", "partition-table.bin"):
            archive.writestr(name, printable(name))
    return buffer.getvalue()


def make_build(root, version="1.2.3", release=None, flasher_args=None, system=None):
    """A build-ci lookalike under root; returns root."""
    root = Path(root)
    args = json.loads(json.dumps(flasher_args or REAL_ARGS))
    files = {}
    for offset, relative in args["flash_files"].items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        data = system if (relative == "system.bin" and system is not None) else printable(Path(relative).name)
        target.write_bytes(data)
        files[offset] = {"file": relative, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                         "offset": offset}
    (root / "flasher_args.json").write_text(json.dumps(args, indent=2), encoding="utf-8")
    irisfw = make_irisfw(release or version)
    (root / "Mosaico-Claw-system-update.irisfw").write_bytes(irisfw)
    (root / "build-manifest.json").write_text(json.dumps({
        "schema": 1, "project_version": version, "flash_files": files,
        "irisfw": {"file": "Mosaico-Claw-system-update.irisfw", "size": len(irisfw),
                   "sha256": hashlib.sha256(irisfw).hexdigest()},
    }, indent=2), encoding="utf-8")
    return root


def fake_jwt():
    def segment():
        return "eyJ" + secrets.token_urlsafe(24)
    return segment() + "." + segment() + "." + secrets.token_urlsafe(24)


class AssembleCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.build = self.tmp / "build-ci"
        self.out = self.tmp / "dist" / "v1.2.3"

    def assemble(self, tag="v1.2.3", *extra, build=None, out=None):
        env = dict(os.environ, MA_RELEASE_STRINGS_ENGINE="python", MA_LOCAL_DIR=str(self.tmp))
        command = [sys.executable, str(ASSEMBLER), "--build-dir", str(build or self.build), "--tag", tag,
                   "--out", str(out or self.out)] + list(extra)
        return subprocess.run(command, capture_output=True, text=True, env=env, timeout=300)

    def names(self):
        return sorted(p.name for p in self.out.iterdir())


class HappyPathTests(AssembleCase):
    def test_a_consistent_build_gives_exactly_the_eight_files_and_a_versioned_valid_manifest(self):
        make_build(self.build)
        result = self.assemble()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.names(), EIGHT)
        for line in (self.out / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            digest, name = line.split("  ")
            self.assertEqual(digest, hashlib.sha256((self.out / name).read_bytes()).hexdigest(), name)
        self.assertEqual(len((self.out / "SHA256SUMS").read_text(encoding="utf-8").splitlines()), 7)
        manifest = json.loads((self.out / "manifest-update.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "1.2.3")
        self.assertIs(manifest["new_install_prompt_erase"], True)
        self.assertEqual(manifest["new_install_improv_wait_time"], 0)
        self.assertFalse([k for k in manifest if "erase" in k and k != "new_install_prompt_erase"])
        parts = manifest["builds"][0]["parts"]
        self.assertEqual([p["offset"] for p in parts], [0x210000, 0x9E0000, 0xD00000])
        self.assertEqual([p["path"] for p in parts], ["firmware/v1.2.3/Mosaico-Claw.bin",
                                                      "firmware/v1.2.3/ui_apps.bin", "firmware/v1.2.3/system.bin"])
        sizes = {p["path"]: (self.out / Path(p["path"]).name).stat().st_size for p in parts}
        policy.check_web_manifest(manifest, REAL_ARGS, sizes, policy.load_layout())

    def test_an_rc_tag_carries_the_rc_version_and_never_the_bootloader(self):
        make_build(self.build, version="1.2.3-rc.1")
        result = self.assemble("v1.2.3-rc.1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("mosaico-assist-1.2.3-rc.1.irisfw", self.names())
        self.assertNotIn("bootloader.bin", self.names())
        self.assertNotIn("ota_data_initial.bin", self.names())
        self.assertIn("firmware/v1.2.3-rc.1/system.bin", (self.out / "manifest-update.json").read_text(encoding="utf-8"))


class VersionGateTests(AssembleCase):
    def test_project_version_or_irisfw_release_that_differs_from_the_tag_is_refused_and_writes_nothing(self):
        for label, kwargs, pair in (("project_version", {"version": "1.2.4", "release": "1.2.3"}, "project_version"),
                                    ("irisfw release", {"version": "1.2.3", "release": "1.2.4"}, "release")):
            with self.subTest(label):
                self.setUp()
                make_build(self.build, **kwargs)
                result = self.assemble()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("version mismatch", result.stderr)
                self.assertIn(pair, result.stderr)
                self.assertFalse(self.out.exists())
                self.assertFalse(self.out.parent.exists())

    def test_a_tag_that_is_not_a_release_version_is_a_usage_error(self):
        make_build(self.build)
        for tag in ("1.2.3", "v1.2", "v1.2.3-beta.1", "v1.2.3-rc.", "v1.2.3-rc.1.2", "vX.Y.Z"):
            with self.subTest(tag=tag):
                result = self.assemble(tag)
                self.assertEqual(result.returncode, 64, tag + result.stderr)
                self.assertFalse(self.out.exists())


class OutputTests(AssembleCase):
    def test_a_filled_output_is_refused_without_force_and_regenerated_byte_identical_with_it(self):
        make_build(self.build)
        self.assertEqual(self.assemble().returncode, 0)
        before = {n: (self.out / n).read_bytes() for n in self.names()}
        refused = self.assemble()
        self.assertEqual(refused.returncode, 1)
        self.assertIn("--force", refused.stderr)
        self.assertEqual({n: (self.out / n).read_bytes() for n in self.names()}, before)
        again = self.assemble("v1.2.3", "--force")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual((self.out / "SHA256SUMS").read_bytes(), before["SHA256SUMS"])
        self.assertEqual((self.out / "manifest-update.json").read_bytes(), before["manifest-update.json"])

    def test_force_will_not_delete_the_build_directory_or_a_parent_of_it(self):
        make_build(self.build)
        marker = self.build / "keep.txt"
        marker.write_text("x", encoding="utf-8")
        for target in (self.build, self.tmp):
            with self.subTest(target=target.name):
                result = self.assemble("v1.2.3", "--force", out=target)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertTrue(marker.is_file())


class RefusalTests(AssembleCase):
    def test_a_secret_in_a_part_fails_the_scan_and_removes_the_output(self):
        token = fake_jwt()
        make_build(self.build, system=b"\x00\x01" + token.encode("ascii") + b"\x00\x02")
        result = self.assemble()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.out.exists())
        self.assertIn("jwt: system.bin", result.stdout)
        self.assertNotIn(token, result.stdout + result.stderr)

    def test_a_flasher_args_without_the_system_part_is_refused(self):
        args = json.loads(json.dumps(REAL_ARGS))
        del args["flash_files"]["0xd00000"]
        make_build(self.build, flasher_args=args)
        result = self.assemble()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("0xd00000", result.stderr)
        self.assertFalse(self.out.exists())

    def test_a_part_that_no_longer_matches_the_build_record_is_refused(self):
        make_build(self.build)
        (self.build / "system.bin").write_bytes(printable("changed after the build record"))
        result = self.assemble()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("sha256", result.stderr)
        self.assertFalse(self.out.exists())

    def test_an_unreadable_build_is_exit_two(self):
        result = self.assemble(build=self.tmp / "no-such-build")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
