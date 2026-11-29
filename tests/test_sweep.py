import unittest
from datetime import datetime
from unittest import mock

import fixtures  # noqa: F401  (puts the repo on sys.path)
from nizam import home, sweep

SUNDAY_0650 = datetime(2026, 11, 29, 6, 50).timestamp()


def session(sid, bucket="inbox", live=True, starred=False, status="idle", age=3600.0, **extra):
    return {"id": sid, "bucket": bucket, "live": live, "starred": starred, "runtime_status": status if live else None,
            "pid": 100 + len(sid) if live else None, "closable": live, "last_activity": SUNDAY_0650 - age, "agent_name": "Backend",
            "area": None, "title": f"title {sid}", "label": "Turn finished", "ago": "1h", "detail": "",
            "done": {"at": 1, "by": "user"} if bucket == "done" else None, "remind_due": False, "remind_sweep": False,
            **extra}


class FakeBoard:
    def __init__(self, sessions, prefs=None):
        self.sessions = sessions
        self.persist = mock.Mock(data={"prefs": {"sweep": True, **(prefs or {})}})
        self.persist.set_sweep.side_effect = lambda rec: self.persist.data.__setitem__("sweep", rec)

    def snapshot(self, max_age=2.0):
        return {"sessions": self.sessions, "prefs": self.persist.data["prefs"]}

    def invalidate(self):
        pass


def verdict(sid, pending=True, breaks="no", reason="", by=""):
    return {"id": sid, "pending": pending, "breaks_today": breaks, "reason": reason, "by": by}


class Due(unittest.TestCase):
    def test_runs_once_on_a_sweep_day_between_its_time_and_the_return(self):
        on = {"sweep": True}
        self.assertTrue(sweep.due(on, None, SUNDAY_0650))
        self.assertFalse(sweep.due(on, {"day": "2026-11-29"}, SUNDAY_0650))
        self.assertTrue(sweep.due(on, {"day": "2026-11-28"}, SUNDAY_0650))
        self.assertFalse(sweep.due(on, None, datetime(2026, 11, 29, 6, 40).timestamp()))
        self.assertTrue(sweep.due(on, None, datetime(2026, 11, 29, 10, 30).timestamp()), "a Mac that slept late")
        self.assertFalse(sweep.due(on, None, datetime(2026, 11, 29, 11, 0).timestamp()))

    def test_not_on_friday_and_not_when_off(self):
        self.assertFalse(sweep.due({"sweep": True}, None, datetime(2026, 11, 27, 7, 0).timestamp()))
        self.assertFalse(sweep.due({}, None, SUNDAY_0650))


