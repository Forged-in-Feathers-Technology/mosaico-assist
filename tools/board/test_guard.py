"""Refusal proofs for guard.py and session.py. No hardware, no esptool, no vendor CLI.

Every external command is a recorder (fake_bench.Recorder), and the subprocess tests put
stub executables first on PATH that fail the test if they are ever run. Each refusal
asserts the exit code and that nothing was spawned.

Run: python3 -m unittest discover -s tools/board -p 'test_guard.py'
"""
import contextlib
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_bench  # noqa: E402
import guard  # noqa: E402
import policy  # noqa: E402
import session  # noqa: E402

HERE = Path(__file__).resolve().parent
LAYOUT = policy.load_layout()
MAC = fake_bench.MAC
FIRMWARE = b"\x01" * 6000


class BenchCase(unittest.TestCase):
    mode = "rom"

    def setUp(self):
        self.bench = fake_bench.Bench(mode=self.mode)
        self.addCleanup(self.bench.cleanup)
        self.app = self.bench.file("main.bin", FIRMWARE)

    def run_cli(self, *argv, **overrides):
        return self.bench.run(list(argv), **overrides)

    def assertRefused(self, code, *argv, **overrides):
        got = self.run_cli(*argv, **overrides)
        self.assertEqual(got, code, "exit %s, stderr: %s" % (got, self.bench.err.getvalue()))
        self.assertTrue(self.bench.nothing_spawned(),
                        "something was spawned: %r %r" % (self.bench.spawn.calls, self.bench.session.plans))
        return self.bench.err.getvalue()


# --------------------------------------------------------------------------- the D-14 refusals


class ArgvRefusals(BenchCase):
    def test_erase_flash(self):
        self.assertRefused(3, "erase-flash")

    def test_erase_region(self):
        self.assertRefused(3, "erase-region", "0x20000", "0x1000")

    def test_write_starting_in_vibe_mode(self):
        self.assertRefused(3, "write-flash", "0x20000", self.app)

    def test_write_straddling_into_vibe_mode(self):
        big = self.bench.file("straddle.bin", b"\x02" * 0x2000)
        self.assertRefused(3, "write-flash", "0x1df000", big)

    def test_write_that_climbs_into_vibe_mode_from_sysmeta(self):
        big = self.bench.file("climb.bin", b"\x02" * 0x20000)
        self.assertRefused(3, "write-flash", "0xc000", big)

    def test_merged_image_at_zero(self):
        merged = self.bench.file("merged.bin", b"\x03" * 0x400000)
        self.assertRefused(3, "write-flash", "0x0", merged)

    def test_force(self):
        self.assertRefused(3, "write-flash", "--force", "0x210000", self.app)

    def test_erase_all(self):
        self.assertRefused(3, "write-flash", "--erase-all", "0x210000", self.app)
        self.assertRefused(3, "write-flash", "-e", "0x210000", self.app)

    def test_argument_file(self):
        args = self.bench.file("args.txt", b"0x210000 main.bin")
        self.assertRefused(3, "write-flash", "@" + args)

    def test_tty_paths(self):
        self.assertRefused(3, "write-flash", "0x210000", "/dev/ttyACM0")
        self.assertRefused(3, "write-flash", "--port", "/dev/ttyUSB0", "0x210000", self.app)
        self.assertRefused(3, "identify", "/dev/ttyACM1")

    def test_a_device_node_given_as_the_file_is_refused_after_resolving(self):
        link = self.bench.root / "innocent.bin"
        link.symlink_to("/dev/null")
        self.assertRefused(3, "write-flash", "0x210000", str(link))

    def test_a_file_that_does_not_exist_or_is_empty(self):
        self.assertRefused(3, "write-flash", "0x210000", str(self.bench.root / "missing.bin"))
        self.assertRefused(3, "write-flash", "0x210000", self.bench.file("empty.bin", b""))

    def test_nvs_without_its_flag_and_with_it(self):
        self.assertRefused(3, "write-flash", "0x200000", self.app)
        self.assertEqual(self.run_cli("write-flash", "--allow-nvs", "0x200000", self.app), 0)
        self.assertEqual(self.bench.session.plans[0]["allow_nvs"], True)

    def test_two_parts_that_overlap(self):
        self.assertRefused(3, "write-flash", "0x210000", self.app, "0x211000", self.app)

    def test_verify_flash_refuses_the_same_ranges(self):
        self.assertRefused(3, "verify-flash", "0x20000", self.app)

    def test_subcommands_that_would_reach_the_vendor_recover_or_native_flash(self):
        self.assertRefused(3, "recover")
        self.assertRefused(3, "flash")
        self.assertRefused(3, "system-update", "--bundle", "x")


class IdentityRefusals(BenchCase):
    def test_two_matching_boards(self):
        self.bench.add_device(MAC, fake_bench.ROM_PID)
        self.assertRefused(4, "write-flash", "0x210000", self.app)

    def test_the_same_board_in_two_modes_at_once_is_two_matches(self):
        self.bench.add_device(MAC, fake_bench.APP_PID)
        self.assertRefused(4, "identify")

    def test_wrong_mac(self):
        other = fake_bench.Bench(mode="rom", mac=fake_bench.OTHER_MAC, with_board=False)
        self.addCleanup(other.cleanup)
        other.write_board(mac=MAC, usb_serial=MAC)         # stored MAC is ours, attached board is not
        self.assertEqual(other.run(["write-flash", "0x210000", self.app]), 4)
        self.assertTrue(other.nothing_spawned())

    def test_no_board_attached(self):
        bench = fake_bench.Bench(mode=None)
        self.addCleanup(bench.cleanup)
        self.assertEqual(bench.run(["write-flash", "0x210000", self.app]), 4)
        self.assertTrue(bench.nothing_spawned())

    def test_no_board_json(self):
        bench = fake_bench.Bench(with_board=False)
        self.addCleanup(bench.cleanup)
        self.assertEqual(bench.run(["identify"]), 4)
        self.assertEqual(bench.run(["write-flash", "0x210000", self.app]), 4)
        self.assertTrue(bench.nothing_spawned())

    def test_malformed_board_json(self):
        for text in ("not json", "[]", '{"mac": "AABBCCDDEEFF"}', '{"mac": "abc"}', '{"mac": 5}',
                     '{"mac": "aabbccddeeff", "app_pid": "zz"}'):
            (self.bench.local / "board.json").write_text(text)
            self.assertRefused(4, "identify")

    def test_another_espressif_board_with_another_serial_is_ignored(self):
        self.bench.add_device("44bd8dec35ac", 0x1001)
        self.bench.add_device("deadbeef0001", fake_bench.ROM_PID)
        self.assertEqual(self.run_cli("identify"), 0)

    def test_a_board_with_the_right_serial_but_another_vendor_is_ignored(self):
        bench = fake_bench.Bench(mode=None)
        self.addCleanup(bench.cleanup)
        bench.add_device(MAC, fake_bench.ROM_PID, vid=0x1A86)
        self.assertEqual(bench.run(["identify"]), 4)

    def test_a_board_with_no_by_id_link_is_refused(self):
        bench = fake_bench.Bench(mode=None)
        self.addCleanup(bench.cleanup)
        bench.add_device(MAC, fake_bench.ROM_PID, link=False)
        self.assertEqual(bench.run(["identify"]), 4)

    def test_a_by_id_link_that_points_at_another_boards_tty_is_not_ours(self):
        bench = fake_bench.Bench(mode=None)
        self.addCleanup(bench.cleanup)
        bench.add_device(MAC, fake_bench.ROM_PID, link=False)
        bench.add_device("deadbeef0002", fake_bench.ROM_PID, link=False)
        (bench.byid / ("usb-Espressif_Test_%s-if00" % MAC)).symlink_to(bench.root / "dev/ttyACM4")
        self.assertEqual(bench.run(["identify"]), 4)

    def test_two_by_id_names_for_the_same_board_are_refused(self):
        (self.bench.byid / "usb-Espressif_Other_Name-if00").symlink_to(self.bench.root / "dev/ttyACM3")
        self.assertRefused(4, "identify")
        self.assertRefused(4, "write-flash", "0x210000", self.app)

    def test_identity_resolves_to_a_by_id_path_never_a_tty_number(self):
        self.assertEqual(self.run_cli("identify"), 0)
        self.assertIn("/dev/serial/by-id/", self.bench.out.getvalue() + str(self.bench.port))
        self.assertNotIn("ttyACM", self.bench.out.getvalue())

    def test_the_serial_may_be_written_with_colons_and_capitals(self):
        bench = fake_bench.Bench(mode=None)
        self.addCleanup(bench.cleanup)
        bench.add_device("AA:BB:CC:DD:EE:FF", fake_bench.ROM_PID)
        self.assertEqual(bench.run(["identify"]), 0)


