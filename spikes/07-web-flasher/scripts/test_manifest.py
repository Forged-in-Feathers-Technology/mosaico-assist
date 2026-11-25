"""Tests for make_manifest.py and the erase guard of the web flasher page (spike S7).

No board, no browser, no network. Run:
    python3 -m unittest discover -s spikes/07-web-flasher/scripts -p 'test_manifest.py'
"""
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import make_manifest  # noqa: E402
import policy  # noqa: E402
from policy import Refusal  # noqa: E402

REPO = make_manifest.REPO_ROOT
SPIKE = make_manifest.SPIKE
LAYOUT = policy.load_layout()
REAL_ARGS = json.loads((REPO / "docs/evidence/build/flasher_args.json").read_text(encoding="utf-8"))
SIZES = {"Mosaico-Claw.bin": 0x1000, "mmap_build/ui_apps/ui_apps/ui_apps.bin": 0x2000, "system.bin": 0x3000,
         "bootloader/bootloader.bin": 0x4000, "partition_table/partition-table.bin": 0x1000,
         "ota_data_initial.bin": 0x2000}


def fake_build(root, flasher_args=REAL_ARGS):
    for path in flasher_args["flash_files"].values():
        target = Path(root) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\xe9" + SIZES.get(path, 0x1000).to_bytes(4, "little") * 3)
    return Path(root)


def with_files(**changes):
    args = copy.deepcopy(REAL_ARGS)
    args["flash_files"] = dict(args["flash_files"])
    args["flash_files"].update(changes)
    return args


class Selection(unittest.TestCase):
    def test_the_real_build_gives_exactly_the_three_app_parts(self):
        parts, dropped = make_manifest.select_parts(REAL_ARGS, LAYOUT)
        self.assertEqual([(hex(o), r) for o, _p, r in parts],
                         [("0x210000", "main_app"), ("0x9e0000", "ui_apps"), ("0xd00000", "system")])
        self.assertEqual(sorted(dropped), ["bootloader", "otadata", "partition_table"])

    def test_refuses_a_part_at_the_vibe_mode_offset(self):
        for offset in ("0x20000", "0x1df000", "0x1e0000"):
            with self.assertRaises(Refusal, msg=offset):
                make_manifest.select_parts(with_files(**{offset: "evil.bin"}), LAYOUT)

    def test_refuses_sysmeta_nvs_offset_zero_and_gaps(self):
        for offset in ("0xc000", "0x200000", "0x0", "0xb000", "0x1000000"):
            with self.assertRaises(Refusal, msg=offset):
                make_manifest.select_parts(with_files(**{offset: "evil.bin"}), LAYOUT)

    def test_refuses_a_wrong_offset(self):
        args = copy.deepcopy(REAL_ARGS)
        del args["flash_files"]["0x210000"]
        args["flash_files"]["0x211000"] = "Mosaico-Claw.bin"
        with self.assertRaises(Refusal):
            make_manifest.select_parts(args, LAYOUT)

    def test_refuses_a_missing_part(self):
        for offset in ("0x210000", "0x9e0000", "0xd00000"):
            args = copy.deepcopy(REAL_ARGS)
            del args["flash_files"][offset]
            with self.assertRaises(Refusal, msg=offset):
                make_manifest.select_parts(args, LAYOUT)

    def test_refuses_no_flash_files_and_bad_offsets(self):
        for args in ({}, {"flash_files": {}}, {"flash_files": {"zero": "a.bin"}}, None):
            with self.assertRaises(Refusal):
                make_manifest.select_parts(args, LAYOUT)


