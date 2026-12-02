#!/usr/bin/env python3
"""Host test for components/ma_screen (UI-04, UI-05, HA-04, HA-05, PRES-01).

The three pure policy modules (screen arbiter, sleep stages, agent screen spec validator) are
compiled with the host C compiler, with ma_face_model.c for the sanitizer the device passes to the
validator and the locked cJSON (tools/ci/ma_host/cjson, host tests only), and driven through
tools/ci/ma_screen_host/harness.c on a fake clock. No board, no LVGL.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
COMP = ROOT / "components" / "ma_screen"
FACE = ROOT / "components" / "ma_face"
CJSON = HERE / "ma_host" / "cjson"
HARNESS = HERE / "ma_screen_host" / "harness.c"
SOURCES = [COMP / "ma_screen_arbiter.c", COMP / "ma_screen_power.c", COMP / "ma_screen_spec.c",
           FACE / "ma_face_model.c"]

FACE_L, SCREEN_L, ANNOUNCE_L, RING_L, VOICE_L = 0, 1, 2, 3, 4
DOT_ONLY = "dot_only"  # MA_PWR_DOT_ONLY as the harness prints it


def compile_harness(out):
    cc = shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise AssertionError("no C compiler (gcc or cc) on PATH: this test cannot run")
    tmp = Path(out).parent
    cjson_obj = tmp / "cJSON.o"
    # cJSON is third-party code kept byte for byte: it is built without the strict flags.
    done = subprocess.run([cc, "-std=gnu11", "-O1", "-w", "-I", str(CJSON), "-c", str(CJSON / "cJSON.c"),
                           "-o", str(cjson_obj)], capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("cJSON compile failed:\n%s%s" % (done.stdout, done.stderr))
    cmd = [cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wformat=2", "-Wshadow",
           "-I", str(CJSON), "-I", str(COMP / "include"), "-I", str(FACE / "include"),
           *map(str, SOURCES), str(HARNESS), str(cjson_obj), "-lm", "-o", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError("compile failed:\n%s%s" % (done.stdout, done.stderr))


class HostCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.binary = Path(cls.tmp.name) / "ma_screen_host"
        compile_harness(cls.binary)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_bin(self, *args, stdin=""):
        done = subprocess.run([str(self.binary), *map(str, args)], input=stdin.encode(), capture_output=True,
                              timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode("utf-8")

    # ---- arbiter ----
    def arb(self, *script):
        """Run a script of arbiter commands. Returns one step per command:
        {"cmd", "verdict", "seq", "acts": [(KIND, detail...)], "level", "shown"}. Every step is
        checked against the one-owner invariant (the assumption-delta decision)."""
        out = self.run_bin("arb", stdin="\n".join(script) + "\n").splitlines()
        steps, cur = [], {"acts": [], "verdict": None, "seq": None}
        for line in out:
            f = line.split()
            if f[0] == "VERDICT":
                cur["verdict"], cur["seq"] = f[1], int(f[3])
            elif f[0] == "ACT":
                kv = dict(x.split("=") for x in f[2:])
                kind = f[1]
                if kind in ("HIDE_SCREEN",):
                    cur["acts"].append((kind, kv["hide"]))
                elif kind in ("START_ITEM", "STOP_ITEM", "DROPPED"):
                    cur["acts"].append((kind, kv["item"], int(kv["id"])))
                elif kind == "STOP_RINGING":
                    cur["acts"].append((kind, int(kv["id"])))
                elif kind in ("SHOW_SCREEN", "BOX_START"):
                    cur["acts"].append((kind, int(kv["box"])))
                else:
                    cur["acts"].append((kind,))
                cur.setdefault("raw", []).append((kind, kv))
            elif f[0] == "LEVEL":
                cur["level"], cur["shown"] = int(f[1]), int(f[3])
                cur["cmd"] = script[len(steps)]
                steps.append(cur)
                cur = {"acts": [], "verdict": None, "seq": None}
        self.assertEqual(len(steps), len(script), out)
        self.check_invariant(steps)
        return steps

    def check_invariant(self, steps):
        hidden, live = set(), set()
        for s in steps:
            lv, shown = s["level"], s["shown"]
            self.assertIn(lv, (FACE_L, SCREEN_L, ANNOUNCE_L, RING_L, VOICE_L), s)
            if lv == SCREEN_L:
                self.assertEqual(shown, 1, s)
            if lv in (FACE_L, ANNOUNCE_L, RING_L):
                self.assertEqual(shown, 0, s)
            for kind, kv in s.get("raw", []):
                seq = int(kv.get("seq", 0))
                if kind == "HIDE_SCREEN":
                    self.assertIn(seq, live, "hide of a screen that was not showing: %s" % (s,))
                    live.discard(seq)
                    hidden.add(seq)
                if kind == "SHOW_SCREEN":
                    self.assertNotIn(seq, hidden, "a hidden screen came back: %s" % (s,))
                    live.add(seq)
            self.assertEqual(shown, 1 if live else 0, s)

    # ---- power ----
    def pwr(self, *script):
        out = self.run_bin("pwr", stdin="\n".join(script) + "\n").splitlines()
        self.assertEqual(len(out), len(script), out)
        rows = []
        for line in out:
            f = line.split()
            rows.append({"stage": f[1], "changed": int(f[3]), "consumed": int(f[5]), "invalid": int(f[7])})
        return rows

    # ---- spec ----
    def spec(self, doc):
        text = doc if isinstance(doc, str) else json.dumps(doc, ensure_ascii=False)
        path = Path(self.tmp.name) / "spec.json"
        path.write_text(text, encoding="utf-8")
        out = self.run_bin("spec", path).rstrip("\n")
        if out.startswith("ERR "):
            return None, out[4:]
        self.assertTrue(out.startswith("OK "), out)
        return json.loads(out[3:]), None


class Tracer(HostCase):
    def test_list_spec_is_validated(self):
        sp, err = self.spec({"kind": "list", "title": "Groceries",
                             "items": [{"label": "Milk", "value": "2"}, {"label": "Eggs"}]})
        self.assertIsNone(err)
        self.assertEqual((sp["kind"], sp["n_items"], sp["flags"]), ("list", 2, 0))
        self.assertEqual(sp["items"], [["Milk", "2"], ["Eggs", ""]])
        self.assertEqual(sp["title"], "Groceries")

    def test_screen_wakes_from_dim_then_a_press_reclaims_it(self):
        rows = self.pwr("init 0 120000 600000", "tick 120000", "wake 130000")
        self.assertEqual([r["stage"] for r in rows], ["active", "dim", "active"])
        self.assertEqual([r["changed"] for r in rows], [0, 1, 1])
        s = self.arb("screen 130000 0 0", "press 140000", "voice 140010 1 7", "voice 150000 0 7")
        self.assertEqual(s[0]["verdict"], "SHOWN")
        self.assertEqual(s[0]["acts"], [("SHOW_SCREEN", 60000), ("BOX_START", 60000)])
        self.assertEqual(s[0]["level"], SCREEN_L)
        self.assertEqual(s[1]["acts"], [("HIDE_SCREEN", "dismissed"), ("START_TURN",)])
        self.assertEqual(s[2]["level"], VOICE_L)
        self.assertEqual(s[3]["level"], FACE_L)
        self.assertEqual(s[3]["acts"], [])



def item(kind, id_):
    return (kind, id_)


class Arbiter(HostCase):
    def test_a_ring_during_voice_waits_and_an_announcement_during_the_ring_waits(self):
        s = self.arb("voice 0 1 7", "enq 10 ring 5", "voice 20 0 7", "enq 30 announce 9", "done 40 ring 5",
                     "done 50 announce 9")
        self.assertEqual(s[1]["acts"], [])
        self.assertEqual(s[1]["level"], VOICE_L)
        self.assertEqual(s[2]["acts"], [("START_ITEM", "ring", 5)])
        self.assertEqual(s[2]["level"], RING_L)
        self.assertEqual(s[3]["acts"], [])
        self.assertEqual(s[3]["level"], RING_L)
        self.assertEqual(s[4]["acts"], [("START_ITEM", "announce", 9)])
        self.assertEqual(s[4]["level"], ANNOUNCE_L)
        self.assertEqual(s[5]["level"], FACE_L)

    def test_the_ring_starts_before_an_older_announcement(self):
        s = self.arb("voice 0 1 7", "enq 10 announce 9", "enq 20 ring 5", "voice 30 0 7", "done 40 ring 5")
        self.assertEqual(s[3]["acts"], [("START_ITEM", "ring", 5)])
        self.assertEqual(s[4]["acts"], [("START_ITEM", "announce", 9)])

    def test_first_come_first_served_within_a_level(self):
        s = self.arb("voice 0 1 7", "enq 10 announce 1", "enq 20 question 2", "voice 30 0 7", "done 40 announce 1")
        self.assertEqual(s[3]["acts"], [("START_ITEM", "announce", 1)])
        self.assertEqual(s[4]["acts"], [("START_ITEM", "question", 2)])

    def test_a_fifth_waiting_item_drops_the_oldest(self):
        s = self.arb("voice 0 1 7", *["enq %d announce %d" % (10 * i, i) for i in range(1, 6)], "voice 100 0 7",
                     "done 110 announce 2", "done 120 announce 3", "done 130 announce 4", "done 140 announce 5")
        self.assertEqual([x["acts"] for x in s[1:5]], [[], [], [], []])
        self.assertEqual(s[5]["acts"], [("DROPPED", "announce", 1)])
        self.assertEqual(s[6]["acts"], [("START_ITEM", "announce", 2)])
        self.assertEqual([x["acts"] for x in s[7:10]],
                         [[("START_ITEM", "announce", n)] for n in (3, 4, 5)])
        self.assertEqual(s[10]["level"], FACE_L)

    def test_a_shown_screen_is_preempted_by_an_announcement_and_never_returns(self):
        s = self.arb("screen 0 0 0", "enq 10 announce 9", "done 20 announce 9", "tick 30", "tick 70000")
        self.assertEqual(s[1]["acts"], [("HIDE_SCREEN", "preempted"), ("START_ITEM", "announce", 9)])
        self.assertEqual(s[2]["acts"], [])
        self.assertEqual(s[2]["level"], FACE_L)
        self.assertEqual(s[4]["acts"], [])

    def test_drop_hides_a_shown_screen_as_preempted_and_it_never_returns(self):
        s = self.arb("screen 0 0 0", "drop 10", "tick 70000", "drop 20")
        self.assertEqual((s[1]["acts"], s[1]["level"], s[1]["shown"]), ([("HIDE_SCREEN", "preempted")], FACE_L, 0))
        self.assertEqual((s[2]["acts"], s[3]["acts"]), ([], []))

    def test_drop_does_nothing_without_a_screen_during_a_held_request_or_at_ring_level(self):
        s = self.arb("drop 0", "voice 10 1 7", "screen 20 7 0", "drop 30", "play 40 7 start", "enq 50 ring 3",
                     "drop 60", "voice 70 0 7", "drop 80")
        self.assertEqual((s[0]["acts"], s[0]["level"]), ([], FACE_L))
        # the held request stays held through the drop and shows when the turn's answer starts
        self.assertEqual((s[3]["acts"], s[3]["level"], s[3]["shown"]), ([], VOICE_L, 0))
        self.assertEqual(s[4]["acts"], [("SHOW_SCREEN", 60000)])
        self.assertEqual((s[6]["acts"], s[6]["level"], s[6]["shown"]), ([], VOICE_L, 1))
        self.assertEqual(s[7]["acts"], [("HIDE_SCREEN", "preempted"), ("START_ITEM", "ring", 3)])
        self.assertEqual((s[8]["acts"], s[8]["level"], s[8]["shown"]), ([], RING_L, 0))

    def test_a_ring_that_preempted_a_screen_leaves_nothing_for_drop(self):
        s = self.arb("screen 0 0 0", "enq 10 ring 3", "drop 20")
        self.assertEqual(s[1]["acts"], [("HIDE_SCREEN", "preempted"), ("START_ITEM", "ring", 3)])
        self.assertEqual((s[2]["acts"], s[2]["level"]), ([], RING_L))

    def test_a_shown_screen_is_preempted_by_a_ring_and_by_a_voice_turn(self):
        s = self.arb("screen 0 0 0", "enq 10 ring 3", "done 20 ring 3", "screen 30 0 0", "voice 40 1 8")
        self.assertEqual(s[1]["acts"], [("HIDE_SCREEN", "preempted"), ("START_ITEM", "ring", 3)])
        self.assertEqual(s[4]["acts"], [("HIDE_SCREEN", "preempted")])
        self.assertEqual(s[4]["level"], VOICE_L)
        self.assertEqual(s[4]["shown"], 0)

    def test_a_screen_request_without_an_owning_turn_is_busy_above_the_screen_level(self):
        s = self.arb("enq 0 ring 1", "screen 10 0 0", "done 20 ring 1", "enq 30 announce 2", "screen 40 0 0",
                     "done 50 announce 2", "enq 60 question 3", "screen 70 0 0", "done 80 question 3",
                     "voice 90 1 7", "screen 100 0 0", "screen 110 9 0")
        for i in (1, 4, 7, 10, 11):
            self.assertEqual((s[i]["verdict"], s[i]["acts"]), ("BUSY", []), i)
        self.assertEqual(s[1]["level"], RING_L)
        self.assertEqual(s[10]["level"], VOICE_L)

    def test_a_turn_owned_screen_is_held_shown_at_playback_and_boxed_after_it(self):
        s = self.arb("voice 0 1 7", "screen 10 7 0", "play 20 7 start", "play 30 7 done", "tick 60029",
                     "tick 60030", "tick 60031", "voice 70000 0 7")
        self.assertEqual((s[1]["verdict"], s[1]["acts"], s[1]["level"], s[1]["shown"]), ("HELD", [], VOICE_L, 0))
        self.assertEqual((s[2]["acts"], s[2]["level"], s[2]["shown"]), ([("SHOW_SCREEN", 60000)], VOICE_L, 1))
        self.assertEqual(s[3]["acts"], [("BOX_START", 60000)])
        self.assertEqual(s[4]["acts"], [])
        self.assertEqual(s[5]["acts"], [("HIDE_SCREEN", "expired")])
        self.assertEqual(s[6]["acts"], [])
        self.assertEqual(s[7]["acts"], [])

    def test_a_turn_owned_screen_stays_up_after_its_turn_ends(self):
        s = self.arb("voice 0 1 7", "screen 10 7 20", "play 20 7 start", "play 30 7 done", "voice 40 0 7",
                     "tick 20029", "tick 20030")
        self.assertEqual((s[4]["acts"], s[4]["level"]), ([], SCREEN_L))
        self.assertEqual(s[6]["acts"], [("HIDE_SCREEN", "expired")])

    def test_a_turn_owned_screen_without_playback_shows_at_the_end_of_the_turn(self):
        s = self.arb("voice 0 1 7", "screen 10 7 30", "voice 20 0 7", "tick 30019", "tick 30020")
        self.assertEqual(s[1]["acts"], [])
        self.assertEqual(s[2]["acts"], [("SHOW_SCREEN", 30000), ("BOX_START", 30000)])
        self.assertEqual(s[2]["level"], SCREEN_L)
        self.assertEqual(s[3]["acts"], [])
        self.assertEqual(s[4]["acts"], [("HIDE_SCREEN", "expired")])

    def test_a_turn_owned_screen_waits_behind_a_queued_item_and_never_shows(self):
        s = self.arb("voice 0 1 7", "screen 10 7 0", "enq 20 announce 9", "voice 30 0 7", "done 40 announce 9",
                     "tick 100000")
        self.assertEqual(s[3]["acts"], [("START_ITEM", "announce", 9)])
        self.assertEqual(s[4]["acts"], [])
        self.assertEqual(s[4]["level"], FACE_L)

    def test_a_press_or_tap_during_the_playback_of_the_owning_turn_cancels_speech_and_closes_the_screen(self):
        for gesture in ("press", "tap"):
            s = self.arb("voice 0 1 7", "screen 10 7 0", "play 20 7 start", "%s 30" % gesture, "tick 100000")
            self.assertEqual(s[3]["acts"], [("PASS_TO_VOICE",), ("HIDE_SCREEN", "dismissed")], gesture)
            self.assertEqual(s[4]["acts"], [])

    def test_a_press_before_the_owned_screen_shows_drops_it(self):
        s = self.arb("voice 0 1 7", "screen 10 7 0", "press 20", "play 30 7 start", "voice 40 0 7")
        self.assertEqual(s[2]["acts"], [("PASS_TO_VOICE",)])
        self.assertEqual(s[3]["acts"], [])
        self.assertEqual(s[4]["acts"], [])

    def test_a_second_request_replaces_the_screen_and_restarts_the_box(self):
        s = self.arb("screen 0 0 0", "screen 10 0 0", "tick 60000", "tick 60010")
        self.assertNotEqual(s[0]["seq"], s[1]["seq"])
        self.assertEqual(s[1]["acts"], [("HIDE_SCREEN", "replaced"), ("SHOW_SCREEN", 60000), ("BOX_START", 60000)])
        self.assertEqual(s[2]["acts"], [])
        self.assertEqual(s[3]["acts"], [("HIDE_SCREEN", "expired")])

    def test_the_time_box_is_clamped(self):
        s = self.arb("screen 0 0 0", "screen 1 0 5", "screen 2 0 900", "screen 3 0 10", "screen 4 0 300",
                     "screen 5 0 12")
        shows = [x["acts"][0] if x["acts"][0][0] == "SHOW_SCREEN" else x["acts"][1] for x in s]
        self.assertEqual(shows, [("SHOW_SCREEN", ms) for ms in (60000, 10000, 300000, 10000, 300000, 12000)])

    def test_expiry_is_emitted_once(self):
        s = self.arb("screen 0 0 10", "tick 9999", "tick 10000", "tick 10001", "tick 20000")
        self.assertEqual([x["acts"] for x in s[1:]], [[], [("HIDE_SCREEN", "expired")], [], []])

    def test_input_matrix_ring(self):
        s = self.arb("enq 0 ring 5", "press 10", "tap 20")
        self.assertEqual(s[1]["acts"], [("STOP_RINGING", 5)])
        self.assertEqual(s[2]["acts"], [("STOP_RINGING", 5)])
        self.assertEqual(s[2]["level"], RING_L)

    def test_input_matrix_announcement_and_question(self):
        for kind in ("announce", "question"):
            s = self.arb("enq 0 %s 6" % kind, "press 10", "tap 20")
            self.assertEqual(s[1]["acts"], [("STOP_ITEM", kind, 6)], kind)
            self.assertEqual(s[2]["acts"], [("STOP_ITEM", kind, 6)], kind)

    def test_input_matrix_voice_and_face(self):
        s = self.arb("voice 0 1 7", "press 10", "tap 20", "voice 30 0 7", "press 40", "tap 50")
        self.assertEqual(s[1]["acts"], [("PASS_TO_VOICE",)])
        self.assertEqual(s[2]["acts"], [("PASS_TO_VOICE",)])
        self.assertEqual(s[4]["acts"], [("START_TURN",)])
        self.assertEqual(s[5]["acts"], [("PASS_TO_VOICE",)])

    def test_input_matrix_agent_screen(self):
        s = self.arb("screen 0 0 0", "tap 10", "screen 20 0 0", "press 30")
        self.assertEqual(s[1]["acts"], [("HIDE_SCREEN", "dismissed")])
        self.assertEqual(s[3]["acts"], [("HIDE_SCREEN", "dismissed"), ("START_TURN",)])

    def test_a_ring_and_an_announcement_never_start_a_turn(self):
        s = self.arb("enq 0 ring 1", "press 5", "tap 6", "done 7 ring 1", "enq 8 announce 2", "press 9", "tap 10")
        for step in s:
            self.assertNotIn(("START_TURN",), step["acts"])
            self.assertNotIn(("PASS_TO_VOICE",), step["acts"])

    def test_cancel_of_a_waiting_item_is_silent_and_of_the_playing_one_starts_the_next(self):
        s = self.arb("enq 0 announce 1", "enq 10 announce 2", "enq 20 ring 3", "cancel 30 announce 2",
                     "cancel 40 announce 1", "done 50 ring 3")
        self.assertEqual(s[3]["acts"], [])
        self.assertEqual(s[4]["acts"], [("STOP_ITEM", "announce", 1), ("START_ITEM", "ring", 3)])
        self.assertEqual(s[5]["acts"], [])
        self.assertEqual(s[5]["level"], FACE_L)

    def test_a_question_hands_over_to_its_turn_without_starting_a_waiting_item(self):
        s = self.arb("enq 0 question 3", "enq 10 ring 4", "voice 20 1 8", "voice 30 0 8", "done 40 ring 4")
        self.assertEqual(s[0]["acts"], [("START_ITEM", "question", 3)])
        self.assertEqual(s[2]["acts"], [])
        self.assertEqual(s[2]["level"], VOICE_L)
        self.assertEqual(s[3]["acts"], [("START_ITEM", "ring", 4)])
        self.assertEqual(s[4]["level"], FACE_L)

    def test_invariant_one_owner(self):
        import random
        rnd = random.Random(4)
        script, t = [], 0
        for n in range(900):
            if n % 45 == 44:  # a clean-up block so every level is reached again and again
                for tid in (1, 2, 3):
                    script.append("voice %d 0 %d" % (t, tid))
                for item_ in ("ring", "announce", "question"):
                    for i in range(1, 8):
                        script.append("done %d %s %d" % (t, item_, i))
                t += 400000
                script.append("tick %d" % t)
                continue
            t += rnd.choice([1, 10, 500, 20000, 70000])
            k = rnd.randrange(12)
            tid = rnd.choice([1, 2, 3])
            item_ = rnd.choice(["ring", "announce", "question"])
            if k == 0:
                script.append("voice %d 1 %d" % (t, tid))
            elif k == 1:
                script.append("voice %d 0 %d" % (t, tid))
            elif k == 2:
                script.append("play %d %d %s" % (t, tid, rnd.choice(["start", "done"])))
            elif k in (3, 4):
                script.append("enq %d %s %d" % (t, item_, rnd.randrange(1, 8)))
            elif k == 5:
                script.append("done %d %s %d" % (t, item_, rnd.randrange(1, 8)))
            elif k == 6:
                script.append("cancel %d %s %d" % (t, item_, rnd.randrange(1, 8)))
            elif k in (7, 8):
                script.append("screen %d %d %d" % (t, rnd.choice([0, 1, 2, 3]), rnd.choice([0, 5, 30, 900])))
            elif k == 9:
                script.append("press %d" % t)
            elif k == 10:
                script.append("tap %d" % t)
            else:
                script.append("tick %d" % t)
        steps = self.arb(*script)
        self.assertEqual(len(steps), len(script))
        self.assertEqual({x["level"] for x in steps}, {FACE_L, SCREEN_L, ANNOUNCE_L, RING_L, VOICE_L},
                         "the script must reach every level for the invariant to mean something")



class SpecValidator(HostCase):
    def test_text_over_the_cap_is_cut_with_dots_and_flagged(self):
        sp, _ = self.spec({"kind": "text", "text": "a" * 300})
        self.assertEqual(len(sp["text"]), 280)
        self.assertTrue(sp["text"].endswith("a...") and sp["text"][:277] == "a" * 277)
        self.assertEqual(sp["flags"], 1)

    def test_text_at_the_cap_is_kept_whole(self):
        sp, _ = self.spec({"kind": "text", "text": "b" * 280})
        self.assertEqual((sp["text"], sp["flags"]), ("b" * 280, 0))

    def test_the_cap_counts_the_sanitized_characters(self):
        # U+2026 becomes three characters: 94 of them make 282 and go over the cap of 280.
        sp, _ = self.spec({"kind": "text", "text": "\u2026" * 94})
        self.assertEqual((len(sp["text"]), sp["flags"]), (280, 1))
        sp, _ = self.spec({"kind": "text", "text": "\u2026" * 93})
        self.assertEqual((len(sp["text"]), sp["flags"]), (279, 0))
        self.assertEqual(sp["text"], "..." * 93)

    def test_title_and_footer_caps(self):
        sp, _ = self.spec({"kind": "text", "text": "x", "title": "t" * 40, "footer": "f" * 40})
        self.assertEqual((len(sp["title"]), len(sp["footer"]), sp["flags"]), (28, 34, 1))

    def test_list_keeps_six_items_and_cuts_labels(self):
        sp, _ = self.spec({"kind": "list", "items": [{"label": "L%d" % i} for i in range(8)]})
        self.assertEqual((sp["n_items"], sp["flags"]), (6, 1))
        sp, _ = self.spec({"kind": "list", "items": [{"label": "l" * 25, "value": "v" * 12}]})
        self.assertEqual(sp["items"], [["l" * 17 + "...", "v" * 5 + "..."]])
        self.assertEqual(sp["flags"], 1)

    def test_an_empty_list_is_accepted(self):
        sp, _ = self.spec({"kind": "list", "items": []})
        self.assertEqual((sp["kind"], sp["n_items"], sp["flags"]), ("list", 0, 0))
        sp, _ = self.spec({"kind": "list"})
        self.assertEqual(sp["n_items"], 0)

    def test_number_with_range_without_range_and_without_a_value(self):
        sp, _ = self.spec({"kind": "number", "value": 21.5, "unit": "C", "label": "Kitchen", "min": 0, "max": 40})
        self.assertEqual((sp["has_value"], sp["value"], sp["has_range"], sp["min"], sp["max"]), (1, 21.5, 1, 0, 40))
        self.assertEqual((sp["unit"], sp["label"]), ("C", "Kitchen"))
        sp, _ = self.spec({"kind": "number", "value": 21.5})
        self.assertEqual((sp["has_value"], sp["has_range"]), (1, 0))
        sp, _ = self.spec({"kind": "number", "value": "warm", "min": 0, "max": 40})
        self.assertEqual(sp["has_value"], 0)
        sp, _ = self.spec({"kind": "number"})
        self.assertEqual(sp["has_value"], 0)
        sp, _ = self.spec({"kind": "number", "value": 5, "min": 10, "max": 10})
        self.assertEqual(sp["has_range"], 0)

    def test_number_unit_and_label_caps(self):
        sp, _ = self.spec({"kind": "number", "value": 1, "unit": "u" * 9, "label": "l" * 40})
        self.assertEqual((len(sp["unit"]), len(sp["label"]), sp["flags"]), (6, 28, 1))

    def test_chart_points(self):
        sp, _ = self.spec({"kind": "chart", "points": [1], "label": "Power"})
        self.assertEqual((sp["kind"], sp["n_points"], sp["label"]), ("chart", 1, "Power"))
        sp, _ = self.spec({"kind": "chart", "points": list(range(30))})
        self.assertEqual((sp["n_points"], sp["flags"], sp["points"][23]), (24, 1, 23))
        sp, err = self.spec({"kind": "chart", "points": [1, "two", 3]})
        self.assertEqual((sp, err), (None, "points must be numbers"))
        sp, _ = self.spec({"kind": "chart", "points": [1, 2, 3.5]})
        self.assertEqual(sp["points"], [1, 2, 3.5])

    def test_homie_caption_is_cut(self):
        sp, _ = self.spec({"kind": "homie", "caption": "c" * 90})
        self.assertEqual((len(sp["caption"]), sp["flags"]), (84, 1))
        sp, _ = self.spec({"kind": "homie", "caption": "Hello"})
        self.assertEqual(sp["caption"], "Hello")

    def test_seconds_is_resolved_to_the_box(self):
        got = [self.spec({"kind": "text", "text": "x", "seconds": v})[0]["seconds"] for v in (0, 5, 10, 90, 900)]
        self.assertEqual(got, [60, 10, 10, 90, 300])
        self.assertEqual(self.spec({"kind": "text", "text": "x"})[0]["seconds"], 60)

    def test_rejected_specs_give_a_short_error_and_no_spec(self):
        cases = [
            ({"kind": "image", "text": "x"}, "unknown kind"),
            ({"kind": "html", "text": "x"}, "unknown kind"),
            ({"text": "x"}, "kind is required"),
            ({"kind": "text", "text": ""}, "text is empty"),
            ({"kind": "text", "text": "   "}, "text is empty"),
            ({"kind": "text"}, "text is empty"),
            ({"kind": "text", "text": 5}, "text must be text"),
            ({"kind": "text", "text": "x", "color": "red"}, "unknown field"),
            ({"kind": "list", "items": "milk"}, "items must be a list"),
            ({"kind": "list", "items": ["milk"]}, "each item needs a label"),
            ({"kind": "text", "text": "x", "seconds": "soon"}, "seconds must be a number"),
            ("[1, 2]", "the spec must be an object"),
            ("{not json", "the spec is not valid JSON"),
            ("", "the spec is not valid JSON"),
        ]
        for doc, want in cases:
            sp, err = self.spec(doc)
            self.assertEqual((sp, err), (None, want), doc)
            self.assertLessEqual(len(err), 60)

    def test_a_style_key_is_rejected_whatever_it_is_called(self):
        for key in ("color", "colour", "font", "x", "y", "width", "height", "size", "style", "position"):
            sp, err = self.spec({"kind": "text", "text": "x", key: 1})
            self.assertEqual((sp, err), (None, "unknown field"), key)

    def test_the_spec_struct_has_no_style_field(self):
        header = (COMP / "include" / "ma_screen_spec.h").read_text()
        body = header[header.index("typedef struct {\n    ma_scr_kind_t kind;"):header.index("} ma_screen_spec_t;")]
        for word in ("color", "colour", "font", "width", "height", "pos", "style", "size"):
            self.assertNotIn(word, body.lower())

    def test_number_formatting(self):
        cases = {"21.5": "21.5", "22.0": "22", "22": "22", "1234.56": "1234.6", "-3.25": "-3.3", "3.25": "3.3",
                 "0": "0", "-0.04": "0", "21.96": "22", "0.5": "0.5", "-7": "-7", "1000000": "1000000"}
        for v, want in cases.items():
            self.assertEqual(self.run_bin("num", v).strip(), want, v)

    def test_axis_labels_are_at_most_five_characters(self):
        cases = {"12345.6": "12346", "21.5": "21.5", "1234.56": "1235", "123456": "123k", "-12345.6": "-12k",
                 "99999.6": "100k", "2500000": "2.5M", "3000000": "3M", "12345678": "12M", "-0.2": "-0.2", "1e12": "1T"}
        for v, want in cases.items():
            got = self.run_bin("axis", v).strip()
            self.assertLessEqual(len(got), 5, v)
            self.assertEqual(got, want, v)
        for v in ("12345.6", "-99999.5", "-123456789", "9e14", "0.04", "-1234.56", "99999", "-9999.9"):
            self.assertLessEqual(len(self.run_bin("axis", v).strip()), 5, v)

    def test_no_style_word_in_the_validator_source(self):
        src = (COMP / "ma_screen_spec.c").read_text()
        import re
        self.assertEqual(re.findall(r'"(?:color|colour|font|x|y|width|height)"', src), [])
        self.assertNotIn("%g", src)


class SleepStages(HostCase):
    def test_dim_never_goes_straight_to_off(self):
        r = self.pwr("init 0 0 600000", "tick 599999", "tick 600000", "tick 900000")
        self.assertEqual([x["stage"] for x in r], ["active", "active", "off", "off"])

    def test_off_never_leaves_dim(self):
        r = self.pwr("init 0 120000 0", "tick 119999", "tick 120000", "tick 99999999")
        self.assertEqual([x["stage"] for x in r], ["active", "active", "dim", "dim"])

    def test_dim_then_off_at_their_moments(self):
        r = self.pwr("init 0 120000 600000", "tick 119999", "tick 120000", "tick 599999", "tick 600000")
        self.assertEqual([x["stage"] for x in r], ["active", "active", "dim", "dim", "off"])

    def test_off_at_or_before_dim_is_treated_as_never_and_counted(self):
        r = self.pwr("init 0 120000 120000", "tick 120000", "tick 9999999", "cfg 9999999 300000 100000",
                     "tick 99999999")
        self.assertEqual([x["stage"] for x in r], ["active", "dim", "dim", "dim", "dim"])
        self.assertEqual([x["invalid"] for x in r], [1, 1, 1, 2, 2])

    def test_a_hold_keeps_the_screen_active_and_the_count_restarts_at_the_release(self):
        r = self.pwr("init 0 120000 600000", "hold 1000 1", "tick 400000", "tick 601000", "hold 601000 0",
                     "tick 720999", "tick 721000")
        self.assertEqual([x["stage"] for x in r], ["active", "active", "active", "active", "active", "active", "dim"])

    def test_a_hold_wakes_a_sleeping_screen(self):
        r = self.pwr("init 0 120000 600000", "tick 120000", "hold 130000 1")
        self.assertEqual((r[1]["stage"], r[2]["stage"], r[2]["changed"]), ("dim", "active", 1))

    def test_the_count_starts_at_the_later_of_activity_and_presence_clear(self):
        r = self.pwr("init 0 120000 600000", "activity 100000", "clear 300000", "tick 419999", "tick 420000")
        self.assertEqual([x["stage"] for x in r], ["active", "active", "active", "active", "dim"])
        r = self.pwr("init 0 120000 600000", "clear 50000", "activity 100000", "tick 219999", "tick 220000")
        self.assertEqual([x["stage"] for x in r][-2:], ["active", "dim"])

    def test_a_presence_clear_never_wakes_the_panel(self):
        r = self.pwr("init 0 120000 600000", "tick 120000", "clear 130000")
        self.assertEqual((r[2]["stage"], r[2]["changed"]), ("dim", 0))

    def test_camera_open_at_the_off_moment_gives_dot_only(self):
        r = self.pwr("init 0 120000 600000", "cam 1000 1", "tick 600000", "cam 700000 0", "cam 800000 1")
        self.assertEqual([x["stage"] for x in r], ["active", "active", DOT_ONLY, "off", DOT_ONLY])
        self.assertEqual([x["changed"] for x in r], [0, 0, 1, 1, 1])

    def test_camera_events_before_the_off_moment_change_nothing(self):
        r = self.pwr("init 0 120000 600000", "tick 120000", "cam 130000 1", "cam 140000 0")
        self.assertEqual([x["stage"] for x in r], ["active", "dim", "dim", "dim"])

    def test_tick_keeps_the_stage_in_step_with_the_camera(self):
        r = self.pwr("init 0 0 600000", "tick 600000", "cam 610000 1", "tick 620000", "cam 630000 0", "tick 640000")
        self.assertEqual([x["stage"] for x in r], ["active", "off", DOT_ONLY, DOT_ONLY, "off", "off"])

    def test_the_first_touch_while_asleep_only_wakes_and_is_consumed(self):
        r = self.pwr("init 0 120000 600000", "tick 120000", "touch 130000",
                     "tick 600000", "tick 730000", "touch 740000",
                     "cam 750000 1", "tick 1340000", "touch 1350000")
        self.assertEqual((r[1]["stage"], r[2]["stage"], r[2]["consumed"]), ("dim", "active", 1))
        self.assertEqual((r[4]["stage"], r[5]["stage"], r[5]["consumed"]), ("off", "active", 1))
        self.assertEqual((r[7]["stage"], r[8]["stage"], r[8]["consumed"]), (DOT_ONLY, "active", 1))

    def test_a_touch_while_active_is_not_consumed(self):
        r = self.pwr("init 0 120000 600000", "touch 1000")
        self.assertEqual((r[1]["stage"], r[1]["consumed"], r[1]["changed"]), ("active", 0, 0))

    def test_a_press_while_asleep_wakes_and_is_not_consumed(self):
        r = self.pwr("init 0 120000 600000", "tick 600000", "press 610000")
        self.assertEqual((r[1]["stage"], r[2]["stage"], r[2]["consumed"]), ("off", "active", 0))

    def test_a_presence_or_ha_wake_while_active_changes_nothing(self):
        r = self.pwr("init 0 120000 600000", "wake 100000", "tick 119999", "tick 120000")
        self.assertEqual([x["stage"] for x in r], ["active", "active", "active", "dim"])
        self.assertEqual([x["changed"] for x in r], [0, 0, 0, 1])

    def test_a_wake_from_sleep_counts_from_the_wake(self):
        r = self.pwr("init 0 120000 600000", "tick 120000", "wake 200000", "tick 319999", "tick 320000")
        self.assertEqual([x["stage"] for x in r], ["active", "dim", "active", "active", "dim"])

    def test_the_clock_wraps(self):
        r = self.pwr("init 4294967000 120000 600000", "tick 4294967295", "tick 119703", "tick 119704")
        self.assertEqual([x["stage"] for x in r], ["active", "active", "active", "dim"])


if __name__ == "__main__":
    unittest.main()
