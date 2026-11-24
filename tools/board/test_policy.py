"""Tests for policy.py and the first allowed write, end to end, with no hardware.

Run: python3 -m unittest discover -s tools/board -p 'test_policy.py'
"""
import hashlib
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_bench  # noqa: E402
import policy  # noqa: E402
from policy import Refusal, Tier  # noqa: E402

LAYOUT = policy.load_layout()
BY_NAME = {p.name: p for p in policy.load_partitions()}
ALLOW, ASK, REFUSE = Tier.ALLOW, Tier.ASK, Tier.REFUSE


def tier(start, size=1, allow_nvs=False):
    return policy.classify(start, size, LAYOUT, allow_nvs).tier


def bootloader_image(chip_id=policy.CHIP_ID, size=0x4000, fill=0x11):
    head = bytearray(b"\xe9" + bytes(15))
    struct.pack_into("<H", head, 12, chip_id)
    return bytes(head) + bytes([fill]) * (size - len(head))


class LayoutFromCsv(unittest.TestCase):
    """The numbers the refusals depend on come from the CSV, not from this file."""

    def test_literal_addresses_used_below_match_the_csv(self):
        self.assertEqual(BY_NAME["vibe_mode"].offset, 0x20000)
        self.assertEqual(BY_NAME["vibe_mode"].end, 0x1E0000)
        self.assertEqual(BY_NAME["sysmeta"].offset, 0xC000)
        self.assertEqual(BY_NAME["nvs"].offset, 0x200000)
        self.assertEqual(BY_NAME["main_app"].offset, 0x210000)
        self.assertEqual(BY_NAME["ui_apps"].offset, 0x9E0000)
        self.assertEqual(BY_NAME["system"].offset, 0xD00000)
        self.assertEqual(BY_NAME["otadata"].offset, 0x9000)
        self.assertEqual(LAYOUT.table_offset, 0x8000)

    def test_k_suffix_sizes_parse(self):
        self.assertEqual(BY_NAME["main_app"].size, 8000 * 1024)
        self.assertEqual(BY_NAME["ui_apps"].size, 3200 * 1024)
        self.assertEqual(BY_NAME["system"].size, 3000 * 1024)
        self.assertEqual(BY_NAME["system"].end, 0xFEE000)

    def test_parse_size_forms(self):
        self.assertEqual(policy.parse_size("0x1c0000"), 0x1C0000)
        self.assertEqual(policy.parse_size("4096"), 4096)
        self.assertEqual(policy.parse_size("2M"), 0x200000)
        with self.assertRaises(ValueError):
            policy.parse_size("12 K")
        with self.assertRaises(ValueError):
            policy.parse_size("")

    def test_blank_offset_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.csv"
            path.write_text("main_app, app, ota_0, , 8000K\n")
            with self.assertRaises(ValueError):
                policy.load_partitions(path)

    def test_every_regions_role_follows_its_name(self):
        roles = {r.name: r.role for r in LAYOUT.regions}
        self.assertEqual(roles["vibe_mode"], "refuse")
        self.assertEqual(roles["sysmeta"], "refuse")
        self.assertEqual(roles["phy_init"], "refuse")
        self.assertEqual(roles["coredump"], "refuse")
        self.assertEqual(roles["nvs"], "nvs")
        self.assertEqual([roles[n] for n in ("bootloader", "partition_table", "otadata")], ["ask"] * 3)

    def test_a_renamed_required_partition_stops_the_policy_from_building(self):
        parts = [p for p in policy.load_partitions() if p.name != "main_app"]
        with self.assertRaises(ValueError):
            policy.build_layout(parts, 0x8000)

    def test_an_unknown_partition_is_refused_not_allowed(self):
        parts = list(policy.load_partitions())
        parts.append(policy.Partition("model", "data", "0x40", 0xFEE000, 0x12000))
        layout = policy.build_layout(parts, 0x8000)
        self.assertEqual(policy.classify(0xFEE000, 1, layout).tier, REFUSE)

    def test_overlapping_partitions_do_not_build(self):
        parts = list(policy.load_partitions())
        parts.append(policy.Partition("extra", "data", "nvs", 0x210000, 0x1000))
        with self.assertRaises(ValueError):
            policy.build_layout(parts, 0x8000)