# --------------------------------------------------------------------------- the dump gate


class DumpGate(BenchCase):
    def gate(self, bench=None):
        bench = bench or self.bench
        return guard.require_dump_gate(bench.local, guard.load_board(bench.local), bench.layout, policy.REPO_ROOT)

    def assertGateRefuses(self, why=""):
        with self.assertRaises(guard.GateError) as caught:
            self.gate()
        self.assertEqual(caught.exception.code, 5)
        self.assertIn(why, str(caught.exception))

    def test_a_good_sentinel_passes(self):
        self.assertTrue(self.gate().image.is_file())

    def test_missing_sentinel(self):
        (self.bench.local / "dump_gate.json").unlink()
        self.assertGateRefuses("no dump sentinel")
        self.assertRefused(5, "write-flash", "0x210000", self.app)

    def test_sentinel_with_unequal_hashes(self):
        self.bench.make_dump  # the dump directory already exists; rewrite the sentinel only
        sentinel = self.bench.read_sentinel()
        sentinel["sha256_b"] = "0" * 64
        self.bench.write_sentinel(sentinel)
        self.assertGateRefuses("differ")
        self.assertRefused(5, "write-flash", "0x210000", self.app)

    def test_sentinel_for_another_mac(self):
        sentinel = self.bench.read_sentinel()
        sentinel["mac"] = fake_bench.OTHER_MAC
        self.bench.write_sentinel(sentinel)
        self.assertGateRefuses("different board")
        self.assertRefused(5, "write-flash", "0x210000", self.app)

    def test_sentinel_missing_a_key_or_not_an_object(self):
        for key in guard.SENTINEL_KEYS:
            sentinel = self.bench.read_sentinel()
            del sentinel[key]
            self.bench.write_sentinel(sentinel)
            self.assertGateRefuses(key)
        (self.bench.local / "dump_gate.json").write_text("[]")
        self.assertGateRefuses()
        (self.bench.local / "dump_gate.json").write_text("not json")
        self.assertGateRefuses("unreadable")

    def test_wrong_size_in_the_sentinel(self):
        sentinel = self.bench.read_sentinel()
        sentinel["size"] = 0x800000
        self.bench.write_sentinel(sentinel)
        self.assertGateRefuses("size")

    def test_an_image_changed_after_the_sentinel_was_written(self):
        fd = os.open(str(self.bench.dump_dir / "a.bin"), os.O_WRONLY)
        os.pwrite(fd, b"\x99", 0x400000)
        os.close(fd)
        self.assertGateRefuses("no longer matches")

    def test_an_image_of_the_wrong_length_or_mode(self):
        os.truncate(self.bench.dump_dir / "b.bin", 0x800000)
        self.assertGateRefuses("0x1000000 bytes")
        os.truncate(self.bench.dump_dir / "b.bin", policy.FLASH_SIZE)
        os.chmod(self.bench.dump_dir / "b.bin", 0o644)
        self.assertGateRefuses("mode 600")

    def test_a_dump_directory_that_others_can_read(self):
        os.chmod(self.bench.dump_dir, 0o755)
        self.assertGateRefuses("mode 700")

    def test_a_missing_dump_directory_or_image(self):
        (self.bench.dump_dir / "a.bin").unlink()
        self.assertGateRefuses("missing")
        sentinel = self.bench.read_sentinel()
        sentinel["dump_dir"] = "relative/dir"
        self.bench.write_sentinel(sentinel)
        self.assertGateRefuses("missing")

    def test_a_dump_directory_inside_the_repository(self):
        sentinel = self.bench.read_sentinel()
        inside = Path(tempfile.mkdtemp(prefix="dumpx-", dir=str(policy.REPO_ROOT / "tools" / "board")))
        self.addCleanup(lambda: __import__("shutil").rmtree(inside, ignore_errors=True))
        os.chmod(inside, 0o700)
        sentinel["dump_dir"] = str(inside)
        self.bench.write_sentinel(sentinel)
        self.assertGateRefuses("inside the repository")

    def test_a_sentinel_that_does_not_match_the_table_in_the_dump(self):
        sentinel = self.bench.read_sentinel()
        sentinel["partition_table_sha256"] = "1" * 64
        self.bench.write_sentinel(sentinel)
        self.assertGateRefuses("partition table")

    def test_a_dump_whose_table_moved_vibe_mode(self):
        moved = [p if p.name != "vibe_mode" else policy.Partition(p.name, p.type, p.subtype, 0x30000, p.size)
                 for p in LAYOUT.partitions]
        bench = fake_bench.Bench(mode="rom", table=fake_bench.encode_table(moved))
        self.addCleanup(bench.cleanup)
        with self.assertRaises(guard.GateError) as caught:
            self.gate(bench)
        self.assertIn("partitions_16MB.csv", str(caught.exception))

    def test_a_dump_whose_table_is_garbage(self):
        bench = fake_bench.Bench(mode="rom", table=b"\x01" * 0x1000)
        self.addCleanup(bench.cleanup)
        with self.assertRaises(guard.GateError) as caught:
            self.gate(bench)
        self.assertIn("decode", str(caught.exception))

    def test_a_dump_with_two_different_reads_is_a_refusal(self):
        bench = fake_bench.Bench(mode="rom", with_dump=False)
        self.addCleanup(bench.cleanup)
        bench.make_dump(tamper_b=True)
        with self.assertRaises(guard.GateError):
            self.gate(bench)

    def test_the_gate_command_reports_the_same(self):
        self.assertEqual(self.run_cli("gate"), 0)
        (self.bench.local / "dump_gate.json").unlink()
        self.assertEqual(self.run_cli("gate"), 5)

    def test_every_writing_command_needs_the_gate(self):
        (self.bench.local / "dump_gate.json").unlink()
        table = self.bench.file("table.bin", fake_bench.encode_table(LAYOUT.partitions))
        for argv in (["write-flash", "0x210000", self.app], ["write-flash", "0x8000", table]):
            self.assertRefused(5, *argv)

    def test_a_bad_sentinel_stops_a_write_even_if_the_policy_would_allow_it(self):
        sentinel = self.bench.read_sentinel()
        sentinel["sha256_a"] = "0" * 64
        self.bench.write_sentinel(sentinel)
        self.assertRefused(5, "write-flash", "0x210000", self.app)


# --------------------------------------------------------------------------- lock