class Generation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.build = fake_build(self.tmp.name)

    def test_manifest_has_the_chip_family_and_only_the_app_parts(self):
        manifest, _parts, _dropped = make_manifest.generate(REAL_ARGS, self.build, "0.8.1", LAYOUT)
        build = manifest["builds"][0]
        self.assertEqual(build["chipFamily"], "ESP32-S31")
        self.assertNotIn("serialType", build)
        self.assertEqual([(p["path"], hex(p["offset"])) for p in build["parts"]],
                         [("firmware/Mosaico-Claw.bin", "0x210000"), ("firmware/ui_apps.bin", "0x9e0000"),
                          ("firmware/system.bin", "0xd00000")])

    def test_the_erase_keys_are_the_safe_ones(self):
        manifest = make_manifest.generate(REAL_ARGS, self.build, "0.8.1", LAYOUT)[0]
        # Absent would make esp-web-tools 10.5.2 erase the whole chip without asking.
        self.assertIs(manifest["new_install_prompt_erase"], True)
        self.assertEqual(manifest["new_install_improv_wait_time"], 0)
        self.assertFalse([k for k in json.dumps(manifest).split('"') if "erase" in k.lower()
                          and k != "new_install_prompt_erase"])

    def test_an_erase_in_the_flasher_args_is_refused(self):
        args = copy.deepcopy(REAL_ARGS)
        args["write_flash_args"] = args["write_flash_args"] + ["--erase-all"]
        with self.assertRaises(Refusal):
            make_manifest.generate(args, self.build, "0.8.1", LAYOUT)

    def test_a_missing_part_file_is_refused(self):
        (self.build / "system.bin").unlink()
        with self.assertRaises(Refusal):
            make_manifest.generate(REAL_ARGS, self.build, "0.8.1", LAYOUT)

    def test_a_symlinked_part_file_is_refused(self):
        (self.build / "system.bin").unlink()
        (self.build / "system.bin").symlink_to(self.build / "Mosaico-Claw.bin")
        with self.assertRaises(Refusal):
            make_manifest.generate(REAL_ARGS, self.build, "0.8.1", LAYOUT)

    def test_the_policy_check_itself_refuses_each_unsafe_edit_of_the_manifest(self):
        parts, _ = make_manifest.select_parts(REAL_ARGS, LAYOUT)
        sizes = {"firmware/Mosaico-Claw.bin": 0x1000, "firmware/ui_apps.bin": 0x1000, "firmware/system.bin": 0x1000,
                 "firmware/vibe.bin": 0x1000}

        def judged(mutate):
            manifest = make_manifest.build_manifest(parts, "0.8.1")
            mutate(manifest)
            policy.check_web_manifest(manifest, with_files(**{"0x20000": "vibe.bin"}), sizes, LAYOUT)

        judged(lambda m: None)  # the unmodified manifest passes
        edits = {
            "vibe_mode part": lambda m: m["builds"][0]["parts"].append({"path": "firmware/vibe.bin", "offset": 0x20000}),
            "erase directive": lambda m: m.update(eraseFirst=True),
            "erase in a build": lambda m: m["builds"][0].update(erase_flash=True),
            "no prompt key (silent erase)": lambda m: m.pop("new_install_prompt_erase"),
            "prompt false": lambda m: m.update(new_install_prompt_erase=False),
            "chipFamily missing": lambda m: m["builds"][0].pop("chipFamily"),
            "wrong chipFamily": lambda m: m["builds"][0].update(chipFamily="ESP32-S3"),
            "wrong offset": lambda m: m["builds"][0]["parts"][0].update(offset=0x211000),
            "absolute path": lambda m: m["builds"][0]["parts"][0].update(path="/etc/passwd"),
        }
        for label, mutate in edits.items():
            with self.assertRaises(Refusal, msg=label):
                judged(mutate)