class RangeTiers(unittest.TestCase):
    def test_refuse_vibe_mode_start(self):
        self.assertEqual(tier(0x20000), REFUSE)

    def test_refuse_a_write_that_starts_before_and_straddles_vibe_mode_end(self):
        self.assertEqual(tier(0x1DF000, 0x2000), REFUSE)

    def test_refuse_a_write_that_enters_vibe_mode_from_below(self):
        self.assertEqual(tier(0x1F000, 0x2000), REFUSE)

    def test_refuse_offset_zero_merged_image(self):
        self.assertEqual(tier(0x0, 0x1000000), REFUSE)
        self.assertEqual(tier(0x0, 0x1000), REFUSE)

    def test_refuse_sysmeta(self):
        self.assertEqual(tier(0xC000), REFUSE)

    def test_refuse_phy_init_and_coredump(self):
        self.assertEqual(tier(0xB000), REFUSE)
        self.assertEqual(tier(0x1E0000), REFUSE)

    def test_refuse_nvs_without_the_flag(self):
        self.assertEqual(tier(0x200000), REFUSE)

    def test_allow_nvs_with_the_flag_but_not_beyond_it(self):
        self.assertEqual(tier(0x200000, 0x6000, allow_nvs=True), ALLOW)
        self.assertEqual(tier(0x200000, 0x6001, allow_nvs=True), REFUSE)

    def test_refuse_the_gap_after_nvs(self):
        self.assertEqual(tier(0x206000), REFUSE)
        self.assertEqual(tier(0x20F000), REFUSE)

    def test_refuse_at_and_above_the_end_of_flash(self):
        self.assertEqual(tier(0x1000000), REFUSE)
        self.assertEqual(tier(0x2000000), REFUSE)

    def test_refuse_the_tail_after_system(self):
        self.assertEqual(tier(0xFEE000), REFUSE)
        self.assertEqual(tier(0xFED000, 0x2000), REFUSE)

    def test_allow_the_three_app_regions(self):
        self.assertEqual(tier(0x210000), ALLOW)
        self.assertEqual(tier(0x9E0000), ALLOW)
        self.assertEqual(tier(0xD00000), ALLOW)

    def test_allow_up_to_the_last_sector_of_each_region(self):
        self.assertEqual(tier(BY_NAME["main_app"].end - 0x1000), ALLOW)
        self.assertEqual(tier(BY_NAME["system"].end - 0x1000), ALLOW)

    def test_ask_for_bootloader_table_and_otadata(self):
        self.assertEqual(tier(0x2000), ASK)
        self.assertEqual(tier(0x8000), ASK)
        self.assertEqual(tier(0x9000), ASK)

    def test_one_byte_over_the_end_of_main_app_crosses_and_is_refused(self):
        self.assertEqual(tier(BY_NAME["main_app"].end - 0x1000, 0x1001), REFUSE)

    def test_a_write_wholly_inside_one_region_may_be_large(self):
        self.assertEqual(tier(0x210000, BY_NAME["main_app"].size), ALLOW)
        self.assertEqual(tier(0x210000, BY_NAME["main_app"].size + 1), REFUSE)

    def test_main_app_into_ui_apps_is_refused_even_though_both_allow(self):
        self.assertEqual(tier(0x9DF000, 0x2000), REFUSE)

    def test_bootloader_into_table_is_refused(self):
        self.assertEqual(tier(0x2000, 0x7000), REFUSE)

    def test_table_into_otadata_is_refused(self):
        self.assertEqual(tier(0x8000, 0x2000), REFUSE)

    def test_unaligned_start_is_refused(self):
        self.assertEqual(tier(0x210001), REFUSE)
        self.assertEqual(tier(0x210800), REFUSE)

    def test_empty_and_negative_ranges_are_refused(self):
        self.assertEqual(tier(0x210000, 0), REFUSE)
        self.assertEqual(tier(-0x1000, 1), REFUSE)

    def test_the_end_is_rounded_up_to_a_sector(self):
        decision = policy.classify(BY_NAME["ui_apps"].end - 0x1000, 0x1000, LAYOUT)
        self.assertEqual(decision.tier, ALLOW)
        self.assertEqual(policy.round_up(1), 0x1000)
        self.assertEqual(policy.round_up(0x1000), 0x1000)
        self.assertEqual(policy.round_up(0x1001), 0x2000)

    def test_classify_range_loads_the_layout_itself(self):
        self.assertEqual(policy.classify_range(0x20000, 1), REFUSE)
        self.assertEqual(policy.classify_range(0x210000, 1), ALLOW)

    def test_the_reason_names_what_was_hit(self):
        self.assertIn("vibe_mode", policy.classify(0x1DF000, 0x2000, LAYOUT).reason)