class Lock(BenchCase):
    def test_a_second_run_while_the_lock_is_held_is_refused(self):
        with guard.board_lock(self.bench.local):
            self.assertRefused(7, "write-flash", "0x210000", self.app)
            self.assertRefused(7, "identify")
            self.assertRefused(7, "gate")

    def test_the_lock_is_released_after_a_run(self):
        self.assertEqual(self.run_cli("identify"), 0)
        self.assertEqual(self.run_cli("identify"), 0)

    def test_the_lock_is_released_after_a_refusal(self):
        self.assertEqual(self.run_cli("write-flash", "0x20000", self.app), 3)
        self.assertEqual(self.run_cli("identify"), 0)

    def test_the_lock_file_is_private(self):
        self.run_cli("identify")
        self.assertEqual(stat.S_IMODE((self.bench.local / "board.lock").stat().st_mode), 0o600)

    def test_a_second_process_is_refused_while_the_first_holds_it(self):
        code = ("import sys; sys.path.insert(0, %r); import guard, time, pathlib\n"
                "with guard.board_lock(pathlib.Path(%r)):\n    print('held', flush=True); time.sleep(30)\n"
                % (str(HERE), str(self.bench.local)))
        holder = subprocess.Popen([sys.executable, "-B", "-c", code], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        self.assertRefused(7, "identify")


# --------------------------------------------------------------------------- allowed paths


class AllowedPaths(BenchCase):
    def test_write_flash_plan_for_the_three_app_regions(self):
        ui = self.bench.file("ui.bin", b"\x05" * 100)
        sysimg = self.bench.file("system.bin", b"\x06" * 100)
        self.assertEqual(self.run_cli("write-flash", "0x210000", self.app, "0x9e0000", ui, "0xd00000", sysimg), 0)
        plan = self.bench.session.plans[0]
        self.assertEqual([s["op"] for s in plan["steps"]], ["write"] * 3 + ["verify"] * 3)
        self.assertEqual([s["addr"] for s in plan["steps"][:3]], [0x210000, 0x9E0000, 0xD00000])
        self.assertEqual({s["tier"] for s in plan["steps"]}, {"allow"})
        self.assertEqual(plan["reset"], "watchdog-reset")
        self.assertEqual(self.bench.spawn.calls, [])

    def test_the_plan_never_names_a_tty_and_carries_no_force_or_erase(self):
        self.run_cli("write-flash", "0x210000", self.app)
        text = json.dumps(self.bench.session.plans[0])
        for banned in ("ttyACM", "ttyUSB", "force", "erase"):
            self.assertNotIn(banned, text)

    def test_a_write_when_the_board_runs_its_app_waits_for_enter_rom(self):
        bench = fake_bench.Bench(mode="app")
        self.addCleanup(bench.cleanup)
        self.assertEqual(bench.run(["write-flash", "0x210000", self.app]), 6)
        self.assertTrue(bench.nothing_spawned())

    def test_verify_flash_plan(self):
        self.assertEqual(self.run_cli("verify-flash", "0x210000", self.app), 0)
        plan = self.bench.session.plans[0]
        self.assertEqual(plan["action"], "verify-flash")
        self.assertEqual({s["op"] for s in plan["steps"]}, {"verify"})
        self.assertEqual(plan["reset"], "no-reset")

    def test_verify_flash_in_app_mode_needs_enter_rom(self):
        bench = fake_bench.Bench(mode="app")
        self.addCleanup(bench.cleanup)
        self.assertEqual(bench.run(["verify-flash", "0x210000", self.app]), 6)
        self.assertTrue(bench.nothing_spawned())

    def test_without_the_board_venv_the_default_runner_stops_before_spawning(self):
        self.assertEqual(self.run_cli("write-flash", "0x210000", self.app, session_runner=None), 6)
        self.assertEqual(self.bench.spawn.calls, [])
        self.assertIn("venv", self.bench.err.getvalue())

    def test_with_a_venv_the_default_runner_spawns_session_py_with_a_private_plan_file(self):
        python = self.bench.local / "venv-board/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text("")
        self.assertEqual(self.run_cli("write-flash", "0x210000", self.app, session_runner=None), 0)
        argv = self.bench.spawn.calls[0]
        self.assertEqual(argv[0], str(python))
        self.assertEqual(Path(argv[1]).name, "session.py")
        plan_file = Path(argv[2])
        self.assertEqual(stat.S_IMODE(plan_file.stat().st_mode), 0o600)
        self.assertEqual(json.loads(plan_file.read_text())["action"], "write-flash")
        self.assertEqual(len(self.bench.spawn.calls), 1)


class AskTier(BenchCase):
    def bootloader(self):
        return self.bench.file("bootloader.bin", fake_policy_bootloader())

    def test_a_bootloader_that_differs_from_the_dump_waits_for_the_user(self):
        err = self.assertRefused(6, "write-flash", "0x2000", self.bootloader())
        self.assertIn("ask-approved.json", err)
        self.assertIn("equal to the dump: False", err)

    def test_the_approval_file_lets_exactly_that_file_through_once(self):
        path = self.bootloader()
        sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        approval = self.bench.local / "ask-approved.json"
        approval.write_text(json.dumps({"parts": [{"addr": 0x2000, "sha256": sha}]}))
        self.assertEqual(self.run_cli("write-flash", "0x2000", path), 0)
        plan = self.bench.session.plans[0]
        self.assertEqual({s["tier"] for s in plan["steps"]}, {"ask"})
        self.assertFalse(approval.exists())
        self.assertTrue((self.bench.local / "ask-approved.consumed.json").exists())
        self.assertEqual(self.run_cli("write-flash", "0x2000", path), 6)      # consumed: asks again

    def test_an_approval_for_another_file_does_not_cover_this_one(self):
        (self.bench.local / "ask-approved.json").write_text(
            json.dumps({"parts": [{"addr": 0x2000, "sha256": "0" * 64}]}))
        self.assertRefused(6, "write-flash", "0x2000", self.bootloader())

    def test_a_garbled_approval_file_is_not_an_approval(self):
        (self.bench.local / "ask-approved.json").write_text("yes")
        self.assertRefused(6, "write-flash", "0x2000", self.bootloader())

    def test_a_partition_table_equal_to_the_dump_needs_no_approval(self):
        table = self.bench.file("table.bin", fake_bench.encode_table(LAYOUT.partitions))
        self.assertEqual(self.run_cli("write-flash", "0x8000", table), 0)

    def test_a_partition_table_that_moves_vibe_mode_is_refused_even_when_approved(self):
        moved = [p if p.name != "vibe_mode" else policy.Partition(p.name, p.type, p.subtype, 0x30000, p.size)
                 for p in LAYOUT.partitions]
        path = self.bench.file("table.bin", fake_bench.encode_table(moved))
        sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        (self.bench.local / "ask-approved.json").write_text(json.dumps({"parts": [{"addr": 0x8000, "sha256": sha}]}))
        self.assertRefused(3, "write-flash", "0x8000", path)


def fake_policy_bootloader():
    import struct
    head = bytearray(b"\xe9" + bytes(15))
    struct.pack_into("<H", head, 12, policy.CHIP_ID)
    return bytes(head) + b"\x44" * 0x4000


# --------------------------------------------------------------------------- manifests and bundles


def build_bundle(bench, components, table_sha=None, layout_sha=None, extra=None):
    """A real zip with a manifest and the component files it names."""
    table = fake_bench.encode_table(LAYOUT.partitions)
    files, entries = {}, []
    for number, (kind, offset, payload) in enumerate(components, 1):
        if kind == "partition_table":
            payload = table if payload is None else payload
        name = "c%d.bin" % number
        files[name] = payload
        entries.append({"id": number, "kind": kind, "flags": 0, "target_offset": offset, "size": len(payload),
                        "sha256": hashlib.sha256(payload).hexdigest(), "file": name})
    manifest = {"schema": policy.UPDATE_SCHEMA, "target": {"chip_id": 32, "flash_size": policy.FLASH_SIZE},
                "target_layout_sha256": layout_sha or policy.table_sha256(table), "components": entries}
    manifest.update(extra or {})
    path = bench.root / "bundle.irisfw"
    # A fixed timestamp: writestr(name, data) stamps the current time (2 s resolution), so two
    # bundles built a second apart differed and a test that hashes one and stages another was
    # flaky (it failed once on the CI runner).
    def member(name):
        info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
        info.external_attr = 0o600 << 16
        return info

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member("manifest.json"), json.dumps(manifest))
        for name, payload in files.items():
            archive.writestr(member(name), payload)
    return str(path)


