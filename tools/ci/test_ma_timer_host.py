#!/usr/bin/env python3
"""Host test for components/ma_timer/ma_timer_core.c (HA-04, D-05..D-08, T-04-06).

The pure timer core is compiled with the host C compiler (strict flags) and driven by
tools/ci/ma_timer_host/harness.c, one command per line, on a fake clock. Every command takes the
fake now_ms as its first argument. The IDF hub glue (plan 04-14) needs the board and is not here.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
HARNESS = HERE / "ma_timer_host" / "harness.c"
COMP = ROOT / "components" / "ma_timer"


class TimerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_timer_host"
        cc = shutil.which("gcc") or shutil.which("cc")
        if cc is None:
            raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
        cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
               "-I", str(COMP / "include"), str(COMP / "ma_timer_core.c"), str(HARNESS), "-o", str(cls.binary)]
        done = subprocess.run(cmd, capture_output=True, text=True)
        if done.returncode != 0:
            raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_script(self, script):
        """Run the script; return one list of output lines per script line."""
        lines = [l.strip() for l in script.strip().splitlines() if l.strip()]
        done = subprocess.run([str(self.binary)], input="\n".join(lines) + "\n", capture_output=True,
                              text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = done.stdout.splitlines()
        per_line, pos = [], 0
        for l in lines:
            if l.split()[0] in ("view", "counters"):
                per_line.append([out[pos]])
                pos += 1
            else:
                acts = []
                while out[pos] != "OK":
                    acts.append(out[pos])
                    pos += 1
                pos += 1
                per_line.append(acts)
        self.assertEqual(pos, len(out), "unparsed output: %r" % out[pos:])
        return per_line

    def view(self, line):
        """Parse a VIEW line into (n, ringing, generic, ring_name, [entries])."""
        f = line.split()
        self.assertEqual(f[0], "VIEW")
        kv = dict(x.split("=") for x in f[1:5])
        return int(kv["n"]), int(kv["ringing"]), int(kv["generic"]), kv["ring_name"], f[5:]

    def counters(self, line):
        return {k: int(v) for k, v in (x.split("=") for x in line.split()[1:])}

    # ---- Task 1: one timer, the ring and its 5-minute limit -------------------------------------

    def test_one_timer_counts_down(self):
        r = self.run_script("start 0 t1 300 pasta\nview 1000")
        self.assertEqual(r[0], ["ACT CHANGED"])
        self.assertEqual(self.view(r[1][0]), (1, 0, 0, "-", ["pasta:299:r"]))

    def test_remaining_rounds_up(self):
        r = self.run_script("start 0 t1 10 x\nview 9600\nview 9999\nview 10000")
        self.assertEqual(self.view(r[1][0])[4], ["x:1:r"])
        self.assertEqual(self.view(r[2][0])[4], ["x:1:r"])

    def test_ring_requested_once_then_stops_after_five_minutes(self):
        r = self.run_script("""
            start 0 t1 300 pasta
            tick 299999
            tick 300000
            tick 300100
            view 300100
            ringstart 300200 1
            view 300200
            tick 600199
            tick 600200
            view 600200
        """)
        self.assertEqual(r[1], [])
        self.assertEqual(r[2], ["ACT RING_REQUEST 1"])
        self.assertEqual(r[3], [])
        # D-08: until ring_started the timer is due, remaining 0, and in e[]
        self.assertEqual(self.view(r[4][0]), (1, 0, 0, "-", ["pasta:0:d"]))
        self.assertEqual(r[5], ["ACT CHANGED"])
        self.assertEqual(self.view(r[6][0]), (0, 1, 0, "pasta", []))
        self.assertEqual(r[7], [], "5 minutes counts from ring_started, not from zero")
        self.assertEqual(r[8], ["ACT RING_STOP 1"])
        self.assertEqual(self.view(r[9][0]), (0, 0, 0, "-", []))

    def test_the_limit_counts_from_ring_started(self):
        r = self.run_script("""
            start 0 t1 300 pasta
            tick 300000
            ringstart 301000 1
            tick 600999
            tick 601000
            view 601000
        """)
        self.assertEqual(r[3], [])
        self.assertEqual(r[4], ["ACT RING_STOP 1"])
        self.assertEqual(self.view(r[5][0]), (0, 0, 0, "-", []))

    def test_ringstart_then_stop_silences_once_and_removes_the_timer(self):
        r = self.run_script("""
            start 0 t1 5 pasta
            tick 5000
            ringstart 5100 1
            stop 6000
            stop 6001
            view 6001
        """)
        self.assertEqual(r[3], ["ACT RING_STOP 1", "ACT CHANGED"])
        self.assertEqual(r[4], [])
        self.assertEqual(self.view(r[5][0]), (0, 0, 0, "-", []))

    def test_a_held_ring_never_stops_by_itself(self):
        # D-08: the arbiter holds the ring through a long voice turn; no RING_STOP, timer stays due
        r = self.run_script("start 0 t1 5 pasta\ntick 5000\ntick 900000\nview 900000")
        self.assertEqual(r[1], ["ACT RING_REQUEST 1"])
        self.assertEqual(r[2], [])
        self.assertEqual(self.view(r[3][0]), (1, 0, 0, "-", ["pasta:0:d"]))

    def test_clock_wrap_is_safe(self):
        r = self.run_script("start 4294966296 t1 2 x\nview 4294967000\nview 500\ntick 999\ntick 1000")
        self.assertEqual(self.view(r[1][0])[4], ["x:2:r"])
        self.assertEqual(self.view(r[2][0])[4], ["x:1:r"])
        self.assertEqual(r[3], [])
        self.assertEqual(r[4], ["ACT RING_REQUEST 1"])

    # ---- Task 2: tracking, ties, pause, cancel, HA finish, empty cases --------------------------

    def test_three_soonest_are_tracked_and_the_fourth_that_is_sooner_evicts(self):
        r = self.run_script("""
            start 0 a 600 a
            start 0 b 300 b
            start 0 c 900 c
            start 0 d 120 d
            view 0
            counters
        """)
        n, _, _, _, ent = self.view(r[4][0])
        self.assertEqual((n, ent), (3, ["d:120:r", "b:300:r", "a:600:r"]))
        self.assertEqual(self.counters(r[5][0])["untracked"], 1)
        self.assertIn("ACT CHANGED", r[3])

    def test_a_later_fourth_stays_untracked_and_its_ha_finish_rings_generic(self):
        r = self.run_script("""
            start 0 a 100 a
            start 0 b 200 b
            start 0 c 300 c
            start 0 d 900 d
            counters
            finish 5000 d
            view 5000
            ringstart 5100 1
            view 5100
            finish 5200 d
            counters
        """)
        self.assertEqual(r[3], [], "an untracked newcomer changes nothing")
        self.assertEqual(self.counters(r[4][0])["untracked"], 1)
        self.assertEqual(r[5], ["ACT RING_REQUEST 1"])
        self.assertEqual(self.view(r[6][0])[0], 3)
        self.assertEqual(self.view(r[8][0]), (3, 1, 1, "-", ["a:95:r", "b:195:r", "c:295:r"]))
        self.assertEqual(r[9], [], "a repeated HA finish for the id that already rang is ignored")
        self.assertEqual(self.counters(r[10][0])["dedup"], 1)

    def test_evicted_timer_finish_rings_generic(self):
        r = self.run_script("""
            start 0 a 600 a
            start 0 b 300 b
            start 0 c 900 c
            start 0 d 120 d
            finish 1000 c
            ringstart 1000 1
            view 1000
        """)
        self.assertEqual(r[4], ["ACT RING_REQUEST 1"])
        n, ringing, generic, name, _ = self.view(r[6][0])
        self.assertEqual((ringing, generic, name), (1, 1, "-"))

    def test_edge_adjacency_equal_end(self):
        r = self.run_script("""
            start 1000 a 300 alpha
            start 1000 b 300 beta
            view 1000
            view 200000
            start 1000 c 300 gamma
            view 1000
            counters
        """)
        self.assertEqual(self.view(r[2][0])[4], ["alpha:300:r", "beta:300:r"])
        self.assertEqual(self.view(r[3][0])[4], ["alpha:101:r", "beta:101:r"])
        # a third with the same end is still tracked (3 slots), in start order
        self.assertEqual(self.view(r[5][0])[4], ["alpha:300:r", "beta:300:r", "gamma:300:r"])
        # with three tracked at 100, 200, 300 s, a fourth ending exactly at the latest end stays out
        r = self.run_script("""
            start 0 a 100 a
            start 0 b 200 b
            start 0 c 300 c
            start 0 d 300 d
            view 0
            counters
        """)
        self.assertEqual(r[3], [])
        self.assertEqual(self.view(r[4][0])[4], ["a:100:r", "b:200:r", "c:300:r"])
        self.assertEqual(self.counters(r[5][0])["untracked"], 1)
        # equal ends reached from different start times (end 1000+300000 both)
        r = self.run_script("start 0 a 301 a\nstart 1000 b 300 b\nview 1000")
        self.assertEqual(self.view(r[2][0])[4], ["a:300:r", "b:300:r"])

    def test_edge_ordering_stable(self):
        script = ["start 0 a 600 a", "start 0 b 300 b", "start 0 c 300 c"]
        for k in range(50):
            script.append("tick %d" % (k * 1000))
            script.append("view %d" % (k * 1000))
        r = self.run_script("\n".join(script))
        names = [[e.split(":")[0] for e in self.view(x[0])[4]] for i, x in enumerate(r) if i >= 3 and i % 2 == 0]
        self.assertEqual(len(names), 50)
        self.assertTrue(all(n == ["b", "c", "a"] for n in names), names[:3])
        # repeated view calls at the same instant agree
        r = self.run_script("start 0 a 600 a\nstart 0 b 300 b\n" + "view 7000\n" * 50)
        self.assertEqual(len({x[0] for x in r[2:]}), 1)
        # a pause that keeps the order does not reorder: paused ranks by now plus its frozen remainder
        r = self.run_script("start 0 a 600 a\nstart 0 b 300 b\nupdate 100000 b 0 200\nview 100000\nview 150000")
        self.assertEqual(self.view(r[3][0])[4], ["b:200:p", "a:500:r"])
        self.assertEqual(self.view(r[4][0])[4], ["b:200:p", "a:450:r"])

    def test_edge_empty_inputs(self):
        r = self.run_script("""
            view 0
            update 0 zz 1 10
            cancel 0 zz
            start 0 z 0 x
            view 0
            counters
        """)
        self.assertEqual(self.view(r[0][0]), (0, 0, 0, "-", []))
        self.assertEqual(r[1], [])
        self.assertEqual(r[2], [])
        self.assertEqual(r[3], [])
        self.assertEqual(self.view(r[4][0])[0], 0)
        c = self.counters(r[5][0])
        self.assertEqual((c["unknown"], c["invalid"], c["untracked"]), (2, 1, 0))

    def test_start_of_a_tracked_id_replaces_end_and_name(self):
        r = self.run_script("start 0 a 100 old\nstart 10000 a 500 new\nview 10000\ncounters")
        self.assertEqual(self.view(r[2][0])[4], ["new:500:r"])
        self.assertEqual(self.counters(r[3][0])["untracked"], 0)

    def test_empty_name_is_kept_empty(self):
        r = self.run_script("start 0 a 100 -\nview 0")
        self.assertEqual(self.view(r[1][0])[4], ["-:100:r"])

    def test_long_ids_and_names_are_cut(self):
        long_id = "i" * 150
        r = self.run_script("start 0 %s 100 %s\nview 0\ncancel 0 %s\nview 0" % (long_id, "n" * 150, long_id))
        self.assertEqual(self.view(r[1][0])[4], ["%s:100:r" % ("n" * 47)])
        self.assertEqual(self.view(r[3][0])[0], 0)

    def test_pause_freezes_and_resume_restarts(self):
        r = self.run_script("""
            start 0 a 300 a
            update 100000 a 0 200
            view 100000
            tick 400000
            view 400000
            update 500000 a 1 200
            view 500000
            tick 699999
            tick 700000
        """)
        self.assertEqual(r[1], ["ACT CHANGED"])
        self.assertEqual(self.view(r[2][0])[4], ["a:200:p"])
        self.assertEqual(r[3], [])
        self.assertEqual(self.view(r[4][0])[4], ["a:200:p"])
        self.assertEqual(r[5], ["ACT CHANGED"])
        self.assertEqual(self.view(r[6][0])[4], ["a:200:r"])
        self.assertEqual(r[7], [])
        self.assertEqual(r[8], ["ACT RING_REQUEST 1"])

    def test_ha_finish_makes_a_tracked_timer_due_now_and_a_repeat_is_ignored(self):
        r = self.run_script("""
            start 0 a 300 a
            finish 1000 a
            ringstart 1000 1
            finish 2000 a
            counters
        """)
        self.assertEqual(r[1], ["ACT RING_REQUEST 1"])
        self.assertEqual(r[3], [])
        self.assertEqual(self.counters(r[4][0])["dedup"], 1)

    def test_local_expiry_then_ha_finish_is_deduped_even_after_the_ring_ended(self):
        r = self.run_script("""
            start 0 a 5 a
            tick 5000
            ringstart 5000 1
            stop 6000
            finish 7000 a
            counters
        """)
        self.assertEqual(r[4], [], "a late HA finish for a timer that rang and was stopped must not ring again")
        self.assertEqual(self.counters(r[5][0])["dedup"], 1)

    def test_second_timer_joins_the_ring(self):
        r = self.run_script("""
            start 0 a 10 first
            start 0 b 20 second
            tick 10000
            ringstart 10000 1
            tick 20000
            view 20000
            stop 21000
            view 21000
        """)
        self.assertEqual(r[2], ["ACT RING_REQUEST 1"])
        self.assertEqual(r[4], ["ACT CHANGED"], "joins: a view change, no second RING_REQUEST")
        self.assertEqual(self.view(r[5][0]), (0, 2, 0, "first", []))
        self.assertEqual(r[6], ["ACT RING_STOP 1", "ACT CHANGED"])
        self.assertEqual(self.view(r[7][0]), (0, 0, 0, "-", []))

    def test_timer_due_while_the_request_is_pending_rings_with_the_first(self):
        r = self.run_script("""
            start 0 a 10 first
            start 0 b 20 second
            tick 10000
            tick 20000
            ringstart 20000 1
            view 20000
        """)
        self.assertEqual(r[3], [])
        self.assertEqual(self.view(r[5][0]), (0, 2, 0, "first", []))

    def test_cancel_of_the_only_ringing_timer_stops_the_ring(self):
        r = self.run_script("""
            start 0 a 10 a
            tick 10000
            ringstart 10000 1
            cancel 11000 a
            view 11000
        """)
        self.assertEqual(r[3], ["ACT CHANGED", "ACT RING_STOP 1"])
        self.assertEqual(self.view(r[4][0]), (0, 0, 0, "-", []))

    def test_cancel_of_one_of_two_ringing_keeps_the_ring(self):
        r = self.run_script("""
            start 0 a 10 a
            start 0 b 10 b
            tick 10000
            ringstart 10000 1
            cancel 11000 a
            view 11000
        """)
        self.assertEqual(r[4], ["ACT CHANGED"])
        self.assertEqual(self.view(r[5][0])[1], 1)

    def test_cancel_of_a_due_timer_withdraws_the_unstarted_request(self):
        r = self.run_script("start 0 a 10 a\ntick 10000\ncancel 10500 a\nringstart 10600 1\nview 10600")
        self.assertEqual(r[2], ["ACT CHANGED", "ACT RING_STOP 1"])
        self.assertEqual(r[3], [])
        self.assertEqual(self.view(r[4][0])[1], 0)

    def test_changed_only_on_real_changes_never_on_a_plain_tick(self):
        r = self.run_script("""
            start 0 a 100 a
            tick 1000
            tick 2000
            update 3000 a 0 90
            tick 4000
            update 5000 a 1 90
            tick 6000
            cancel 7000 a
            tick 8000
        """)
        self.assertEqual([r[i] for i in (0, 3, 5, 7)], [["ACT CHANGED"]] * 4)
        self.assertEqual([r[i] for i in (1, 2, 4, 6, 8)], [[]] * 5)
        # eviction
        r = self.run_script("start 0 a 300 a\nstart 0 b 200 b\nstart 0 c 100 c\nstart 0 d 50 d")
        self.assertEqual(r[3], ["ACT CHANGED"])

    def test_a_timer_after_a_finished_ring_gets_a_new_ring_id(self):
        r = self.run_script("""
            start 0 a 5 a
            tick 5000
            ringstart 5000 1
            stop 5500
            start 6000 b 5 b
            tick 11000
        """)
        self.assertEqual(r[5], ["ACT RING_REQUEST 2"])

    def test_ringstart_with_a_wrong_id_is_ignored(self):
        r = self.run_script("start 0 a 5 a\ntick 5000\nringstart 5000 9\nview 5000")
        self.assertEqual(r[2], [])
        self.assertEqual(self.view(r[3][0]), (1, 0, 0, "-", ["a:0:d"]))


if __name__ == "__main__":
    unittest.main()