class PartitionTable(unittest.TestCase):
    def test_roundtrip_matches_the_csv(self):
        image = fake_bench.encode_table(LAYOUT.partitions)
        ok, why = policy.table_matches(policy.decode_partition_table(image), LAYOUT)
        self.assertTrue(ok, why)

    def test_a_moved_vibe_mode_is_detected(self):
        parts = [p if p.name != "vibe_mode" else policy.Partition(p.name, p.type, p.subtype, 0x30000, p.size)
                 for p in LAYOUT.partitions]
        ok, why = policy.table_matches(
            policy.decode_partition_table(fake_bench.encode_table(parts)), LAYOUT)
        self.assertFalse(ok)
        self.assertIn("vibe_mode", why)

    def test_an_extra_partition_is_detected(self):
        parts = list(LAYOUT.partitions) + [policy.Partition("model", "data", "nvs", 0xFEE000, 0x1000)]
        ok, why = policy.table_matches(
            policy.decode_partition_table(fake_bench.encode_table(parts)), LAYOUT)
        self.assertFalse(ok)
        self.assertIn("extra", why)

    def test_a_bad_md5_entry_is_an_error(self):
        image = bytearray(fake_bench.encode_table(LAYOUT.partitions))
        image[len(LAYOUT.partitions) * 32 + 20] ^= 0xFF
        with self.assertRaises(policy.TableError):
            policy.decode_partition_table(bytes(image))

    def test_garbage_is_an_error(self):
        with self.assertRaises(policy.TableError):
            policy.decode_partition_table(b"\x01" * 0x1000)

    def test_a_table_with_no_end_marker_is_an_error(self):
        with self.assertRaises(policy.TableError):
            policy.decode_partition_table(fake_bench.encode_table(LAYOUT.partitions, md5=False)[:9 * 32])

    def test_table_hash_is_over_the_padded_sector(self):
        body = fake_bench.encode_table(LAYOUT.partitions)[:0xC00]
        self.assertEqual(policy.table_sha256(body), policy.table_sha256(body.ljust(0x1000, b"\xff")))


# A partition table written by ESP-IDF's own gen_esp32part.py (v5.5.5 checkout, --offset 0x8000) from
# partitions_16MB.csv. It is here so the decoder is checked against the real tool and not only
# against fake_bench.encode_table, which this project wrote. If partitions_16MB.csv changes,
# regenerate it: python3 $IDF_PATH/components/partition_table/gen_esp32part.py --offset 0x8000 \
#   partitions_16MB.csv table.bin && base64 -w0 table.bin
GEN_ESP32PART_OUTPUT = (
    "qlABAACQAAAAIAAAb3RhZGF0YQAAAAAAAAAAAAAAAACqUAEBALAAAAAQAABwaHlfaW5pdAAAAAAA"
    "AAAAAAAAAKpQAQIAwAAAAEABAHN5c21ldGEAAAAAAAAAAAAAAAAAqlAAIAAAAgAAABwAdmliZV9t"
    "b2RlAAAAAAAAAAAAAACqUAEDAAAeAAAAAgBjb3JlZHVtcAAAAAAAAAAAAAAAAKpQAQIAACAAAGAA"
    "AG52cwAAAAAAAAAAAAAAAAAAAAAAqlAAEAAAIQAAAH0AbWFpbl9hcHAAAAAAAAAAAAAAAACqUAFB"
    "AACeAAAAMgB1aV9hcHBzAAAAAAAAAAAAAAAAAKpQAYMAANAAAOAuAHN5c3RlbQAAAAAAAAAAAAAA"
    "AAAA6+v//////////////////9P1SpipinreFBOi7S95vI//////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////////////"
    "////////////////////////////////////////////////////////////////////"
)


class DecoderAgainstTheRealTool(unittest.TestCase):
    def table(self):
        import base64
        return base64.b64decode("".join(GEN_ESP32PART_OUTPUT))

    def test_the_real_tools_table_decodes_and_matches_the_csv(self):
        ok, why = policy.table_matches(policy.decode_partition_table(self.table()), LAYOUT)
        self.assertTrue(ok, why)

    def test_the_real_tools_md5_entry_is_verified(self):
        damaged = bytearray(self.table())
        damaged[len(LAYOUT.partitions) * 32 + 30] ^= 0x01
        with self.assertRaises(policy.TableError):
            policy.decode_partition_table(bytes(damaged))

    def test_the_real_tools_table_passes_the_ask_content_check_and_still_asks(self):
        verdict = policy.check_write_plan([policy.make_part(0x8000, self.table(), "table.bin")], LAYOUT)
        self.assertEqual((verdict.refusals, verdict.exit_code), ((), 6))