class Staging(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.build = fake_build(Path(self.tmp.name) / "build")
        self.stage = Path(self.tmp.name) / "stage"

    def test_stage_copies_parts_and_records_hashes(self):
        manifest, parts, dropped = make_manifest.generate(REAL_ARGS, self.build, "0.8.1", LAYOUT)
        entries = make_manifest.stage(manifest, parts, self.build, self.stage, "0.8.1", None, dropped)
        self.assertEqual(sorted(p.name for p in (self.stage / "firmware").iterdir()),
                         ["Mosaico-Claw.bin", "system.bin", "ui_apps.bin"])
        for entry in entries:
            self.assertEqual(make_manifest.sha256_file(self.stage / entry["path"]), entry["sha256"])
        self.assertTrue((self.stage / "index.html").is_file())

    def test_stage_refuses_a_part_that_differs_from_the_build_record(self):
        manifest, parts, dropped = make_manifest.generate(REAL_ARGS, self.build, "0.8.1", LAYOUT)
        record = Path(self.tmp.name) / "build-manifest.json"
        record.write_text(json.dumps({"flash_files": {"0x210000": {"file": "Mosaico-Claw.bin", "sha256": "0" * 64}}}))
        with self.assertRaises(Refusal):
            make_manifest.stage(manifest, parts, self.build, self.stage, "0.8.1", record, dropped)

    def test_main_writes_nothing_when_refused(self):
        args = with_files(**{"0x20000": "Mosaico-Claw.bin"})
        flasher = Path(self.tmp.name) / "flasher_args.json"
        flasher.write_text(json.dumps(args))
        out = Path(self.tmp.name) / "out.json"
        code = make_manifest.main(["--flasher-args", str(flasher), "--build-dir", str(self.build),
                                   "--out", str(out), "--version", "0.8.1"])
        self.assertEqual(code, 1)
        self.assertFalse(out.exists())


class TrackedManifest(unittest.TestCase):
    """The committed manifest is what the generator makes from the recorded flasher_args.json."""

    def test_tracked_manifest_equals_the_generated_one(self):
        tracked = json.loads((SPIKE / "manifest-update.json").read_text(encoding="utf-8"))
        parts, _ = make_manifest.select_parts(REAL_ARGS, LAYOUT)
        self.assertEqual(tracked, make_manifest.build_manifest(parts, tracked["version"]))
        self.assertEqual(tracked["builds"][0]["chipFamily"], "ESP32-S31")

    def test_no_binary_is_tracked_in_this_spike(self):
        listed = subprocess.run(["git", "-C", str(REPO), "ls-files", "spikes/07-web-flasher"],
                                capture_output=True, text=True).stdout.split()
        self.assertFalse([f for f in listed if f.endswith((".bin", ".elf", ".irisfw"))])


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class EraseGuard(unittest.TestCase):
    """guard.js turns esploader.eraseFlash() into a rejection on whatever object the installer assigns."""

    SCRIPT = """
        const fs = require('fs'); const vm = require('vm');
        const window = {}; vm.createContext(window); window.window = window;
        vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), window);
        let wrote = false;
        const loader = {eraseFlash: async () => 'ERASED', writeFlash: async () => { wrote = true; return 'ok'; }};
        window.esploader = loader;
        (async () => {
          let erase = 'not rejected';
          try { await window.esploader.eraseFlash(); } catch (e) { erase = 'rejected: ' + e.message; }
          const write = await window.esploader.writeFlash({});
          const same = window.esploader === loader;
          let replaced = 'allowed';
          try { Object.defineProperty(loader, 'eraseFlash', {value: async () => 'ERASED'}); } catch (e) { replaced = 'frozen'; }
          console.log(JSON.stringify({erase, write, wrote, same, replaced}));
        })();
    """

    def test_erase_is_rejected_and_the_rest_of_the_loader_still_works(self):
        out = subprocess.run(["node", "-e", self.SCRIPT, str(SPIKE / "guard.js")],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        result = json.loads(out.stdout)
        self.assertTrue(result["erase"].startswith("rejected:"), result)
        self.assertEqual((result["write"], result["wrote"], result["same"]), ("ok", True, True))
        self.assertEqual(result["replaced"], "frozen")


if __name__ == "__main__":
    unittest.main()