def web_manifest(bench, parts, **top):
    manifest = {"name": "x", "version": "1", "new_install_prompt_erase": True,
                "builds": [{"chipFamily": "ESP32-S31", "parts": [{"path": p, "offset": o} for p, o in parts]}]}
    manifest.update(top)
    flash_files = {hex(o): "build/" + p for p, o in parts}
    (bench.root / "flasher_args.json").write_text(json.dumps({"flash_files": flash_files}))
    path = bench.root / "manifest.json"
    path.write_text(json.dumps(manifest))
    for p, _ in parts:
        (bench.root / p).write_bytes(b"\x07" * 100)
    return str(path)


class IrisAndManifests(BenchCase):
    mode = "app"

    def setUp(self):
        super().setUp()
        (self.bench.local / "vendor-approved").write_text("approved by the user in 01-04\n")

    def good_bundle(self):
        return build_bundle(self.bench, [("application", 0x210000, b"\x01" * 2000),
                                         ("data", 0x9E0000, b"\x02" * 500),
                                         ("data", 0xD00000, b"\x03" * 500),
                                         ("partition_table", 0x8000, None)])

    # --- refusals
    def test_bundle_with_a_vibe_mode_component(self):
        for kind in ("application", "data", "recovery"):
            path = build_bundle(self.bench, [(kind, 0x20000, b"\x01" * 100)])
            self.assertRefused(3, "iris-update", "--bundle", path)
            self.assertRefused(3, "check-manifest", path)

    def test_bundle_with_a_modified_partition_table(self):
        moved = [p if p.name != "vibe_mode" else policy.Partition(p.name, p.type, p.subtype, 0x30000, p.size)
                 for p in LAYOUT.partitions]
        path = build_bundle(self.bench, [("application", 0x210000, b"\x01" * 100),
                                         ("partition_table", 0x8000, fake_bench.encode_table(moved))],
                            layout_sha=None)
        self.assertRefused(3, "iris-update", "--bundle", path)

    def test_bundle_with_a_bootloader_component(self):
        path = build_bundle(self.bench, [("bootloader", 0x2000, b"\x01" * 0x6000),
                                         ("partition_table", 0x8000, None)])
        self.assertRefused(3, "iris-update", "--bundle", path)

    def test_bundle_whose_component_hash_is_wrong_or_member_is_missing(self):
        path = Path(self.good_bundle())
        with zipfile.ZipFile(path) as source:
            manifest = json.loads(source.read("manifest.json"))
        manifest["components"][0]["sha256"] = "0" * 64
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("c1.bin", b"\x01" * 2000)
        self.assertRefused(3, "iris-update", "--bundle", str(path))
        manifest["components"][0]["file"] = "gone.bin"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
        self.assertRefused(3, "iris-update", "--bundle", str(path))

    def test_not_a_zip_a_missing_file_a_manifest_with_duplicate_keys(self):
        self.assertRefused(3, "iris-update", "--bundle", self.bench.file("x.irisfw", b"junk"))
        self.assertRefused(3, "iris-update", "--bundle", str(self.bench.root / "missing.irisfw"))
        dup = self.bench.root / "dup.irisfw"
        with zipfile.ZipFile(dup, "w") as archive:
            archive.writestr("manifest.json", '{"schema": "a", "schema": "b"}')
        self.assertRefused(3, "iris-update", "--bundle", str(dup))

    def test_bundle_with_an_unsafe_member_name(self):
        path = self.bench.root / "evil.irisfw"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("manifest.json", "{}")
            archive.writestr("../escape", b"x")
        self.assertRefused(3, "iris-update", "--bundle", str(path))

    def test_manifest_with_an_erase_directive(self):
        path = web_manifest(self.bench, [("main.bin", 0x210000)], erase_all=True)
        self.assertRefused(3, "check-manifest", path)

    def test_manifest_that_would_erase_a_new_install_without_asking(self):
        path = web_manifest(self.bench, [("main.bin", 0x210000)], new_install_prompt_erase=False)
        self.assertRefused(3, "check-manifest", path)

    def test_manifest_with_a_merged_image_or_a_vibe_mode_part(self):
        for offset in (0x0, 0x20000):
            path = web_manifest(self.bench, [("main.bin", offset)])
            self.assertRefused(3, "check-manifest", path)

    def test_manifest_without_flasher_args(self):
        path = web_manifest(self.bench, [("main.bin", 0x210000)])
        (self.bench.root / "flasher_args.json").unlink()
        self.assertRefused(3, "check-manifest", path)

    def test_manifest_with_an_ask_part_that_differs_from_the_dump(self):
        path = web_manifest(self.bench, [("bootloader.bin", 0x2000)])
        self.assertRefused(3, "check-manifest", path)

    def test_a_bundle_check_needs_the_gate_for_the_table_hash(self):
        path = self.good_bundle()
        (self.bench.local / "dump_gate.json").unlink()
        self.assertRefused(5, "check-manifest", path)
        self.assertRefused(5, "iris-update", "--bundle", path)

    def test_a_web_manifest_with_only_allowed_parts_needs_no_gate(self):
        path = web_manifest(self.bench, [("main.bin", 0x210000), ("ui.bin", 0x9E0000)])
        (self.bench.local / "dump_gate.json").unlink()
        self.assertEqual(self.run_cli("check-manifest", path), 0)

    # --- vendor preconditions
    def test_iris_update_without_the_user_approval_marker(self):
        (self.bench.local / "vendor-approved").unlink()
        self.assertRefused(6, "iris-update", "--bundle", self.good_bundle())
        self.assertRefused(6, "iris-status")
        self.assertRefused(6, "enter-vibe")
        self.assertRefused(6, "leave-vibe")

    def test_iris_update_in_rom_mode_is_for_the_app_or_vibe_mode_only(self):
        bench = fake_bench.Bench(mode="rom")
        self.addCleanup(bench.cleanup)
        (bench.local / "vendor-approved").write_text("x")
        self.assertEqual(bench.run(["iris-update", "--bundle", self.good_bundle()]), 6)
        self.assertTrue(bench.nothing_spawned())

    # --- allowed
    def test_a_good_bundle_is_staged_and_handed_to_the_vendor_cli(self):
        self.assertEqual(self.run_cli("check-manifest", self.good_bundle()), 0)
        self.assertEqual(self.run_cli("iris-update", "--bundle", self.good_bundle()), 0, self.bench.err.getvalue())
        self.assertEqual(len(self.bench.spawn.calls), 1)
        argv = self.bench.spawn.calls[0]
        digest = hashlib.sha256(Path(self.good_bundle()).read_bytes()).hexdigest()
        staged = self.bench.local / "staged" / (digest + ".irisfw")
        self.assertEqual(argv[1:], [str(guard.Context(local=self.bench.local, repo=policy.REPO_ROOT,
                                                       layout=LAYOUT).vendor_cli),
                                    "--workspace", str(policy.REPO_ROOT),
                                    "iris", "system-update", "--bundle", str(staged)])
        self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
        self.assertEqual(session.read_log(self.bench.local / "session.log.json")["complete"], True)

    def test_a_vendor_failure_leaves_the_session_incomplete_and_blocks_the_next_write(self):
        self.bench.spawn.returncode = 1
        self.assertEqual(self.run_cli("iris-update", "--bundle", self.good_bundle()), 1)
        self.assertEqual(session.read_log(self.bench.local / "session.log.json")["complete"], False)
        self.bench.spawn.calls.clear()
        self.assertEqual(self.run_cli("iris-update", "--bundle", self.good_bundle()), 6)
        self.assertEqual(self.bench.spawn.calls, [])

    def test_iris_status_runs_the_read_only_vendor_command(self):
        self.bench.spawn.stdout = '{"firmware_mode": "normal"}'
        self.assertEqual(self.run_cli("iris-status"), 0)
        argv = self.bench.spawn.calls[0]
        self.assertEqual(argv[2:], ["--workspace", str(policy.REPO_ROOT), "--json", "iris", "device-status",
                                    "--inventory"])
        self.assertIn("device-status", argv)
        self.assertIn("--inventory", argv)
        self.assertNotIn("system-update", argv)

    def test_the_device_id_from_board_json_is_passed_on(self):
        self.bench.write_board(device_id="dev-123")
        self.bench.spawn.stdout = "{}"
        self.run_cli("iris-status")
        self.assertEqual(self.bench.spawn.calls[0][-2:], ["--device-id", "dev-123"])

    def test_enter_vibe_requires_firmware_mode_recovery(self):
        self.bench.spawn.by_command = [(lambda a: "device-status" in a, '{"status": {"firmware_mode": "recovery"}}')]
        self.assertEqual(self.run_cli("enter-vibe"), 0)
        self.assertIn("enter-recovery", self.bench.spawn.calls[0])
        self.bench.spawn.by_command = [(lambda a: "device-status" in a, '{"firmware_mode": "normal"}')]
        self.assertEqual(self.run_cli("enter-vibe"), 1)

    def test_leave_vibe_requires_firmware_mode_normal(self):
        # The vendor status reports "normal" for the running application (observed on the
        # board in 01-08); "application" is not a value it ever returns.
        self.bench.spawn.by_command = [(lambda a: "device-status" in a, '{"firmware_mode": "normal"}')]
        self.assertEqual(self.run_cli("leave-vibe"), 0)
        self.assertIn("restart", self.bench.spawn.calls[0])
        self.bench.spawn.by_command = [(lambda a: "device-status" in a, "not json")]
        self.assertEqual(self.run_cli("leave-vibe"), 1)

    def test_leave_vibe_fails_while_the_board_is_still_in_recovery_or_reports_application(self):
        for mode in ("recovery", "application"):
            self.bench.spawn.by_command = [(lambda a: "device-status" in a,
                                            '{"firmware_mode": "%s"}' % mode)]
            self.assertEqual(self.run_cli("leave-vibe"), 1, mode)

    def test_vibe_transitions_need_the_gate(self):
        (self.bench.local / "dump_gate.json").unlink()
        self.assertRefused(5, "enter-vibe")
        self.assertRefused(5, "leave-vibe")

    def test_the_vendor_cli_is_never_asked_to_recover_or_flash(self):
        self.bench.spawn.by_command = [(lambda a: "device-status" in a, '{"firmware_mode": "recovery"}')]
        self.run_cli("enter-vibe")
        self.run_cli("iris-update", "--bundle", self.good_bundle())
        self.run_cli("iris-status")
        for argv in self.bench.spawn.calls:
            for banned in ("recover", "flash", "app-update", "erase"):
                self.assertNotIn(banned, argv)


