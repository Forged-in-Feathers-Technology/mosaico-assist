#!/usr/bin/env python3
"""Host test for components/ma_memprobe/ma_memprobe.c (FND-05).

The real source is compiled with the host C compiler against stand-in IDF headers
(tools/ci/memprobe_host/stubs) and driven by tools/ci/memprobe_host/harness.c. Its log is
read back with parse_mem.py, so the line the firmware prints and the line the parser reads
are tested against each other. This does not run on the board: it does not show the
numbers the board will report, only that the code asks the right questions, prints the
agreed line, never allocates, and replays once.
"""
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
import parse_mem as pm  # noqa: E402

SOURCE = ROOT / "components" / "ma_memprobe" / "ma_memprobe.c"
INCLUDE = ROOT / "components" / "ma_memprobe" / "include"
HOST = HERE / "memprobe_host"

# What the stub heap answers for the real capability values (see stubs/esp_heap_caps.h).
DMA, SPIRAM, INTERNAL = 1 << 3, 1 << 10, 1 << 11
EXPECT = {
    "int_free": 1000000 + INTERNAL,
    "int_largest": 2000000 + INTERNAL,
    "dma_free": 1000000 + (DMA | INTERNAL),
    "dma_largest": 2000000 + (DMA | INTERNAL),
    "psram_free": 1000000 + SPIRAM,
}


