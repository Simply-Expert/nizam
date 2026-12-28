import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nizam import routines as R


class Schedule(unittest.TestCase):
    def test_manual(self):
        self.assertEqual(R.parse_schedule("manual"), [])
        self.assertEqual(R.parse_schedule(""), [])

    def test_daily_many_times(self):
        self.assertEqual(R.parse_schedule("daily 09:30, 16:00"),
                         [{"Hour": 9, "Minute": 30}, {"Hour": 16, "Minute": 0}])

    def test_wrapping_range_and_clauses(self):
        got = R.parse_schedule("sat-thu 09:30, 22:00; fri 09:30")
        self.assertEqual(sorted({iv["Weekday"] for iv in got}), [0, 1, 2, 3, 4, 5, 6])
        self.assertEqual([iv for iv in got if iv["Weekday"] == 5], [{"Weekday": 5, "Hour": 9, "Minute": 30}])
        self.assertEqual(len(got), 13)

    def test_day_list(self):
        self.assertEqual(R.parse_schedule("Mon, Wed 8:05"),
                         [{"Weekday": 1, "Hour": 8, "Minute": 5}, {"Weekday": 3, "Hour": 8, "Minute": 5}])

    def test_monthly_and_hourly(self):
        self.assertEqual(R.parse_schedule("monthly 1, 15 09:00"),
                         [{"Day": 1, "Hour": 9, "Minute": 0}, {"Day": 15, "Hour": 9, "Minute": 0}])
        self.assertEqual(R.parse_schedule("hourly :15"), [{"Minute": 15}])

    def test_hourly_window(self):
        got = R.parse_schedule("hourly :15 08-22")
        self.assertEqual(len(got), 15)
        self.assertEqual((got[0], got[-1]), ({"Hour": 8, "Minute": 15}, {"Hour": 22, "Minute": 15}))
        self.assertEqual([iv["Hour"] for iv in R.parse_schedule("hourly :00 22-01")], [22, 23, 0, 1])
        now = datetime(2026, 9, 18, 23, 0)
        self.assertEqual(R.next_run(R.parse_schedule("hourly :15 08-22"), now), datetime(2026, 9, 19, 8, 15))
        with self.assertRaises(R.ScheduleError):
            R.parse_schedule("hourly :15 08-25")

    def test_rejects(self):
        for bad in ("daily", "funday 09:00", "daily 25:00", "09:00", "monthly 40 09:00", "0 9 * * *"):
            with self.assertRaises(R.ScheduleError, msg=bad):
                R.parse_schedule(bad)

    def test_next_run(self):
        now = datetime(2026, 9, 18, 10, 0)          # a Friday
        self.assertEqual(R.next_run(R.parse_schedule("daily 09:30, 16:00"), now), datetime(2026, 9, 18, 16, 0))
        self.assertEqual(R.next_run(R.parse_schedule("sat 08:00"), now), datetime(2026, 9, 19, 8, 0))
        self.assertEqual(R.next_run(R.parse_schedule("fri 09:30"), now), datetime(2026, 9, 25, 9, 30))
        self.assertEqual(R.next_run(R.parse_schedule("monthly 1 09:00"), now), datetime(2026, 10, 1, 9, 0))
        self.assertEqual(R.next_run(R.parse_schedule("hourly :15"), now), datetime(2026, 9, 18, 10, 15))