# --------------------------------------------------------------------------- dump, enter-rom, interrupted writes


class DumpRunner(fake_bench.SessionRecorder):
    def __init__(self, bench, differ=False, table=None, make=True):
        super().__init__()
        self.bench, self.differ, self.make = bench, differ, make
        self.table = table if table is not None else fake_bench.encode_table(bench.layout.partitions)

    def __call__(self, plan):
        super().__call__(plan)
        if self.make:
            for number, step in enumerate(plan["steps"]):
                fd = os.open(step["out"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                os.ftruncate(fd, policy.FLASH_SIZE)
                os.pwrite(fd, self.table, self.bench.layout.table_offset)
                if self.differ and number == 1:
                    os.pwrite(fd, b"\x01", 0x500000)
                os.close(fd)
        return self.returncode


class DumpCommand(BenchCase):
    def setUp(self):
        self.bench = fake_bench.Bench(mode="rom", with_dump=False)
        self.addCleanup(self.bench.cleanup)
        self.out = self.bench.root / "backup"

    def test_two_equal_reads_write_the_sentinel(self):
        runner = DumpRunner(self.bench)
        self.assertEqual(self.run_cli("dump", "--out", str(self.out), session_runner=runner), 0,
                         self.bench.err.getvalue())
        plan = runner.plans[0]
        self.assertEqual(plan["action"], "dump")
        self.assertEqual([s["out"] for s in plan["steps"]], [str(self.out / "a.bin"), str(self.out / "b.bin")])
        self.assertEqual({(s["op"], s["addr"], s["size"]) for s in plan["steps"]}, {("read", 0, 0x1000000)})
        self.assertEqual(plan["reset"], "no-reset")
        sentinel = self.bench.read_sentinel()
        self.assertEqual(set(sentinel), set(guard.SENTINEL_KEYS))
        self.assertEqual(sentinel["mac"], MAC)
        self.assertEqual(sentinel["sha256_a"], sentinel["sha256_b"])
        self.assertEqual(stat.S_IMODE((self.bench.local / "dump_gate.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.out / "a.bin").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)
        self.assertEqual(self.run_cli("gate"), 0)                       # and the gate accepts what dump wrote

    def test_two_different_reads_write_no_sentinel(self):
        self.assertEqual(self.run_cli("dump", "--out", str(self.out), session_runner=DumpRunner(self.bench, differ=True)), 5)
        self.assertFalse((self.bench.local / "dump_gate.json").exists())
        self.assertIn("differ", self.bench.err.getvalue())

    def test_a_table_that_does_not_match_the_csv_writes_no_sentinel(self):
        moved = [p if p.name != "vibe_mode" else policy.Partition(p.name, p.type, p.subtype, 0x30000, p.size)
                 for p in LAYOUT.partitions]
        runner = DumpRunner(self.bench, table=fake_bench.encode_table(moved))
        self.assertEqual(self.run_cli("dump", "--out", str(self.out), session_runner=runner), 5)
        self.assertFalse((self.bench.local / "dump_gate.json").exists())

    def test_a_session_that_wrote_nothing(self):
        self.assertEqual(self.run_cli("dump", "--out", str(self.out), session_runner=DumpRunner(self.bench, make=False)), 5)

    def test_a_failed_session_is_exit_one_and_no_sentinel(self):
        runner = DumpRunner(self.bench, make=False)
        runner.returncode = 1
        self.assertEqual(self.run_cli("dump", "--out", str(self.out), session_runner=runner), 1)
        self.assertFalse((self.bench.local / "dump_gate.json").exists())

    def test_a_directory_inside_the_repository_is_refused_and_not_created(self):
        inside = policy.REPO_ROOT / "tools" / "board" / "dump-should-not-exist"
        runner = DumpRunner(self.bench)
        self.assertEqual(self.run_cli("dump", "--out", str(inside), session_runner=runner), 3)
        self.assertFalse(inside.exists())
        self.assertEqual(runner.plans, [])

    def test_a_directory_that_others_can_read_is_refused(self):
        self.out.mkdir(mode=0o755)
        os.chmod(self.out, 0o755)
        runner = DumpRunner(self.bench)
        self.assertEqual(self.run_cli("dump", "--out", str(self.out), session_runner=runner), 3)
        self.assertEqual(runner.plans, [])

    def test_an_existing_dump_is_never_overwritten(self):
        self.out.mkdir(mode=0o700)
        (self.out / "a.bin").write_bytes(b"precious")
        runner = DumpRunner(self.bench)
        self.assertEqual(self.run_cli("dump", "--out", str(self.out), session_runner=runner), 3)
        self.assertEqual((self.out / "a.bin").read_bytes(), b"precious")
        self.assertEqual(runner.plans, [])

    def test_a_dump_in_app_mode_waits_for_enter_rom(self):
        bench = fake_bench.Bench(mode="app", with_dump=False)
        self.addCleanup(bench.cleanup)
        runner = DumpRunner(bench)
        self.assertEqual(bench.run(["dump", "--out", str(bench.root / "b")], session_runner=runner), 6)
        self.assertEqual(runner.plans, [])

    def test_a_missing_parent_directory_is_refused(self):
        self.assertEqual(self.run_cli("dump", "--out", str(self.out / "a" / "b"), session_runner=DumpRunner(self.bench)), 3)


class EnterRom(BenchCase):
    mode = "app"

    def swap_to_rom(self):
        for link in self.bench.byid.iterdir():
            link.unlink()
        for entry in (self.bench.sysfs / "bus/usb/devices").iterdir():
            if ":" not in entry.name:
                (entry / "idProduct").write_text("%04x\n" % fake_bench.ROM_PID)

    def test_the_session_resets_the_app_port_and_the_rom_device_appears(self):
        calls = []

        def runner(plan):
            calls.append(plan)
            self.swap_to_rom()
            return 0
        self.assertEqual(self.run_cli("enter-rom", session_runner=runner), 0, self.bench.err.getvalue())
        self.assertEqual(calls[0]["action"], "enter-rom")
        self.assertEqual(calls[0]["steps"], [])
        self.assertTrue(calls[0]["port"].startswith(str(self.bench.byid) + "/"))
        self.assertIn("ROM mode", self.bench.out.getvalue())

    def test_timeout_prints_the_boot_and_power_instructions(self):
        ticks = iter(range(0, 1000, 10))
        self.assertEqual(self.run_cli("enter-rom", session_runner=lambda plan: 0, clock=lambda: next(ticks)), 6)
        message = self.bench.err.getvalue()
        self.assertIn("BOOT", message)
        self.assertIn("POWER", message)

    def test_already_in_rom_does_nothing(self):
        bench = fake_bench.Bench(mode="rom")
        self.addCleanup(bench.cleanup)
        self.assertEqual(bench.run(["enter-rom"]), 0)
        self.assertTrue(bench.nothing_spawned())

    def test_a_failed_session_is_exit_one(self):
        self.assertEqual(self.run_cli("enter-rom", session_runner=lambda plan: 1), 1)


class InterruptedWrite(BenchCase):
    def interrupt(self):
        self.run_cli("write-flash", "0x210000", self.app)
        plan = self.bench.session.plans.pop()
        session.write_log(self.bench.local / "session.log.json", {"complete": False, "plan": plan, "done": []})

    def test_a_write_after_an_interrupted_write_demands_a_verify_first(self):
        self.interrupt()
        err = self.assertRefused(6, "write-flash", "0x210000", self.app)
        self.assertIn("verify-flash", err)

    def test_verify_flash_is_still_allowed_after_an_interrupted_write(self):
        self.interrupt()
        self.assertEqual(self.run_cli("verify-flash", "0x210000", self.app), 0)

    def test_dump_and_identify_are_still_allowed(self):
        self.interrupt()
        self.assertEqual(self.run_cli("identify"), 0)

    def test_a_complete_log_blocks_nothing(self):
        session.write_log(self.bench.local / "session.log.json", {"complete": True, "plan": {"steps": []}})
        self.assertEqual(self.run_cli("write-flash", "0x210000", self.app), 0)


# --------------------------------------------------------------------------- session.py with a fake esptool


class FakeEsp:
    CHIP_NAME = "ESP32-S31"

    def __init__(self, api, mac, chip):
        self.api, self.mac = api, mac
        if chip:
            self.CHIP_NAME = chip

    def read_mac(self):
        return tuple(bytes.fromhex(self.mac))

    def __enter__(self):
        self.api.calls.append(("open",))
        return self

    def __exit__(self, *exc):
        self.api.calls.append(("close",))
        return False


class FakeApi:
    """The esptool public API surface the session may use. There is no erase function on it."""

    def __init__(self, mac=MAC, chip=None, fail_on=None):
        self.calls, self.mac, self.chip, self.fail_on = [], mac, chip, fail_on

    def connect_esp(self, **kw):
        self.calls.append(("connect", kw))
        return FakeEsp(self, self.mac, self.chip)

    def run_stub(self, esp):
        self.calls.append(("stub",))
        return esp

    def attach_flash(self, esp):
        self.calls.append(("attach",))

    def _step(self, name, *args):
        self.calls.append((name,) + args)
        if self.fail_on == name:
            raise RuntimeError("%s failed" % name)

    def write_flash(self, esp, addr_data):
        self._step("write", addr_data[0][0], len(addr_data[0][1]))

    def verify_flash(self, esp, addr_data):
        self._step("verify", addr_data[0][0], len(addr_data[0][1]))

    def read_flash(self, esp, addr, size, out):
        self._step("read", addr, size, out)

    def reset_chip(self, esp, mode):
        self.calls.append(("reset", mode))

    def UnixTightReset(self, port):
        self.calls.append(("tight-reset", port.name))
        return lambda: self.calls.append(("tight-reset-called",))

    def names(self):
        return [c[0] for c in self.calls]


class FakeSerial:
    def __init__(self):
        self.opened = []

    def serial_for_url(self, url, do_not_open=False):
        port = types.SimpleNamespace(name=url, closed=False)
        port.close = lambda: setattr(port, "closed", True)
        self.opened.append((url, do_not_open, port))
        return port


class SessionCase(BenchCase):
    def setUp(self):
        super().setUp()
        self.log = self.bench.local / "session.log.json"
        self.stdout = io.StringIO()
        self.gates = []

    def plan_for(self, *argv):
        self.assertEqual(self.run_cli(*argv), 0, self.bench.err.getvalue())
        return json.loads(json.dumps(self.bench.session.plans.pop()))

    def run_session(self, plan, api=None, gate=None, serial_api=None):
        api = api or FakeApi()
        self.api = api
        gate_check = gate or (lambda local, mac: self.gates.append((local, mac)))
        code = session.run_plan(plan, log_path=self.log, api=api, serial_api=serial_api, layout=LAYOUT,
                                gate_check=gate_check, stdout=self.stdout, now=lambda: "t",
                                by_id=str(self.bench.byid) + "/")
        return code


class SessionRuns(SessionCase):
    def test_a_write_plan_runs_in_one_session_in_order_and_ends_with_a_watchdog_reset(self):
        plan = self.plan_for("write-flash", "0x210000", self.app)
        self.assertEqual(self.run_session(plan), 0, self.stdout.getvalue())
        self.assertEqual(self.api.names(),
                         ["connect", "open", "stub", "attach", "write", "verify", "reset", "close"])
        connect = self.api.calls[0][1]
        self.assertEqual(connect["port"], plan["port"])
        self.assertEqual(connect["before"], "no-reset")
        self.assertEqual(self.api.calls[4][1:], (0x210000, len(FIRMWARE)))
        self.assertEqual(self.api.calls[-2], ("reset", "watchdog-reset"))
        self.assertEqual(session.read_log(self.log)["complete"], True)
        self.assertEqual(self.gates, [(self.bench.local, MAC)])

    def test_the_api_surface_has_no_erase_and_none_was_called(self):
        plan = self.plan_for("write-flash", "0x210000", self.app)
        self.run_session(plan)
        self.assertFalse(hasattr(self.api, "erase_flash") or hasattr(self.api, "erase_region"))
        self.assertFalse([c for c in self.api.calls if "erase" in str(c[0])])

    def test_the_session_source_never_names_an_erase_force_or_a_tty(self):
        source = (HERE / "session.py").read_text()
        code = re.sub(r'""".*?"""', "", source, flags=re.S)
        for banned in ("erase_flash", "erase_region", "force=", "erase_all", "ttyACM", "ttyUSB"):
            self.assertNotIn(banned, code)

    def test_a_chip_that_is_not_an_s31_stops_everything_before_the_stub(self):
        plan = self.plan_for("write-flash", "0x210000", self.app)
        self.assertEqual(self.run_session(plan, FakeApi(chip="ESP32-S3")), 1)
        self.assertNotIn("write", self.api.names())
        self.assertNotIn("stub", self.api.names())

    def test_another_boards_mac_inside_the_session_stops_everything(self):
        plan = self.plan_for("write-flash", "0x210000", self.app)
        self.assertEqual(self.run_session(plan, FakeApi(mac=fake_bench.OTHER_MAC)), 1)
        self.assertNotIn("write", self.api.names())
        self.assertNotIn("stub", self.api.names())
        self.assertIn("not the board", self.stdout.getvalue())

    def test_a_failed_write_leaves_the_log_incomplete_and_the_next_write_is_refused(self):
        plan = self.plan_for("write-flash", "0x210000", self.app)
        self.assertEqual(self.run_session(plan, FakeApi(fail_on="write")), 1)
        self.assertNotIn("reset", self.api.names())
        self.assertEqual(session.read_log(self.log)["complete"], False)
        self.assertEqual(self.run_session(plan), 2)
        self.assertEqual(self.api.names(), [])
        self.assertEqual(self.run_cli("write-flash", "0x210000", self.app), 6)

    def test_a_failed_verify_also_leaves_the_log_incomplete(self):
        plan = self.plan_for("write-flash", "0x210000", self.app)
        self.assertEqual(self.run_session(plan, FakeApi(fail_on="verify")), 1)
        self.assertEqual(session.read_log(self.log)["complete"], False)

    def test_a_clean_verify_of_the_same_parts_clears_the_incomplete_marker(self):
        plan = self.plan_for("write-flash", "0x210000", self.app)
        self.run_session(plan, FakeApi(fail_on="write"))
        verify = self.plan_for("verify-flash", "0x210000", self.app)
        self.assertEqual(self.run_session(verify), 0)
        self.assertEqual(session.read_log(self.log)["complete"], True)
        self.assertEqual(self.run_cli("write-flash", "0x210000", self.app), 0)

    def test_a_verify_of_other_parts_does_not_clear_it(self):
        plan = self.plan_for("write-flash", "0x210000", self.app)
        self.run_session(plan, FakeApi(fail_on="write"))
        other = self.plan_for("verify-flash", "0x9e0000", self.bench.file("ui.bin", b"u" * 50))
        self.assertEqual(self.run_session(other), 0)
        self.assertEqual(session.read_log(self.log)["complete"], False)

    def test_a_failed_verify_does_not_clear_it(self):
        plan = self.plan_for("write-flash", "0x210000", self.app)
        self.run_session(plan, FakeApi(fail_on="write"))
        verify = self.plan_for("verify-flash", "0x210000", self.app)
        self.assertEqual(self.run_session(verify, FakeApi(fail_on="verify")), 1)
        self.assertEqual(session.read_log(self.log)["complete"], False)

    def test_verify_plan_does_not_reset(self):
        verify = self.plan_for("verify-flash", "0x210000", self.app)
        self.assertEqual(self.run_session(verify), 0)
        self.assertNotIn("reset", self.api.names())

    def test_dump_plan_precreates_each_file_with_mode_600_then_reads(self):
        directory = self.bench.root / "dumpdir"
        directory.mkdir(mode=0o700)
        out = str(directory / "a.bin")
        plan = {"version": 1, "action": "dump", "chip": "ESP32-S31", "mac": MAC, "mode": "rom",
                "port": self.bench.port, "reset": "no-reset",
                "steps": [{"op": "read", "addr": 0, "size": policy.FLASH_SIZE, "out": out}]}
        seen = []
        api = FakeApi()
        original = api.read_flash
        api.read_flash = lambda esp, a, s, o: (seen.append(stat.S_IMODE(os.stat(o).st_mode)), original(esp, a, s, o))
        self.assertEqual(self.run_session(plan, api), 0, self.stdout.getvalue())
        self.assertEqual(seen, [0o600])
        self.assertEqual(self.gates, [])                    # a dump writes nothing: no gate needed
        self.assertIsNone(session.read_log(self.log))       # and leaves no write marker

    def test_enter_rom_plan_uses_esptools_own_reset_on_the_by_id_port_and_closes_it(self):
        plan = {"version": 1, "action": "enter-rom", "chip": "ESP32-S31", "mac": MAC, "mode": "app",
                "port": self.bench.port, "steps": []}
        serial_api = FakeSerial()
        self.assertEqual(self.run_session(plan, serial_api=serial_api), 0)
        self.assertEqual(self.api.names(), ["tight-reset", "tight-reset-called"])
        url, do_not_open, port = serial_api.opened[0]
        self.assertEqual((url, do_not_open, port.closed), (self.bench.port, True, True))


class SessionRefusesBadPlans(SessionCase):
    def good(self):
        return self.plan_for("write-flash", "0x210000", self.app)

    def assertInvalid(self, plan, why=""):
        self.assertEqual(self.run_session(plan), 2, self.stdout.getvalue())
        self.assertEqual(self.api.calls, [], "the port was touched for an invalid plan")
        self.assertIn(why, self.stdout.getvalue())

    def test_a_plan_edited_to_write_vibe_mode(self):
        plan = self.good()
        for step in plan["steps"]:
            step["addr"] = 0x20000
        self.assertInvalid(plan, "refused")

    def test_a_plan_edited_to_straddle_into_vibe_mode(self):
        plan = self.good()
        big = self.bench.file("big.bin", b"\x09" * 0x2000)
        for step in plan["steps"]:
            step.update(addr=0x1DF000, file=big, size=0x2000, sha256=hashlib.sha256(b"\x09" * 0x2000).hexdigest())
        self.assertInvalid(plan, "vibe_mode")

    def test_a_file_changed_after_the_guard_hashed_it(self):
        plan = self.good()
        Path(self.app).write_bytes(b"\x02" * len(FIRMWARE))
        self.assertInvalid(plan, "not the file the guard hashed")

    def test_a_file_that_grew_after_the_guard_measured_it(self):
        plan = self.good()
        Path(self.app).write_bytes(FIRMWARE + b"\x00" * 5000000)
        self.assertInvalid(plan)

    def test_a_tty_port(self):
        plan = self.good()
        plan["port"] = "/dev/ttyACM0"
        self.assertInvalid(plan, "by-id")

    def test_a_by_id_path_with_a_subdirectory(self):
        plan = self.good()
        plan["port"] = "/dev/serial/by-id/../../ttyACM0"
        self.assertInvalid(plan, "by-id")

    def test_nvs_without_the_plan_flag(self):
        plan = self.good()
        for step in plan["steps"]:
            step["addr"] = 0x200000
        self.assertInvalid(plan, "nvs")

    def test_an_ask_tier_write_the_guard_did_not_flag(self):
        plan = self.plan_for("write-flash", "0x8000", self.bench.file("t.bin", fake_bench.encode_table(LAYOUT.partitions)))
        for step in plan["steps"]:
            step["tier"] = "allow"
        self.assertInvalid(plan, "did not flag")

    def test_a_write_without_its_verify(self):
        plan = self.good()
        plan["steps"] = [s for s in plan["steps"] if s["op"] == "write"]
        self.assertInvalid(plan, "verify")

    def test_overlapping_writes(self):
        plan = self.good()
        plan["steps"].insert(1, dict(plan["steps"][0], addr=0x211000))
        self.assertInvalid(plan, "overlaps")

    def test_wrong_chip_unknown_action_unknown_op_missing_mac_bad_reset(self):
        for change, why in (({"chip": "ESP32"}, "chip"), ({"action": "erase-flash"}, "action"),
                            ({"mac": "AA"}, "MAC"), ({"reset": "erase"}, "reset"), ({"version": 2}, "version"),
                            ({"steps": "x"}, "steps")):
            self.assertInvalid(dict(self.good(), **change), why)
        plan = self.good()
        plan["steps"].append({"op": "erase", "addr": 0})
        self.assertInvalid(plan, "unknown op")
        self.assertInvalid([], "version 1")

    def test_a_write_step_in_a_verify_plan_or_a_read_in_a_write_plan(self):
        verify = self.plan_for("verify-flash", "0x210000", self.app)
        verify["steps"].append(dict(verify["steps"][0], op="write"))
        self.assertInvalid(verify, "not part of")
        plan = self.good()
        plan["steps"].append({"op": "read", "addr": 0, "size": policy.FLASH_SIZE, "out": "x"})
        self.assertInvalid(plan, "only part of dump")

    def test_a_dump_into_a_directory_others_can_read(self):
        directory = self.bench.root / "open"
        directory.mkdir(mode=0o755)
        os.chmod(directory, 0o755)
        plan = {"version": 1, "action": "dump", "chip": "ESP32-S31", "mac": MAC, "mode": "rom",
                "port": self.bench.port, "steps": [
                    {"op": "read", "addr": 0, "size": policy.FLASH_SIZE, "out": str(directory / "a.bin")}]}
        self.assertInvalid(plan, "mode 700")

    def test_a_partial_dump_read(self):
        directory = self.bench.root / "closed"
        directory.mkdir(mode=0o700)
        plan = {"version": 1, "action": "dump", "chip": "ESP32-S31", "mac": MAC, "mode": "rom",
                "port": self.bench.port, "steps": [
                    {"op": "read", "addr": 0x1000, "size": 100, "out": str(directory / "a.bin")}]}
        self.assertInvalid(plan, "whole flash")

    def test_a_write_plan_is_refused_when_the_dump_gate_is_not_satisfied(self):
        def failing(local, mac):
            raise guard.GateError("no dump sentinel")
        plan = self.good()
        self.assertEqual(self.run_session(plan, gate=failing), 2)
        self.assertEqual(self.api.calls, [])

    def test_the_real_gate_check_refuses_when_there_is_no_sentinel(self):
        plan = self.good()
        (self.bench.local / "dump_gate.json").unlink()
        api = FakeApi()
        code = session.run_plan(plan, log_path=self.log, api=api, layout=LAYOUT, stdout=self.stdout,
                                by_id=str(self.bench.byid) + "/")
        self.assertEqual(code, 2)
        self.assertEqual(api.calls, [])

    def test_the_session_command_line_refuses_a_missing_plan(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(session.main([str(self.bench.root / "nope.json")]), 2)
            self.assertEqual(session.main([]), 2)


# --------------------------------------------------------------------------- the command line, as a process


class CommandLine(unittest.TestCase):
    """guard.py as a process, with stub executables first on PATH that fail the test if run."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix="guardcli-"))
        cls.stubs = cls.root / "stubs"
        cls.stubs.mkdir()
        cls.reached = cls.root / "REACHED"
        for name in ("esptool", "esptool.py", "mosaico.py", "docker", "idf.py", "python3-real"):
            stub = cls.stubs / name
            stub.write_text('#!/bin/sh\necho "$0 $@" >> %s\nexit 99\n' % cls.reached)
            stub.chmod(0o755)
        cls.local = cls.root / "local"
        cls.local.mkdir(mode=0o700)

    @classmethod
    def tearDownClass(cls):
        __import__("shutil").rmtree(cls.root, ignore_errors=True)

    def guard(self, *argv):
        env = {"PATH": str(self.stubs), "MA_LOCAL_DIR": str(self.local), "PYTHONDONTWRITEBYTECODE": "1",
               "HOME": str(self.root)}
        return subprocess.run([sys.executable, "-B", str(HERE / "guard.py")] + list(argv), env=env,
                              capture_output=True, text=True, timeout=60)

    def assertNoStub(self):
        self.assertFalse(self.reached.exists(), "a stub external command was run")

    def test_help_exits_zero_and_lists_exactly_the_subcommands(self):
        result = self.guard("--help")
        self.assertEqual(result.returncode, 0)
        listed = re.search(r"\{([a-z\-,]+)\}", result.stdout).group(1).split(",")
        self.assertEqual(listed, list(policy.SUBCOMMANDS))
        self.assertEqual(sorted(policy.SUBCOMMANDS), sorted(guard.HANDLERS))
        for name in policy.SUBCOMMANDS:
            self.assertIn(name, result.stdout)

    def test_identify_with_no_board_json_exits_four_and_opens_no_port(self):
        result = self.guard("identify")
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn("board.json", result.stderr + result.stdout)
        self.assertNoStub()

    def test_a_write_to_vibe_mode_exits_three(self):
        result = self.guard("write-flash", "0x20000", str(HERE / "README.md"))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertNoStub()

    def test_refused_forms_exit_three(self):
        for argv in (["erase-flash"], ["erase-region", "0x0", "0x1000"], ["write-flash", "--force", "0x210000", "x"],
                     ["write-flash", "--erase-all", "0x210000", "x"], ["write-flash", "@args"],
                     ["write-flash", "0x210000", "/dev/ttyACM0"], ["dump", "--no-stub", "--out", "x"], []):
            result = self.guard(*argv)
            self.assertEqual(result.returncode, 3, "%r: %s" % (argv, result.stderr))
        self.assertNoStub()

    def test_a_valid_write_with_no_board_is_an_identity_failure_not_a_pass(self):
        result = self.guard("write-flash", "0x210000", str(HERE / "policy.py"))
        self.assertEqual(result.returncode, 4)
        self.assertNoStub()

    def test_the_word_bypass_appears_once_and_only_to_say_there_is_none(self):
        lines = [l for l in (HERE / "guard.py").read_text().splitlines() if "bypass" in l.lower()]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("There is no bypass", lines[0])

    def test_no_module_imports_esptool_or_serial_at_import_time(self):
        for name in ("guard.py", "policy.py", "session.py"):
            for line in (HERE / name).read_text().splitlines():
                self.assertFalse(re.match(r"(import|from)\s+(esptool|serial)\b", line), (name, line))

    def test_the_guard_never_opens_a_port(self):
        code = re.sub(r'""".*?"""', "", (HERE / "guard.py").read_text(), flags=re.S)
        for banned in ("serial.Serial", "import serial", "serial_for_url", "import esptool", 'open("/dev'):
            self.assertNotIn(banned, code)


if __name__ == "__main__":
    unittest.main()