def compile_harness(source, out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
           "-I", str(HOST / "stubs"), "-I", str(INCLUDE), str(source), str(HOST / "harness.c"),
           "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


def run_harness(binary, scenario):
    done = subprocess.run([str(binary), scenario], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    info = dict(kv.split("=") for kv in " ".join(done.stderr.split("\n")).split() if "=" in kv)
    return done.stdout, {k: int(v) for k, v in info.items()}


class HostProbeCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "memprobe_host"
        compile_harness(SOURCE, cls.binary)
        cls.early_log, cls.early_info = run_harness(cls.binary, "early")
        cls.late_log, cls.late_info = run_harness(cls.binary, "late")
        cls.early = pm.parse(cls.early_log)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_mark_is_one_line_the_parser_reads(self):
        rows = self.early["rows"]
        self.assertEqual(len(rows), 58)
        self.assertEqual([r["seq"] for r in rows], list(range(58)))
        self.assertEqual(self.early["missing_seq"], [])
        times = [r["t_us"] for r in rows]
        self.assertEqual(times, sorted(times))

    def test_each_number_comes_from_the_right_capabilities(self):
        for row in self.early["rows"]:
            for name, value in EXPECT.items():
                self.assertEqual(row[name], value, "seq %d %s" % (row["seq"], name))

    def test_dma_largest_block_names_dma_and_internal(self):
        # 2000000 + (DMA | INTERNAL): the answer to the combined question, not to either half
        self.assertEqual(self.early["rows"][0]["dma_largest"], 2000000 + 0x808)
        self.assertNotEqual(EXPECT["dma_largest"], 2000000 + DMA)
        self.assertNotEqual(EXPECT["dma_largest"], 2000000 + INTERNAL)

    def test_labels(self):
        labels = [r["label"] for r in self.early["rows"][:8]]
        self.assertEqual(labels, ["boot", "unnamed", "unnamed", "board.pre", "board.pre",
                                  "we_ird_label_", "x" * 31, "a_MAMEM_seq_9"])

    def test_forged_line_cannot_be_planted_through_a_label(self):
        for text in self.early_log.splitlines():
            self.assertEqual(text.count("MAMEM seq="), 1, text)

    def test_adjacent_marks_with_one_label_are_two_rows(self):
        rows = self.early["rows"]
        self.assertEqual((rows[3]["label"], rows[4]["label"]), ("board.pre", "board.pre"))
        self.assertEqual((rows[3]["seq"], rows[4]["seq"]), (3, 4))
        self.assertEqual(rows[3]["t_us"], rows[4]["t_us"])   # equal times keep their order

    def test_replay_prints_the_last_48_once_and_they_are_identical(self):
        lines = [l for l in self.early_log.splitlines() if "MAMEM seq=" in l]
        self.assertEqual(len(lines), 58 + 48)
        payload = [l[l.index("MAMEM"):] for l in lines]
        self.assertEqual(payload[58:], payload[10:58])
        self.assertEqual(self.early["duplicates"], 48)

    def test_replay_is_armed_once_and_waits_for_10_seconds_after_boot(self):
        self.assertEqual(self.early_info["timer_creates"], 1)
        self.assertEqual(self.early_info["starts"], 1)
        self.assertEqual(self.early_info["delay_us"], 7000000)       # asked for at 3 s

    def test_replay_after_10_seconds_is_not_delayed_further(self):
        self.assertEqual(self.late_info["delay_us"], 1000)
        self.assertEqual(len(pm.parse(self.late_log)["rows"]), 58)

    def test_critical_section_is_balanced(self):
        self.assertEqual(self.early_info["critical_depth"], 0)
        self.assertEqual(self.early_info["critical_depth_after"], 0)

    def test_no_dynamic_allocation_in_the_source(self):
        text = SOURCE.read_text(encoding="utf-8")
        for word in ("malloc", "calloc", "realloc", "heap_caps_malloc", "heap_caps_calloc",
                     "strdup", "asprintf"):
            self.assertIsNone(re.search(r"\b%s\b" % word, text), word)

    def test_source_names_the_combined_capability_in_the_largest_block_call(self):
        text = SOURCE.read_text(encoding="utf-8")
        self.assertRegex(
            text, r"heap_caps_get_largest_free_block\(\s*MALLOC_CAP_DMA\s*\|\s*MALLOC_CAP_INTERNAL\s*\)")

    def test_format_string_has_the_fields_in_the_parsers_order(self):
        text = SOURCE.read_text(encoding="utf-8")
        start = text.index("static void print_record")
        body = text[start:text.index("}", start)]
        self.assertEqual(re.findall(r"(\w+)=%", body), list(pm.FIELDS))
        self.assertEqual(len(re.findall(r'"MAMEM seq=', body)), 1)


class MutationCases(unittest.TestCase):
    """The checks above must be able to fail: each case damages a copy of the source and
    expects the host test to notice. A test that cannot fail proves nothing."""

    def mutate(self, old, new):
        text = SOURCE.read_text(encoding="utf-8")
        self.assertIn(old, text)
        return text.replace(old, new, 1)

    def verdict(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "ma_memprobe.c"
            src.write_text(text, encoding="utf-8")
            binary = Path(tmp) / "bin"
            compile_harness(src, binary)
            log, info = run_harness(binary, "early")
            try:
                rows = pm.parse(log)
            except pm.ParseError:
                return "parse error"
            if len(rows["rows"]) != 58 or rows["duplicates"] != 48:
                return "rows %d duplicates %d" % (len(rows["rows"]), rows["duplicates"])
            for row in rows["rows"]:
                for name, value in EXPECT.items():
                    if row[name] != value:
                        return "%s %d" % (name, row[name])
            if info["timer_creates"] != 1 or info["delay_us"] != 7000000:
                return "timer %r" % info
            return "same"

    def test_unmutated_source_is_the_reference(self):
        self.assertEqual(self.verdict(SOURCE.read_text(encoding="utf-8")), "same")

    def test_dma_largest_without_internal_is_noticed(self):
        out = self.verdict(self.mutate(
            "heap_caps_get_largest_free_block(MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL)",
            "heap_caps_get_largest_free_block(MALLOC_CAP_DMA)"))
        self.assertTrue(out.startswith("dma_largest"), out)

    def test_dma_free_without_internal_is_noticed(self):
        out = self.verdict(self.mutate(
            "heap_caps_get_free_size(MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL)",
            "heap_caps_get_free_size(MALLOC_CAP_DMA)"))
        self.assertTrue(out.startswith("dma_free"), out)

    def test_swapped_fields_are_noticed(self):
        out = self.verdict(self.mutate('" int_largest=%" PRIu32 " dma_free=%" PRIu32 " dma_largest=%" PRIu32',
                                       '" dma_free=%" PRIu32 " int_largest=%" PRIu32 " dma_largest=%" PRIu32'))
        self.assertEqual(out, "parse error")

    def test_replay_of_fewer_records_is_noticed(self):
        out = self.verdict(self.mutate("end - MA_MEM_RING_SIZE : 0", "end - 40 : 0"))
        self.assertTrue(out.startswith("rows"), out)

    def test_replay_armed_twice_is_noticed(self):
        out = self.verdict(self.mutate("s_replay_armed = true;", "s_replay_armed = false;"))
        self.assertNotEqual(out, "same")

    def test_unsanitised_label_is_noticed(self):
        out = self.verdict(self.mutate("dst[n] = ok ? c : '_';", "dst[n] = (ok || !ok) ? c : '_';"))
        self.assertEqual(out, "parse error")


if __name__ == "__main__":
    unittest.main()