class Outcome(unittest.TestCase):
    def test_marker(self):
        self.assertEqual(R.parse_outcome("Did it.\nOUTCOME: COMPLETE"), ("complete", "", "Did it."))
        self.assertEqual(R.parse_outcome("x\n**OUTCOME: INCOMPLETE - Jira is down**")[:2], ("incomplete", "Jira is down"))
        self.assertEqual(R.parse_outcome("Shall I proceed?")[0], None)
        self.assertEqual(R.parse_outcome("Inbox read.\nOUTCOME: NO_CHANGE"), ("no_change", "", "Inbox read."))
        self.assertEqual(R.parse_outcome("OUTCOME: Needs attention - Acme invoice 40 days late")[:2],
                         ("needs_attention", "Acme invoice 40 days late"))
        for line in ("**OUTCOME: NEEDS_ATTENTION** - PR *foo* is red", "OUTCOME: NEEDS_ATTENTION - **PR foo** is red",
                     "`OUTCOME: NEEDS_ATTENTION - PR foo is red`"):
            self.assertEqual(R.parse_outcome("Checked the builds.\n" + line), ("needs_attention", "PR foo is red", "Checked the builds."))
        self.assertEqual(R.parse_outcome("OUTCOME: NEEDS_ATTENTION - `glab mr note` is denied")[1], "`glab mr note` is denied")
        self.assertEqual(R.parse_outcome("**OUTCOME: COMPLETE** **OUTCOME: INCOMPLETE - z**")[:2], ("incomplete", "z"))

    def test_status(self):
        self.assertEqual(R.decide_status(True, -15, False, None), "timed_out")
        self.assertEqual(R.decide_status(False, 1, False, "complete"), "errored")
        self.assertEqual(R.decide_status(False, 0, True, "complete"), "errored")
        self.assertEqual(R.decide_status(False, 0, False, None), "incomplete")
        self.assertEqual(R.decide_status(False, 0, False, "complete"), "completed")
        self.assertEqual(R.decide_status(False, 0, False, "no_change"), "no_change")
        self.assertEqual(R.decide_status(False, 0, False, "needs_attention"), "needs_attention")
        self.assertEqual(R.decide_status(False, 1, False, "needs_attention"), "errored")

    def test_a_long_summary_keeps_its_reason(self):
        text = R.outcome_summary("needs_attention", "Acme wants a refund", "x" * 3000 + " the end")
        clipped = R.clip_summary(text)
        self.assertEqual((len(clipped), R.headline({"summary": clipped})), (1500, "Acme wants a refund"))
        self.assertTrue(clipped.endswith(" the end"))
        self.assertEqual(R.clip_summary("y" * 2000), "y" * 1500)

    def test_attention_waits_for_dismiss(self):
        root = Path(tempfile.mkdtemp())
        (root / "CLAUDE.md").write_text("agent")
        (root / "routines").mkdir()
        (root / "routines" / "inbox.md").write_text("---\nschedule: hourly :00\n---\nTriage the inbox.\n")
        runs = root / "runs.jsonl"
        with mock.patch.object(R, "RUNS_FILE", runs), mock.patch.object(R, "ROUTINES_DIR", root), \
                mock.patch.object(R, "installed", lambda: {}):
            agent = R.agents_mod.load_agent(root)
            rid = R.for_agent_root(agent)[0].id
            row = lambda acks={}: R.board_rows(agent, acks)[0]
            R.record({"run_id": f"20261021-090000-{rid}", "routine": rid, "status": "needs_attention",
                      "summary": "Acme invoice 40 days late\n\nDetails."})
            R.record({"run_id": f"20261021-100000-{rid}", "routine": rid, "status": "no_change", "summary": "Nothing."})
            r = row()
            self.assertEqual((r["status"], r["failing"], r["attention"]["summary"].splitlines()[0]),
                             ("no_change", False, "Acme invoice 40 days late"))
            self.assertIsNone(row({rid: f"20261021-100000-{rid}"})["attention"])
            before = runs.read_text()
            R.record({"run_id": f"20261021-103000-{rid}", "routine": rid, "status": "no_change", "clears": True})
            self.assertIsNone(row()["attention"])
            R.record({"run_id": f"20261021-104000-{rid}", "routine": rid, "status": "needs_attention", "summary": "Again"})
            self.assertEqual(row()["attention"]["summary"], "Again")
            runs.write_text(before)
            R.record({"run_id": f"20261021-110000-{rid}", "routine": rid, "status": "errored", "summary": "boom"})
            r = row({rid: f"20261021-100000-{rid}"})
            self.assertEqual((r["failing"], r["attention"]), (True, None))

    def test_the_same_finding_again_is_one_finding(self):
        root = Path(tempfile.mkdtemp())
        (root / "CLAUDE.md").write_text("agent")
        (root / "routines").mkdir()
        (root / "routines" / "review.md").write_text("---\nschedule: hourly :43\n---\nReview open merge requests.\n")
        with mock.patch.object(R, "RUNS_FILE", root / "runs.jsonl"), mock.patch.object(R, "ROUTINES_DIR", root), \
                mock.patch.object(R, "installed", lambda: {}):
            agent = R.agents_mod.load_agent(root)
            rid = R.for_agent_root(agent)[0].id
            at = lambda hh: f"20261021-{hh}4300-{rid}"

            def run(hh, status, finding=None, summary="Checked the open merge requests."):
                R.record({"run_id": at(hh), "routine": rid, "status": status, "summary": summary,
                          "started": datetime(2026, 10, 21, int(hh), 43).timestamp(),
                          **({} if finding is None else {"finding": finding})})
            found = lambda seen="": R.board_rows(agent, {rid: seen})[0]["attention"]
            run("09", "needs_attention", "The !320 review is not posted")
            run("10", "errored")
            run("11", "needs_attention", "the !320 review  is not posted")
            self.assertEqual((found()["count"], found()["first_run_id"], found()["run_id"]), (2, at("09"), at("11")))
            self.assertEqual(R.repeats(found()), " (2 runs, first Wed 21 Oct 09:43)")
            # Dismissed on the finding itself: the same line again stays dismissed, another line does not.
            run("12", "needs_attention", "The !320 review is not posted")
            self.assertIsNone(found(at("11")))
            self.assertEqual(R.standing_finding(rid), "The !320 review is not posted")
            run("13", "needs_attention", "The !321 review is not posted")
            self.assertEqual((found(at("11"))["count"], found(at("11"))["run_id"]), (1, at("13")))
            self.assertEqual(R.repeats(found(at("11"))), "")
            # Dismissed on a failure in between, the finding was never the thing dismissed, so it shows again.
            run("14", "errored")
            run("15", "needs_attention", "The !321 review is not posted")
            self.assertEqual((found(at("14"))["count"], found(at("14"))["run_id"]), (2, at("15")))
            # A run that came back without it ends the finding; the same line later is news.
            run("16", "no_change")
            self.assertEqual(R.standing_finding(rid), "")
            run("17", "needs_attention", "The !321 review is not posted")
            self.assertEqual((found(at("15"))["count"], found(at("15"))["first_run_id"]), (1, at("17")))
            # Runs that gave no reason share a first summary line, and are never taken for each other.
            run("18", "needs_attention")
            run("19", "needs_attention", "")
            self.assertEqual((found(at("18"))["count"], found(at("18"))["run_id"]), (1, at("19")))
            self.assertEqual(R.standing_finding(rid), "")
            # A run opened, dismissed with that, and resumed to a new verdict: the next run's same verdict shows.
            R.record({"run_id": at("19"), "status": "needs_attention", "finding": "Pipeline is red", "resumed": 1.0})
            run("20", "needs_attention", "Pipeline is red")
            self.assertEqual((found(at("19"))["count"], found(at("19"))["run_id"]), (2, at("20")))

    def test_resumed_session_settles_the_run(self):
        runs = Path(tempfile.mkdtemp()) / "runs.jsonl"
        with mock.patch.object(R, "RUNS_FILE", runs), mock.patch.object(R, "ROUTINES_DIR", runs.parent):
            R.record({"run_id": "a", "routine": "g", "status": "incomplete", "summary": "timeout", "ended": 100.0})
            run = R.runs_index()["last"]["g"]
            R.settle_resumed(run, "OUTCOME: INCOMPLETE - still down", 90.0)
            R.settle_resumed(run, "All clear now.", 200.0)
            self.assertEqual(R.runs_index()["last"]["g"]["summary"], "timeout")
            R.settle_resumed(run, "OUTCOME: COMPLETE\n\nAll clear now.", 200.0)
            run = R.runs_index()["last"]["g"]
            self.assertEqual((run["status"], run["summary"]), ("completed", "All clear now."))
            R.settle_resumed(run, "OUTCOME: COMPLETE\n\nAll clear now.", 200.0)
            self.assertEqual(len(runs.read_text().splitlines()), 2)


