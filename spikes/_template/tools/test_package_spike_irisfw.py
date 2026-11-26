#!/usr/bin/env python3
"""Tests of package_spike_irisfw.py: its refusals, and (where the vendor submodule is checked
out) one real bundle read back by the vendor loader. Made-up image bytes only."""
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "package_spike_irisfw.py"
ROOT = HERE.parents[2]
VENDOR = ROOT / "third-party/esp-mosaico-utils/mosaico-tools/tools/prepare_system_update.py"


def run(*args):
    return subprocess.run([sys.executable, "-B", str(SCRIPT), *map(str, args)],
                          capture_output=True, text=True, timeout=60)


def fake_build(directory, offset="0x210000"):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "app.bin").write_bytes(b"\xe9" + b"\x00" * 4095)
    (directory / "table.bin").write_bytes(b"\xaa\x50" + b"\xff" * 3070)
    (directory / "flasher_args.json").write_text(json.dumps({
        "app": {"offset": offset, "file": "app.bin"},
        "partition-table": {"offset": "0x8000", "file": "table.bin"}}))


class Refusals(unittest.TestCase):
    def test_no_flasher_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = run("--build-dir", tmp, "--output", Path(tmp) / "x.irisfw")
            self.assertEqual(done.returncode, 2)

    def test_application_not_at_main_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_build(Path(tmp) / "b", offset="0x20000")
            done = run("--build-dir", Path(tmp) / "b", "--output", Path(tmp) / "x.irisfw")
            self.assertEqual(done.returncode, 2)
            self.assertFalse((Path(tmp) / "x.irisfw").exists())

    def test_app_file_must_be_a_plain_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_build(Path(tmp) / "b")
            done = run("--build-dir", Path(tmp) / "b", "--output", Path(tmp) / "x.irisfw",
                       "--app-file", "../b/app.bin")
            self.assertEqual(done.returncode, 2)

    def test_system_image_must_fill_the_system_partition(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_build(Path(tmp) / "b")
            short = Path(tmp) / "system.bin"
            short.write_bytes(b"\xff" * 4096)
            out = Path(tmp) / "x.irisfw"
            done = run("--build-dir", Path(tmp) / "b", "--output", out, "--system-image", short)
            self.assertEqual(done.returncode, 2)
            self.assertFalse(out.exists())

    def test_existing_output_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_build(Path(tmp) / "b")
            out = Path(tmp) / "x.irisfw"
            out.write_bytes(b"keep")
            self.assertEqual(run("--build-dir", Path(tmp) / "b", "--output", out).returncode, 2)
            self.assertEqual(out.read_bytes(), b"keep")


REAL = ROOT / ".local/build/spike-template-2/src/build-ci"


@unittest.skipUnless(VENDOR.is_file() and (REAL / "spike_template.bin").is_file(),
                     "needs the vendor submodule and a local spike build (the vendor loader reads a real image)")
class RealBundle(unittest.TestCase):
    def test_only_table_and_application_components(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "x.irisfw"
            done = run("--build-dir", REAL, "--output", out, "--release", "9.9.9")
            self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
            with zipfile.ZipFile(out) as bundle:
                manifest = json.loads(bundle.read("manifest.json"))
            kinds = [(c["kind"], c["target_offset"]) for c in manifest["components"]]
            self.assertEqual(kinds, [("partition_table", 0x8000), ("application", 0x210000)])
            self.assertEqual(manifest["release"], "9.9.9")


if __name__ == "__main__":
    unittest.main()