class Plan(unittest.TestCase):
    def test_each_rule(self):
        sessions = [session("star", starred=True), session("busy", bucket="working", status="busy"),
                    session("later", bucket="later"), session("done", bucket="done"),
                    session("fin"), session("today"), session("wait"), session("unsure")]
        p = sweep.plan(sessions, {"fin": verdict("fin", pending=False),
                                  "today": verdict("today", breaks="yes", reason="Sara blocked"),
                                  "wait": verdict("wait"), "unsure": verdict("unsure", breaks="unclear")}, 3, SUNDAY_0650)
        self.assertEqual(p["kept"], [{"id": "star", "reason": "Starred"}, {"id": "today", "reason": "Sara blocked"}])
        self.assertEqual(p["parked"], ["wait", "unsure"])
        self.assertEqual(p["closed"], ["done", "fin"])

    def test_no_verdict_leaves_it_alone(self):
        p = sweep.plan([session("a")], {}, 3, SUNDAY_0650)
        self.assertEqual((p["skipped"], p["parked"], p["closed"]), (["a"], [], []))
        self.assertIn("1 left as they were", sweep.line({**p, "kept": []}, "11:00"))

    def test_a_done_session_in_a_window_nizam_cannot_close_is_not_counted(self):
        self.assertEqual(sweep.plan([session("d", bucket="done", closable=False)], {}, 3, SUNDAY_0650)["closed"], [])

    def test_more_than_the_cap_keeps_the_earliest_deadlines_and_parks_the_rest(self):
        ids = ["late", "none", "early", "mid"]
        p = sweep.plan([session(i) for i in ids],
                       {"late": verdict("late", breaks="yes", by="16:00"), "none": verdict("none", breaks="yes"),
                        "early": verdict("early", breaks="yes", by="09:30"), "mid": verdict("mid", breaks="yes", by="12:00")}, 3, SUNDAY_0650)
        self.assertEqual([k["id"] for k in p["kept"]], ["early", "mid", "late"])
        self.assertEqual(p["parked"], ["none"])

    def test_starred_do_not_count_toward_the_cap(self):
        p = sweep.plan([session("s", starred=True), session("a")], {"a": verdict("a", breaks="yes")}, 1, SUNDAY_0650)
        self.assertEqual([k["id"] for k in p["kept"]], ["s", "a"])

    def test_never_touches_what_you_were_just_in_what_is_blocked_mid_turn_or_a_reminder_you_set(self):
        all_pending_false = {i: verdict(i, pending=False) for i in ("recent", "blocked", "mine", "swept", "star")}
        p = sweep.plan([session("recent", age=600), session("blocked", bucket="needs"),
                        session("mine", bucket="needs", remind_due=True),
                        session("swept", bucket="needs", remind_due=True, remind_sweep=True),
                        session("star", starred=True, bucket="working", status="busy")],
                       all_pending_false, 3, SUNDAY_0650)
        self.assertEqual((p["kept"], p["parked"], p["closed"], p["skipped"]), ([], [], ["swept"], []))

    def test_a_second_sweep_the_same_day_adds_to_the_first(self):
        old = {"day": "d", "at": 1, "kept": [{"id": "a", "reason": "r"}], "parked": ["b", "c"], "closed": ["x"],
               "skipped": []}
        new = {"day": "d", "at": 2, "back_at": 9, "kept": [], "parked": ["a"], "closed": ["b"], "skipped": []}
        m = sweep.merge(old, new)
        self.assertEqual((m["at"], m["kept"], m["parked"], m["closed"]), (1, [], ["a", "c"], ["b", "x"]))
        self.assertIs(sweep.merge({**old, "day": "yesterday"}, new), new)

    def test_the_board_line(self):
        rec = {"kept": [{"id": "a", "reason": "Sara blocked"}, {"id": "b", "reason": "Deck due 13:00"}],
               "parked": list("cdefghi"), "closed": list("jklm")}
        self.assertEqual(sweep.line(rec, "11:00"),
                         "Kept 2 (Sara blocked; Deck due 13:00) · parked 7 until 11:00 · closed 4.")