class WritePlans(unittest.TestCase):
    def verdict(self, parts, **kw):
        return policy.check_write_plan(parts, LAYOUT, **kw)

    def test_an_allowed_part_has_exit_zero(self):
        v = self.verdict([policy.make_part(0x210000, b"app" * 100, "app.bin")])
        self.assertEqual(v.exit_code, 0)
        self.assertEqual(v.refusals, ())

    def test_a_refused_part_has_exit_three_and_names_the_file(self):
        v = self.verdict([policy.make_part(0x20000, b"x", "vibe.bin")])
        self.assertEqual(v.exit_code, 3)
        self.assertIn("vibe.bin", v.refusals[0])

    def test_no_parts_is_refused(self):
        self.assertEqual(self.verdict([]).exit_code, 3)

    def test_overlapping_parts_are_refused(self):
        v = self.verdict([policy.make_part(0x210000, b"a" * 0x3000), policy.make_part(0x212000, b"b")])
        self.assertEqual(v.exit_code, 3)
        self.assertIn("overlaps", v.refusals[0])

    def test_adjacent_parts_are_fine(self):
        v = self.verdict([policy.make_part(0x210000, b"a" * 0x3000), policy.make_part(0x213000, b"b")])
        self.assertEqual(v.exit_code, 0)

    def test_nvs_needs_the_flag(self):
        part = policy.make_part(0x200000, b"n")
        self.assertEqual(self.verdict([part]).exit_code, 3)
        self.assertEqual(self.verdict([part], allow_nvs=True).exit_code, 0)

    def test_part_hashes_cover_the_sector_padding(self):
        part = policy.make_part(0x210000, b"abc")
        self.assertEqual(part.sha256, hashlib.sha256(b"abc").hexdigest())
        self.assertEqual(part.sha256_padded, hashlib.sha256(b"abc" + b"\xff" * 0xFFD).hexdigest())
        self.assertEqual(part.padded_size, 0x1000)

    # --- ASK tier
    def dump_of(self, addr, data):
        padded = data.ljust(policy.round_up(len(data)), b"\xff")
        return lambda start, length: hashlib.sha256(
            padded if (start, length) == (addr, len(padded)) else b"other").hexdigest()

    def test_bootloader_equal_to_the_dump_needs_no_approval(self):
        image = bootloader_image()
        part = policy.make_part(0x2000, image, "bootloader.bin")
        v = self.verdict([part], dump_sha256=self.dump_of(0x2000, image))
        self.assertEqual(v.exit_code, 0)
        self.assertTrue(v.parts[0].equal_to_dump)

    def test_bootloader_that_differs_waits_for_approval(self):
        part = policy.make_part(0x2000, bootloader_image(), "bootloader.bin")
        v = self.verdict([part], dump_sha256=self.dump_of(0x2000, bootloader_image(fill=0x22)))
        self.assertEqual(v.exit_code, 6)
        self.assertFalse(v.parts[0].equal_to_dump)
        self.assertEqual(len(v.pending), 1)

    def test_approval_must_name_the_exact_offset_and_hash(self):
        part = policy.make_part(0x2000, bootloader_image(), "bootloader.bin")
        dump = self.dump_of(0x2000, b"different")
        good = {"parts": [{"addr": 0x2000, "sha256": part.sha256}]}
        self.assertEqual(self.verdict([part], dump_sha256=dump, approval=good).exit_code, 0)
        for bad in ({"parts": [{"addr": 0x2000, "sha256": "0" * 64}]},
                    {"parts": [{"addr": 0x9000, "sha256": part.sha256}]},
                    {"parts": []}, {}, None, "yes", {"parts": "all"}):
            self.assertEqual(self.verdict([part], dump_sha256=dump, approval=bad).exit_code, 6, bad)

    def test_without_a_dump_an_ask_part_is_pending(self):
        part = policy.make_part(0x9000, b"\xff" * 0x2000, "otadata.bin")
        self.assertEqual(self.verdict([part]).exit_code, 6)

    def test_bootloader_for_another_chip_is_refused_even_if_approved(self):
        part = policy.make_part(0x2000, bootloader_image(chip_id=5), "bootloader.bin")
        approval = {"parts": [{"addr": 0x2000, "sha256": part.sha256}]}
        v = self.verdict([part], approval=approval)
        self.assertEqual(v.exit_code, 3)
        self.assertIn("chip id", v.refusals[0])

    def test_bootloader_without_an_image_header_is_refused(self):
        self.assertEqual(self.verdict([policy.make_part(0x2000, b"\x00" * 0x4000)]).exit_code, 3)

    def test_partition_table_that_moves_vibe_mode_is_refused_even_if_approved(self):
        parts = [p if p.name != "vibe_mode" else policy.Partition(p.name, p.type, p.subtype, 0x30000, p.size)
                 for p in LAYOUT.partitions]
        part = policy.make_part(0x8000, fake_bench.encode_table(parts), "table.bin")
        approval = {"parts": [{"addr": 0x8000, "sha256": part.sha256}]}
        v = self.verdict([part], approval=approval)
        self.assertEqual(v.exit_code, 3)
        self.assertIn("partitions_16MB.csv", v.refusals[0])

    def test_partition_table_that_matches_the_csv_is_only_ask(self):
        table = fake_bench.encode_table(LAYOUT.partitions)
        part = policy.make_part(0x8000, table, "table.bin")
        self.assertEqual(self.verdict([part]).exit_code, 6)
        self.assertEqual(self.verdict([part], dump_sha256=self.dump_of(0x8000, table)).exit_code, 0)

    def test_an_ask_part_must_start_at_its_region(self):
        self.assertEqual(self.verdict([policy.make_part(0xA000, b"\xff" * 0x1000)]).exit_code, 3)

    def test_verdict_keeps_every_part_in_order(self):
        parts = [policy.make_part(0x210000, b"a"), policy.make_part(0x9E0000, b"b")]
        self.assertEqual([v.part.addr for v in self.verdict(parts).parts], [0x210000, 0x9E0000])