class Definition(unittest.TestCase):
    def _write(self, text, folder="routines"):
        root = Path(tempfile.mkdtemp())
        (root / "CLAUDE.md").write_text("agent")
        (root / folder).mkdir()
        f = root / folder / "daily.md"
        f.write_text(text)
        return root, R.load(f)

    def test_load(self):
        root, r = self._write("---\nschedule: daily 09:30\ntimeout: 20m\nmodel: sonnet\n"
                              "allowed_tools: Read, Bash(git log, -n 5), mcp__slack__*\n---\nDo the thing.\n")
        self.assertIsNone(r.error)
        self.assertEqual((r.name, r.timeout, r.prompt, r.agent_root), ("daily", 1200, "Do the thing.", root.resolve()))
        self.assertEqual(R.split_list(r.meta["allowed_tools"]), ["Read", "Bash(git log, -n 5)", "mcp__slack__*"])
        self.assertTrue(r.scheduled)
        self.assertEqual(R.install_state(r, {}), "not installed")
        self.assertEqual(R.install_state(r, {str(r.path): {"intervals": [{"Minute": 30, "Hour": 9}]}}), "scheduled")
        self.assertEqual(R.install_state(r, {str(r.path): {"intervals": [{"Minute": 0, "Hour": 9}]}}), "out of date")

    def test_env_file(self):
        root, r = self._write("---\nenv_file: .env.local\n---\nx")
        self.assertIn("env_file", r.error)
        (root / ".env.local").write_text("# keys\nexport A=1\nB=\"two words\"\nC=3 # note\nbad line\n")
        self.assertEqual(R.read_env_file(root / ".env.local"), {"A": "1", "B": "two words", "C": "3"})

    def test_script_routine(self):
        _, r = self._write("---\nschedule: monthly 6 09:07\ncommand: node scripts/collect.mjs --month last\n---\n")
        self.assertEqual((r.error, r.command, r.prompt), (None, "node scripts/collect.mjs --month last", ""))
        self.assertTrue(r.scheduled)

    def test_no_header_is_manual(self):
        _, r = self._write("Just a prompt.")
        self.assertEqual((r.error, r.intervals, R.install_state(r, {})), (None, [], "manual"))

    def test_errors(self):
        self.assertIn("needs times", self._write("---\nschedule: daily\n---\nx")[1].error)
        self.assertIn("empty", self._write("---\nschedule: manual\n---\n")[1].error)
        self.assertIn("routines/", self._write("x", folder="notes")[1].error)
        _, off = self._write("---\nschedule: daily 09:00\nenabled: false\n---\nx")
        self.assertEqual(R.install_state(off, {}), "disabled")


if __name__ == "__main__":
    unittest.main()