class Run(unittest.TestCase):
    def setUp(self):
        self.closed: list[int] = []
        self.asked: list[str] = []
        self.systems: list[str] = []
        self.close_ok = True
        self.verdicts = [verdict("fin", pending=False), verdict("wait"), verdict("gone"),
                         verdict("today", breaks="yes", reason="Meeting at 10")]
        provider = mock.Mock()
        provider.conversation_tail.return_value = "CLAUDE:\nDone."
        for p in (mock.patch.object(sweep.terminal, "closable", return_value=True),
                  mock.patch.object(sweep.terminal, "close_session", side_effect=self.close),
                  mock.patch.object(sweep.time, "sleep"),
                  mock.patch.object(sweep.time, "time", return_value=SUNDAY_0650 + 120),
                  mock.patch.object(sweep.providers, "get", return_value=provider),
                  mock.patch.object(sweep, "_ask", side_effect=self.ask)):
            p.start()
            self.addCleanup(p.stop)

    def ask(self, system, schema, text, model):
        self.asked.append(text)
        self.systems.append(system)
        return {"verdicts": self.verdicts}

    def close(self, pid):
        self.closed.append(pid)
        return self.close_ok

    def test_acts_on_the_plan_and_records_it(self):
        b = FakeBoard([session("star", starred=True), session("fin"), session("wait"), session("today"),
                       session("gone", bucket="closed", live=False), session("dead", bucket="inbox", live=False)])
        rec = sweep.Sweep(b).run(SUNDAY_0650)
        back = datetime(2026, 11, 29, 11, 0).timestamp()
        self.assertEqual(rec["line"], "Kept 2 (Starred; Meeting at 10) · parked 1 until 11:00 · closed 1.")
        b.persist.remind.assert_called_once_with("wait", back, close=True, by="sweep")
        self.assertNotIn("gone", "".join(self.asked), "a session whose window exited is not swept")
        self.assertEqual(self.closed, [session("fin")["pid"]])
        b.persist.mark_done.assert_called_once_with("fin", by="sweep")
        self.assertEqual(b.persist.data["sweep"]["day"], "2026-11-29")
        self.assertNotIn("line", b.persist.data["sweep"])
        self.assertNotIn("star", "".join(self.asked), "starred sessions are not judged")
        self.assertIn("It is Sunday 29 November 2026, 06:50", self.systems[0])
        self.assertIn("before 11:00", self.systems[0])

    def test_dry_run_changes_nothing(self):
        b = FakeBoard([session("fin"), session("wait")])
        rec = sweep.Sweep(b).run(SUNDAY_0650, dry=True)
        self.assertEqual(rec["closed"], ["fin"])
        b.persist.remind.assert_not_called()
        b.persist.mark_done.assert_not_called()
        self.assertEqual(self.closed, [])
        self.assertNotIn("sweep", b.persist.data)

    def test_a_session_that_moved_on_while_it_was_judged_is_left_alone(self):
        b = FakeBoard([session("fin"), session("wait")])
        sw = sweep.Sweep(b)
        fresh = [session("fin", age=0), session("wait", pid=999)]
        with mock.patch.object(sw, "_snapshot", side_effect=[[*b.sessions], fresh]):
            rec = sw.run(SUNDAY_0650)
        self.assertEqual((rec["closed"], rec["parked"], sorted(rec["skipped"])), ([], [], ["fin", "wait"]))
        self.assertEqual(self.closed, [])
        b.persist.mark_done.assert_not_called()
        b.persist.remind.assert_not_called()

    def test_a_window_that_would_not_close_is_not_marked_done(self):
        self.close_ok = False
        b = FakeBoard([session("fin")])
        rec = sweep.Sweep(b).run(SUNDAY_0650)
        self.assertEqual((rec["closed"], rec["skipped"]), ([], ["fin"]))
        b.persist.mark_done.assert_not_called()

    def test_no_verdict_at_all_changes_nothing_and_does_not_use_up_the_day(self):
        self.verdicts = []
        b = FakeBoard([session("fin"), session("wait")])
        sw = sweep.Sweep(b)
        self.assertIn("no verdict", sw.run(SUNDAY_0650)["error"])
        b.persist.remind.assert_not_called()
        self.assertNotIn("sweep", b.persist.data)
        self.assertTrue(sweep.due(b.persist.data["prefs"], sw.last(), SUNDAY_0650 + 700))

    def test_parks_nothing_once_the_return_time_has_passed_while_judging(self):
        b = FakeBoard([session("wait")])
        with mock.patch.object(sweep.time, "time", return_value=datetime(2026, 11, 29, 11, 1).timestamp()):
            rec = sweep.Sweep(b).run(SUNDAY_0650)
        self.assertEqual((rec["parked"], rec["skipped"]), ([], ["wait"]))
        b.persist.remind.assert_not_called()

    def test_refuses_after_the_return_time(self):
        late = datetime(2026, 11, 29, 11, 5).timestamp()
        self.assertIn("past 11:00", sweep.Sweep(FakeBoard([session("a")])).run(late)["error"])
        self.assertNotIn("error", sweep.Sweep(FakeBoard([session("a", age=7200)])).run(late, dry=True))
        self.assertIn("It is Sunday 29 November 2026, 06:45", self.systems[0], "previewed as of this morning")


class HomeLine(unittest.TestCase):
    def snap(self, sessions, rec):
        return {"sessions": sessions, "sweep": rec, "routines": [], "agents": []}

    def test_kept_sessions_show_their_reason_and_closed_ones_can_be_reopened(self):
        rec = {"day": "2026-11-29", "at": SUNDAY_0650, "back_at": SUNDAY_0650 + 3600,
               "kept": [{"id": "k", "reason": "Sara blocked"}], "parked": [], "closed": ["c"]}
        snap = self.snap([session("k"), session("c", bucket="done", live=False)], rec)
        h = home.build(snap, {}, [], SUNDAY_0650 + 60)
        self.assertEqual(h["sweep"]["kept"], {"k": "Sara blocked"})
        self.assertEqual(h["sweep"]["closed"], [{"id": "c", "title": "title c", "done": True}])
        self.assertIn({"id": "k", "kind": "session"}, h["queue"])

    def test_a_kept_session_that_moved_on_loses_its_reason_and_yesterdays_sweep_is_gone(self):
        rec = {"day": "2026-11-29", "at": SUNDAY_0650, "back_at": SUNDAY_0650 + 3600,
               "kept": [{"id": "k", "reason": "Sara blocked"}], "parked": [], "closed": []}
        moved = session("k", age=-60)
        self.assertEqual(home.build(self.snap([moved], rec), {}, [], SUNDAY_0650 + 120)["sweep"]["kept"], {})
        self.assertIsNone(home.build(self.snap([moved], rec), {}, [], SUNDAY_0650 + 86400)["sweep"])


if __name__ == "__main__":
    unittest.main()