class ArgvPolicy(unittest.TestCase):
    def refused(self, *argv):
        with self.assertRaises(Refusal) as caught:
            policy.check_argv(list(argv))
        self.assertEqual(caught.exception.code, 3)
        return str(caught.exception)

    def test_allowed_forms(self):
        self.assertEqual(policy.check_argv(["identify"]).name, "identify")
        cmd = policy.check_argv(["write-flash", "0x210000", "app.bin", "0x9e0000", "ui.bin"])
        self.assertEqual(cmd.pairs, ((0x210000, "app.bin"), (0x9E0000, "ui.bin")))
        self.assertFalse(cmd.allow_nvs)
        self.assertTrue(policy.check_argv(["write-flash", "--allow-nvs", "0x200000", "n.bin"]).allow_nvs)
        self.assertEqual(policy.check_argv(["dump", "--out", "/home/x/d"]).out, "/home/x/d")
        self.assertEqual(policy.check_argv(["dump", "--out=/home/x/d"]).out, "/home/x/d")
        self.assertEqual(policy.check_argv(["iris-update", "--bundle", "b.irisfw"]).bundle, "b.irisfw")
        self.assertEqual(policy.check_argv(["check-manifest", "m.json"]).manifest, "m.json")
        self.assertTrue(policy.check_argv(["--help"]).help)

    def test_every_listed_subcommand_parses_in_its_simplest_form(self):
        forms = {"dump": ["--out", "d"], "write-flash": ["0x210000", "f"], "verify-flash": ["0x210000", "f"],
                 "iris-update": ["--bundle", "b"], "check-manifest": ["m"]}
        for name in policy.SUBCOMMANDS:
            self.assertEqual(policy.check_argv([name] + forms.get(name, [])).name, name)

    def test_erase_forms_are_refused(self):
        for name in ("erase-flash", "erase_flash", "erase-region", "erase_region", "merge-bin"):
            self.assertIn("not offered", self.refused(name))
        self.refused("erase-region", "0x0", "0x1000")

    def test_force_and_erase_all_flags_are_refused(self):
        self.assertIn("--force", self.refused("write-flash", "--force", "0x210000", "f"))
        self.refused("write-flash", "--erase-all", "0x210000", "f")
        self.refused("write-flash", "-e", "0x210000", "f")
        self.refused("write-flash", "0x210000", "f", "--force")

    def test_no_stub_is_refused_for_dump(self):
        self.assertIn("--no-stub", self.refused("dump", "--no-stub", "--out", "d"))

    def test_argument_files_are_refused(self):
        self.assertIn("argument files", self.refused("write-flash", "@args.txt"))
        self.refused("write-flash", "0x210000", "@f")

    def test_device_paths_are_refused_anywhere(self):
        self.refused("write-flash", "0x210000", "/dev/ttyACM0")
        self.refused("identify", "/dev/ttyUSB1")
        self.refused("dump", "--out", "/dev/shm/d")
        self.refused("write-flash", "0x210000", "ttyACM0")
        self.refused("--port", "/dev/serial/by-id/usb-x-if00", "write-flash")

    def test_port_and_chip_flags_are_refused(self):
        self.assertIn("no port argument", self.refused("write-flash", "--port", "p", "0x210000", "f"))
        self.refused("identify", "--chip", "esp32")

    def test_unknown_flags_and_subcommands_are_refused(self):
        self.refused("write-flash", "--frobnicate", "0x210000", "f")
        self.refused("recover")
        self.refused("frobnicate")
        self.refused("--frobnicate")

    def test_malformed_addresses_and_pairs_are_refused(self):
        self.refused("write-flash", "210000", "f")
        self.refused("write-flash", "0x", "f")
        self.refused("write-flash", "0x210000")
        self.refused("write-flash", "0x210000", "f", "0x9e0000")
        self.refused("write-flash")
        self.refused("write-flash", "--allow-nvs")
        self.refused("write-flash", "--allow-nvs", "--allow-nvs", "0x200000", "f")

    def test_allow_nvs_is_not_accepted_by_verify_flash(self):
        self.refused("verify-flash", "--allow-nvs", "0x200000", "f")

    def test_extra_arguments_are_refused(self):
        self.refused("identify", "extra")
        self.refused("gate", "now")
        self.refused("dump")
        self.refused("dump", "--out")
        self.refused("iris-update")
        self.refused("check-manifest")
        self.refused("check-manifest", "a", "b")

    def test_no_arguments_is_refused(self):
        self.refused()

    def test_help_takes_no_company(self):
        self.refused("--help", "write-flash")


class BundleManifest(unittest.TestCase):
    TABLE = "ab" * 32

    def manifest(self, **changes):
        base = {
            "schema": policy.UPDATE_SCHEMA,
            "target": {"chip_id": policy.CHIP_ID, "flash_size": policy.FLASH_SIZE},
            "target_layout_sha256": self.TABLE,
            "components": [
                {"id": 1, "kind": "application", "target_offset": 0x210000, "size": 0x100000},
                {"id": 2, "kind": "data", "target_offset": 0x9E0000, "size": 0x1000},
                {"id": 3, "kind": "data", "target_offset": 0xD00000, "size": 0x1000},
                {"id": 4, "kind": "partition_table", "target_offset": 0x8000, "size": 0x1000,
                 "sha256": self.TABLE},
            ],
        }
        base.update(changes)
        return base

    def check(self, manifest):
        return policy.check_bundle_manifest(manifest, LAYOUT, self.TABLE)

    def test_the_normal_bundle_is_accepted(self):
        self.check(self.manifest())

    def test_refuses_a_vibe_mode_component_of_any_kind(self):
        for kind in ("application", "data", "recovery", "bootloader"):
            m = self.manifest(components=[{"id": 1, "kind": kind, "target_offset": 0x20000, "size": 0x1000}])
            with self.assertRaises(Refusal, msg=kind):
                self.check(m)

    def test_refuses_the_recovery_kind_even_at_an_allowed_offset(self):
        m = self.manifest(components=[{"id": 1, "kind": "recovery", "target_offset": 0x210000, "size": 0x1000}])
        with self.assertRaises(Refusal):
            self.check(m)

    def test_refuses_a_bootloader_component(self):
        m = self.manifest(components=[{"id": 1, "kind": "bootloader", "target_offset": 0x2000, "size": 0x6000}])
        with self.assertRaises(Refusal):
            self.check(m)

    def test_refuses_an_application_at_the_wrong_offset(self):
        m = self.manifest(components=[{"id": 1, "kind": "application", "target_offset": 0x9E0000, "size": 0x1000}])
        with self.assertRaises(Refusal):
            self.check(m)

    def test_refuses_data_outside_ui_apps_and_system(self):
        for offset in (0x200000, 0x210000, 0x1E0000):
            m = self.manifest(components=[{"id": 1, "kind": "data", "target_offset": offset, "size": 0x1000}])
            with self.assertRaises(Refusal, msg=hex(offset)):
                self.check(m)

    def test_refuses_data_that_runs_past_its_region(self):
        m = self.manifest(components=[{"id": 1, "kind": "data", "target_offset": 0x9DF000, "size": 0x2000}])
        with self.assertRaises(Refusal):
            self.check(m)

    def test_refuses_a_modified_partition_table(self):
        m = self.manifest()
        m["components"][3]["sha256"] = "cd" * 32
        with self.assertRaises(Refusal) as caught:
            self.check(m)
        self.assertIn("partition table", str(caught.exception))

    def test_refuses_a_table_at_another_offset(self):
        m = self.manifest(components=[{"id": 4, "kind": "partition_table", "target_offset": 0x9000,
                                       "size": 0x1000, "sha256": self.TABLE}])
        with self.assertRaises(Refusal):
            self.check(m)

    def test_refuses_another_chip_flash_size_or_schema(self):
        for change in ({"target": {"chip_id": 5, "flash_size": policy.FLASH_SIZE}},
                       {"target": {"chip_id": 32, "flash_size": 0x400000}},
                       {"schema": "esp-iris-system-update/0.1"}):
            with self.assertRaises(Refusal, msg=change):
                self.check(self.manifest(**change))

    def test_refuses_a_bundle_built_for_another_layout(self):
        with self.assertRaises(Refusal):
            self.check(self.manifest(target_layout_sha256="ef" * 32))

    def test_an_all_zero_layout_hash_is_accepted_when_there_is_no_table(self):
        self.check(self.manifest(target_layout_sha256="0" * 64, components=[
            {"id": 1, "kind": "application", "target_offset": 0x210000, "size": 0x1000}]))

    def test_refuses_empty_or_long_component_lists_and_non_objects(self):
        for components in ([], "x", [1], [{"id": 1}] * 9):
            with self.assertRaises(Refusal, msg=str(components)):
                self.check(self.manifest(components=components))
        with self.assertRaises(Refusal):
            self.check([])

    def test_refuses_non_integer_offsets(self):
        m = self.manifest(components=[{"id": 1, "kind": "application", "target_offset": "0x210000", "size": 0x1000}])
        with self.assertRaises(Refusal):
            self.check(m)


class WebManifest(unittest.TestCase):
    ARGS = {"flash_files": {"0x210000": "app/main.bin", "0x9e0000": "ui.bin", "0x2000": "bootloader/bootloader.bin"}}

    def manifest(self, parts=None, **top):
        m = {"name": "x", "version": "1", "new_install_prompt_erase": True,
             "builds": [{"chipFamily": "ESP32-S31", "parts": parts if parts is not None else [
                 {"path": "main.bin", "offset": 0x210000}, {"path": "ui.bin", "offset": 0x9E0000}]}]}
        m.update(top)
        return m

    SIZES = {"main.bin": 0x100000, "ui.bin": 0x1000, "bootloader.bin": 0x4000}

    def check(self, manifest, **kw):
        policy.check_web_manifest(manifest, self.ARGS, self.SIZES, LAYOUT, **kw)

    def test_accepts_the_app_parts(self):
        self.check(self.manifest())

    def test_refuses_another_chip_family(self):
        m = self.manifest()
        m["builds"][0]["chipFamily"] = "ESP32-S3"
        with self.assertRaises(Refusal):
            self.check(m)

    def test_refuses_an_erase_that_would_happen_without_asking(self):
        for top in ({"new_install_prompt_erase": False}, {"new_install_prompt_erase": None}):
            with self.assertRaises(Refusal, msg=str(top)):
                self.check(self.manifest(**top))
        m = self.manifest()
        del m["new_install_prompt_erase"]
        with self.assertRaises(Refusal):
            self.check(m)

    def test_skip_erase_is_also_acceptable(self):
        m = self.manifest(new_install_skip_erase=True)
        del m["new_install_prompt_erase"]
        self.check(m)

    def test_refuses_any_other_erase_directive(self):
        for top in ({"erase_all": True}, {"eraseFirst": True}):
            with self.assertRaises(Refusal, msg=str(top)):
                self.check(self.manifest(**top))
        m = self.manifest()
        m["builds"][0]["erase_flash"] = True
        with self.assertRaises(Refusal):
            self.check(m)

    def test_refuses_a_part_in_vibe_mode_or_at_zero(self):
        for offset in (0x20000, 0x0, 0x1DF000):
            args = dict(self.ARGS, flash_files={hex(offset): "main.bin"})
            m = self.manifest(parts=[{"path": "main.bin", "offset": offset}])
            with self.assertRaises(Refusal, msg=hex(offset)):
                policy.check_web_manifest(m, args, self.SIZES, LAYOUT)

    def test_refuses_a_part_the_build_did_not_produce(self):
        m = self.manifest(parts=[{"path": "main.bin", "offset": 0x210000}, {"path": "evil.bin", "offset": 0xD00000}])
        with self.assertRaises(Refusal):
            self.check(m)

    def test_refuses_paths_that_climb_out(self):
        for path in ("../main.bin", "/etc/passwd"):
            m = self.manifest(parts=[{"path": path, "offset": 0x210000}])
            with self.assertRaises(Refusal, msg=path):
                self.check(m)

    def test_an_ask_part_is_refused_unless_it_equals_the_dump(self):
        m = self.manifest(parts=[{"path": "bootloader.bin", "offset": 0x2000}])
        with self.assertRaises(Refusal):
            self.check(m)
        with self.assertRaises(Refusal):
            self.check(m, dump_equal=lambda a, p: False)
        self.check(m, dump_equal=lambda a, p: (a, p) == (0x2000, "bootloader.bin"))

    def test_refuses_overlapping_parts(self):
        args = dict(self.ARGS, flash_files={"0x210000": "main.bin", "0x211000": "ui.bin"})
        m = self.manifest(parts=[{"path": "main.bin", "offset": 0x210000}, {"path": "ui.bin", "offset": 0x211000}])
        with self.assertRaises(Refusal):
            policy.check_web_manifest(m, args, self.SIZES, LAYOUT)

    def test_refuses_no_builds_no_parts_and_no_flasher_args(self):
        for m in ({}, {"builds": []}, self.manifest(parts=[])):
            with self.assertRaises(Refusal):
                self.check(m)
        with self.assertRaises(Refusal):
            policy.check_web_manifest(self.manifest(), {}, self.SIZES, LAYOUT)

    def test_refuses_an_erase_in_the_flasher_args(self):
        args = dict(self.ARGS, write_flash_args=["--erase-all"])
        with self.assertRaises(Refusal):
            policy.check_web_manifest(self.manifest(), args, self.SIZES, LAYOUT)


class InterruptedSessions(unittest.TestCase):
    LOG = {"complete": False, "plan": {"steps": [
        {"op": "write", "addr": 0x210000, "sha256": "aa"}, {"op": "verify", "addr": 0x210000, "sha256": "aa"}]}}

    def test_a_complete_log_blocks_nothing(self):
        self.assertIsNone(policy.interrupted_write(dict(self.LOG, complete=True)))
        self.assertIsNone(policy.interrupted_write(None))

    def test_an_incomplete_log_lists_its_writes(self):
        self.assertEqual(policy.interrupted_write(self.LOG), [self.LOG["plan"]["steps"][0]])

    def test_a_verify_of_the_same_offset_and_hash_clears_it(self):
        self.assertTrue(policy.verify_clears(self.LOG, {"steps": [{"op": "verify", "addr": 0x210000, "sha256": "aa"}]}))

    def test_a_verify_of_another_hash_or_offset_does_not(self):
        for step in ({"op": "verify", "addr": 0x210000, "sha256": "bb"},
                     {"op": "verify", "addr": 0x9E0000, "sha256": "aa"},
                     {"op": "write", "addr": 0x210000, "sha256": "aa"}):
            self.assertFalse(policy.verify_clears(self.LOG, {"steps": [step]}))

    def test_strict_json_refuses_duplicate_keys(self):
        with self.assertRaises(Refusal):
            policy.loads_strict('{"a": 1, "a": 2}')
        self.assertEqual(policy.loads_strict('{"a": 1}'), {"a": 1})


class FirstAllowedWriteEndToEnd(unittest.TestCase):
    """argv -> policy -> identity -> dump gate -> the exact plan handed to the session runner."""

    def setUp(self):
        self.bench = fake_bench.Bench(mode="rom")
        self.addCleanup(self.bench.cleanup)

    def test_one_allowed_write_produces_exactly_this_plan_and_one_runner_call(self):
        app = self.bench.file("main.bin", b"\x01" * 5000)
        code = self.bench.run(["write-flash", "0x210000", app])
        self.assertEqual(code, 0, self.bench.err.getvalue())
        self.assertEqual(len(self.bench.session.plans), 1)
        sha = hashlib.sha256(b"\x01" * 5000).hexdigest()
        step = {"addr": 0x210000, "file": app, "op": "write", "sha256": sha, "size": 5000, "tier": "allow"}
        self.assertEqual(self.bench.session.plans[0], {
            "version": 1, "action": "write-flash", "chip": "ESP32-S31", "mac": fake_bench.MAC,
            "mode": "rom", "port": self.bench.port, "allow_nvs": False, "reset": "watchdog-reset",
            "steps": [step, dict(step, op="verify")]})
        self.assertEqual(self.bench.spawn.calls, [])

    def test_the_plan_is_valid_json_the_session_can_reload(self):
        app = self.bench.file("main.bin", b"\x01" * 10)
        self.bench.run(["write-flash", "0x210000", app])
        json.dumps(self.bench.session.plans[0])

    def test_a_vibe_mode_write_never_reaches_the_runner(self):
        app = self.bench.file("main.bin", b"\x01" * 10)
        self.assertEqual(self.bench.run(["write-flash", "0x20000", app]), 3)
        self.assertTrue(self.bench.nothing_spawned())

    def test_a_failed_session_is_exit_one(self):
        self.bench.session.returncode = 2
        app = self.bench.file("main.bin", b"\x01" * 10)
        self.assertEqual(self.bench.run(["write-flash", "0x210000", app]), 1)


if __name__ == "__main__":
    unittest.main()
