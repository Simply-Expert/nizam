import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import fixtures as fx
from nizam import reminders, state

SID = "11111111-1111-4111-8111-111111111111"


class BoardCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp()).resolve()
        self.agent = self.home / "work" / "finance"
        self.agent.mkdir(parents=True)
        (self.agent / "CLAUDE.md").write_text("finance")
        self.cwd = str(self.agent)
        self.now = time.time()
        for p in fx.point_at(self.home):
            p.start()
            self.addCleanup(p.stop)
        self.board = state.Board()

    def chat(self, sid=SID, age=10.0, entries=None, cwd=None):
        cwd = cwd or self.cwd
        at = self.now - age
        entries = entries or [fx.user("Reconcile March", at - 5, cwd), fx.assistant("Done.", at, cwd)]
        return fx.write_transcript(self.home, sid, cwd, entries, mtime=at)

    def live(self, status="idle", age=10.0, sid=SID):
        fx.write_runtime(self.home, sid, self.cwd, os.getpid(), status, updated=self.now - age)

    def event(self, name, age=5.0, sid=SID, **fields):
        fx.append_event(self.home, sid, name, self.now - age, **fields)

    def rows(self):
        return self.board._build(self.now)["sessions"]

    def row(self, sid=SID):
        return next(s for s in self.rows() if s["id"] == sid)

    def state_of(self, sid=SID):
        s = self.row(sid)
        return s["bucket"], s["label"], s["detail"]


class FromHooks(BoardCase):
    def test_permission_prompt(self):
        self.chat(); self.live()
        self.event("UserPromptSubmit", age=8)
        self.event("Notification", notification_type="permission_prompt", message="Claude needs permission to use Bash")
        self.assertEqual(self.state_of(), ("needs", "Permission needed", "Claude needs permission to use Bash"))

    def test_question_until_answered(self):
        self.chat(); self.live("busy")
        self.event("PreToolUse", age=6, tool_name="AskUserQuestion", question="Which ledger?")
        self.assertEqual(self.state_of(), ("needs", "Asking you", "Which ledger?"))
        self.event("PostToolUse", age=3, tool_name="AskUserQuestion")
        self.assertEqual(self.state_of(), ("working", "Working", ""))

    def test_plan_to_review(self):
        self.chat(); self.live()
        self.event("PreToolUse", tool_name="ExitPlanMode")
        self.assertEqual(self.state_of(), ("needs", "Plan to review", ""))

    def test_input_needed_until_result(self):
        for kind in ("elicitation_dialog", "elicitation_url_dialog", "agent_needs_input"):
            with self.subTest(kind):
                self.chat(); self.live()
                self.event("Notification", age=6, notification_type=kind, message="pick one")
                self.assertEqual(self.state_of(), ("needs", "Input needed", "pick one"))
                self.event("ElicitationResult", age=3)
                self.assertEqual(self.state_of(), ("inbox", "Turn finished", ""))

    def test_idle_prompt_is_not_a_need(self):
        self.chat(); self.live()
        self.event("Notification", notification_type="idle_prompt", message="Claude is waiting")
        self.assertEqual(self.state_of(), ("inbox", "Turn finished", ""))

    def test_stop_clears_a_need(self):
        self.chat(); self.live()
        self.event("Notification", age=6, notification_type="permission_prompt", message="m")
        self.event("Stop", age=3)
        self.assertEqual(self.state_of(), ("inbox", "Turn finished", ""))

    def test_a_need_on_a_dead_session_is_closed(self):
        self.chat()
        fx.write_runtime(self.home, SID, self.cwd, fx.dead_pid())
        self.event("Notification", notification_type="permission_prompt", message="m")
        self.assertEqual(self.state_of(), ("closed", "Closed", ""))

    def test_working_inferred_without_a_runtime_file(self):
        self.chat()
        self.event("Stop", age=9)
        self.event("UserPromptSubmit", age=4)
        self.assertEqual(self.state_of(), ("working", "Working", ""))
        self.event("Stop", age=2)
        self.assertEqual(self.state_of(), ("closed", "Closed", ""))

    def test_session_end_stops_inferred_work(self):
        self.chat()
        self.event("UserPromptSubmit", age=4)
        self.event("SessionEnd", age=2)
        self.assertEqual(self.state_of(), ("closed", "Closed", ""))

    def test_session_start_counts_as_working(self):
        self.chat()
        self.event("SessionStart", age=2, source="resume")
        self.assertEqual(self.state_of(), ("working", "Working", ""))

    def test_hooked_flag_and_last_activity(self):
        self.chat(age=100); self.live(age=100)
        self.assertFalse(self.row()["hooked"])
        self.event("Stop", age=7)
        s = self.row()
        self.assertTrue(s["hooked"])
        self.assertAlmostEqual(s["last_activity"], self.now - 7, places=3)


class WithoutHooks(BoardCase):
    def test_runtime_status(self):
        self.chat(); self.live("busy")
        self.assertEqual(self.state_of(), ("working", "Working", ""))
        self.live("idle")
        self.assertEqual(self.state_of(), ("inbox", "Turn finished", ""))

    def test_a_session_with_no_message_yet_still_has_its_link(self):
        fx.write_runtime(self.home, SID, self.cwd, os.getpid(), "idle", updated=self.now, bridge="session_01X")
        snap = self.board._build(self.now)
        self.assertEqual((snap["sessions"], snap["links"]), ([], {SID: "https://claude.ai/code/session_01X"}))

    def test_a_remote_controlled_session_carries_its_link_while_live(self):
        self.chat()
        fx.write_runtime(self.home, SID, self.cwd, os.getpid(), bridge="session_01X")
        self.assertEqual(self.row()["remote_url"], "https://claude.ai/code/session_01X")
        fx.write_runtime(self.home, SID, self.cwd, fx.dead_pid(), bridge="session_01X", updated=self.now)
        (self.home / ".claude" / "sessions" / f"{os.getpid()}.json").unlink()
        self.assertIsNone(self.row()["remote_url"])

    def test_pending_tool_in_the_transcript(self):
        for tool, label in (("ExitPlanMode", "Plan to review"), ("AskUserQuestion", "Asking you")):
            with self.subTest(tool):
                at = self.now - 10
                sid = f"{len(tool):08d}" + SID[8:]
                self.chat(sid=sid, entries=[fx.user("go", at - 5, self.cwd), fx.assistant("", at, self.cwd, tools=(tool,))])
                self.live(sid=sid)
                self.assertEqual(self.state_of(sid), ("needs", label, ""))

    def test_other_tools_are_not_a_need(self):
        at = self.now - 10
        self.chat(entries=[fx.user("go", at - 5, self.cwd), fx.assistant("", at, self.cwd, tools=("Bash",))])
        self.live()
        self.assertEqual(self.state_of(), ("inbox", "Turn finished", ""))

    def test_maybe_stuck(self):
        self.chat(age=630); self.live("busy", age=630)
        self.assertEqual(self.state_of(), ("needs", "Maybe stuck", "No progress for 10m"))

    def test_fresh_prompt_with_no_signals_is_working(self):
        at = self.now - 10
        self.chat(entries=[fx.user("a", at - 9, self.cwd), fx.assistant("b", at - 5, self.cwd), fx.user("c", at, self.cwd)])
        self.assertEqual(self.state_of(), ("working", "Working", ""))

    def waiting_on(self, *results, text="Kicked them off."):
        at = self.now - 10
        self.chat(entries=[fx.user("go", at - 5, self.cwd)] +
                  [fx.launched(r, at - 4, self.cwd) for r in results] + [fx.assistant(text, at, self.cwd)])

    def test_waiting_on_background_work(self):
        self.waiting_on({"isAsync": True, "agentId": "a1"}, {"isAsync": True, "agentId": "a2"},
                        {"backgroundTaskId": "b1"})
        self.live()
        self.assertEqual(self.state_of(), ("working", "Waiting on 2 agents · 1 shell", ""))
        self.assertEqual(self.row()["waiting"], "2 agents · 1 shell")

    def test_waiting_but_asking_is_your_turn(self):
        self.waiting_on({"taskId": "m1", "persistent": True}, text="Should I also deploy?")
        self.live()
        s = self.row()
        self.assertEqual((s["bucket"], s["waiting"], s["question"]), ("inbox", "1 monitor", True))

    def test_waiting_is_never_stuck(self):
        self.waiting_on({"isAsync": True, "agentId": "a1"})
        self.live("busy", age=630)
        self.assertEqual(self.state_of(), ("working", "Working", ""))

    def test_background_work_dies_with_the_session(self):
        self.waiting_on({"backgroundTaskId": "b1"})
        fx.write_runtime(self.home, SID, self.cwd, fx.dead_pid(), updated=self.now - 5)
        self.assertEqual((self.row()["bucket"], self.row()["waiting"]), ("closed", ""))
        fx.write_runtime(self.home, SID, self.cwd, os.getpid(), started=self.now - 2)   # resumed later
        self.assertEqual(self.state_of(), ("inbox", "Turn finished", ""))

    def test_dead_process_is_closed(self):
        self.chat()
        fx.write_runtime(self.home, SID, self.cwd, fx.dead_pid(), "busy")
        s = self.row()
        self.assertEqual((s["bucket"], s["live"], s["runtime_status"]), ("closed", False, "exited"))


class ScriptedRuns(BoardCase):
    def run_of(self, *entrypoints):
        at = self.now - 60
        entries = []
        for i, ep in enumerate(entrypoints):
            entries += [fx.user(f"turn {i}", at + i, self.cwd, entrypoint=ep),
                        fx.assistant("ok", at + i + 0.5, self.cwd, entrypoint=ep)]
        self.chat(entries=entries)

    def ids(self):
        return [s["id"] for s in self.rows()]

    def test_a_script_run_is_hidden_but_its_agent_shows(self):
        self.run_of("sdk-cli")
        self.assertEqual(self.ids(), [])
        self.assertIn(self.cwd, [a["root"] for a in self.board._build(self.now)["agents"]])

    def test_resuming_it_by_hand_makes_it_a_session(self):
        self.run_of("sdk-cli", "cli")
        self.assertEqual(self.ids(), [SID])

    def test_it_shows_while_resumed_before_the_first_message(self):
        self.run_of("sdk-ts"); self.live()
        self.assertEqual(self.ids(), [SID])

    def test_a_typed_session_is_not_scripted(self):
        self.run_of("cli")
        self.assertEqual(self.ids(), [SID])


class Rows(BoardCase):
    def test_agent_area_and_text(self):
        area = self.agent / "taxes"
        area.mkdir()
        (area / "INSTRUCTIONS.md").write_text("rules")
        at = self.now - 10
        fx.write_transcript(self.home, SID, str(area), [
            fx.user("File the return\nwith details", at - 5, str(area)),
            fx.assistant("Filed it. Should I send the receipt?", at, str(area))], mtime=at)
        s = self.row()
        self.assertEqual((s["agent"], s["agent_name"], s["area"], s["cwd"]),
                         (self.cwd, "finance", "taxes", str(area)))
        self.assertEqual((s["title"], s["last_prompt"], s["preview"], s["question"]),
                         ("File the return", "File the return\nwith details",
                          "Filed it. Should I send the receipt?", True))

    def test_title_precedence(self):
        at = self.now - 10
        base = [fx.user("first prompt", at - 5, self.cwd), fx.assistant("ok", at, self.cwd)]
        self.chat(entries=base + [{"type": "summary", "summary": "A summary"}])
        self.assertEqual(self.row()["title"], "A summary")
        self.chat(age=9, entries=base + [{"type": "summary", "summary": "A summary"},
                                         {"type": "custom-title", "customTitle": "Named"}])
        self.assertEqual(self.row()["title"], "Named")
        self.board.persist.rename(SID, "Mine")
        s = self.row()
        self.assertEqual((s["title"], s["auto_title"]), ("Mine", "Named"))

    def test_star_is_a_toggle(self):
        self.chat()
        self.assertFalse(self.row()["starred"])
        self.board.persist.star(SID, True)
        self.assertTrue(self.row()["starred"])
        self.board.persist.star(SID, False)
        self.assertFalse(self.row()["starred"])
        self.assertNotIn(SID, self.board.persist.data["starred"])

    def test_a_starred_session_notifies_each_turn_it_finishes_after_the_star(self):
        turns = lambda: [k for k in state.needs_you(self.board._build(self.now)) if ":turn:" in k]
        self.chat(age=10); self.live()
        self.assertEqual(turns(), [])
        self.board.persist.star(SID, True)
        self.board.persist.data["starred"][SID] = self.now - 5
        self.assertEqual(turns(), [])
        self.chat(age=3)
        first = turns()
        self.assertEqual(len(first), 1)
        self.chat(age=1)
        self.assertNotIn(first[0], turns())
        self.assertEqual(len(turns()), 1)

    def test_marking_done_clears_the_star(self):
        self.chat()
        self.board.persist.star(SID, True)
        self.board.persist.mark_done(SID)
        self.assertNotIn(SID, self.board.persist.data["starred"])

    def test_launch_cwd_wins_over_a_later_cd(self):
        elsewhere = self.home / "work" / "legal"
        elsewhere.mkdir()
        self.chat(cwd=str(elsewhere)); self.live()
        self.assertEqual(self.row()["agent"], self.cwd)

    def test_stray_and_short_sessions_are_left_out(self):
        self.chat(sid="a" * 8 + SID[8:], cwd="/")
        self.chat(sid="b" * 8 + SID[8:], cwd=str(self.home.home()))
        self.chat(sid="c" * 8 + SID[8:], entries=[fx.user("only one entry", self.now - 5, self.cwd)])
        self.assertEqual(self.rows(), [])

    def test_order(self):
        closed, inbox = "0" * 8 + SID[8:], "1" * 8 + SID[8:]
        self.chat(sid=closed)
        self.chat(sid=inbox); self.live(sid=inbox)
        self.assertEqual([s["bucket"] for s in self.rows()], ["inbox", "closed"])


class Done(BoardCase):
    def test_done_until_new_activity(self):
        path = self.chat(age=100)
        self.board.persist.mark_done(SID, at=self.now - 50)
        self.assertEqual(self.state_of()[:2], ("done", "Done"))
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(fx.assistant("One more thing.", self.now - 5, self.cwd)) + "\n")
        self.assertEqual(self.state_of()[0], "closed")
        self.assertNotIn(SID, self.board.persist.data["done"])

    def test_auto_done_after_two_days(self):
        self.chat(age=3 * 86400)
        s = self.row()
        self.assertEqual((s["bucket"], s["label"]), ("done", "Auto-done"))
        self.assertAlmostEqual(s["done"]["at"], self.now - 86400, places=1)

    def test_bookkeeping_writes_are_not_activity(self):
        # Past 3 days by a minute: at exactly 3 days, a timestamp rounded up reads as 2d.
        path = self.chat(age=3 * 86400 + 60)
        os.utime(path, (self.now - 60, self.now - 60))
        self.live(age=3 * 86400 + 60)
        s = self.row()
        self.assertEqual((s["bucket"], s["ago"]), ("done", "3d"))

    def test_done_drops_off_after_five_days(self):
        self.chat(age=8 * 86400)
        self.assertEqual(self.rows(), [])


class Reminders(BoardCase):
    def test_a_finding_found_again_keeps_its_key(self):
        row = lambda run, first=None: {"id": "r:x", "agent": "/w", "name": "review", "failing": False, "status": "needs_attention",
                                       "attention": {"run_id": run, "summary": "Not posted", **({"first_run_id": first} if first else {})}}
        keys = lambda r: list(state.needs_you({"agents": [], "sessions": [], "routines": [r]}))
        self.assertEqual(keys(row("b", "a")), keys(row("c", "a")))
        self.assertEqual(keys(row("b")), ["r:x:b"])

    def test_later_until_due_then_needs_you(self):
        self.chat(); self.live()
        self.board.persist.remind(SID, self.now + 3600)
        s = self.row()
        self.assertEqual(s["bucket"], "later")
        self.assertEqual(s["label"], "Back " + reminders.spoken(self.now + 3600, self.now))
        self.assertFalse(s["remind_due"])
        self.board.persist.remind(SID, self.now - 60)
        s = self.row()
        self.assertEqual((s["bucket"], s["label"]), ("needs", "Reminder"))
        self.assertTrue(s["remind_due"])

    def test_a_sweep_parked_session_says_so_when_it_comes_back(self):
        self.chat(); self.live()
        self.board.persist.remind(SID, self.now - 60, by="sweep")
        s = self.row()
        self.assertEqual((s["bucket"], s["label"]), ("needs", "Back from sweep"))
        self.assertIn("morning sweep parked this", s["detail"])

    def test_working_and_real_needs_keep_their_state(self):
        self.chat(); self.live("busy", age=5)
        self.board.persist.remind(SID, self.now + 3600)
        self.assertEqual(self.state_of()[0], "working")
        self.live()
        self.event("Notification", notification_type="permission_prompt", message="Bash?")
        self.board.persist.remind(SID, self.now - 60)
        self.assertEqual(self.state_of(), ("needs", "Permission needed", "Bash?"))

    def test_a_prompt_after_setting_clears_it(self):
        self.chat(); self.live()
        self.board.persist.remind(SID, self.now + 3600)
        self.board.persist.data["reminders"][SID]["set"] = self.now - 100
        self.assertEqual(self.row()["bucket"], "inbox")
        self.assertNotIn(SID, self.board.persist.data["reminders"])

    def test_resuming_it_once_back_clears_it(self):
        self.chat()
        self.board.persist.remind(SID, self.now - 60, by="sweep")
        fx.write_runtime(self.home, SID, self.cwd, os.getpid(), started=self.now - 120)
        self.assertEqual(self.row()["label"], "Back from sweep")
        fx.write_runtime(self.home, SID, self.cwd, os.getpid(), started=self.now - 5)
        self.assertEqual(self.row()["bucket"], "inbox")
        self.assertNotIn(SID, self.board.persist.data["reminders"])

    def test_no_auto_done_while_set(self):
        self.chat(age=3 * 86400)
        self.board.persist.remind(SID, self.now + 3600)
        self.assertEqual(self.row()["bucket"], "later")

    def test_done_clears_it(self):
        self.chat(); self.live()
        self.board.persist.remind(SID, self.now + 3600)
        self.board.persist.mark_done(SID)
        self.assertEqual(self.row()["bucket"], "done")
        self.assertNotIn(SID, self.board.persist.data["reminders"])

    def closes(self):
        with mock.patch.object(state.terminal_mod, "close_session") as close, \
             mock.patch.object(state.threading, "Thread", side_effect=lambda target, args, daemon: mock.Mock(
                 start=lambda: target(*args))):
            s = self.row()
        return s, close

    def test_closing_waits_for_the_turn_to_end(self):
        self.chat(age=30); self.live("busy", age=30)
        self.board.persist.remind(SID, self.now + 3600, close=True)
        s, close = self.closes()
        close.assert_not_called()
        self.assertTrue(s["remind_close"])
        self.live("idle", age=2)
        self.assertFalse(self.closes()[1].called)
        self.live("idle", age=30)
        s, close = self.closes()
        close.assert_called_once_with(os.getpid())
        self.assertEqual(s["bucket"], "later")
        self.assertFalse(self.closes()[1].called)

    def test_a_question_to_you_keeps_the_window(self):
        self.chat(age=30); self.live(age=30)
        self.event("Notification", age=20, notification_type="permission_prompt", message="Bash?")
        self.board.persist.remind(SID, self.now + 3600, close=True)
        self.assertFalse(self.closes()[1].called)

    def test_a_plain_reminder_never_closes(self):
        self.chat(age=30); self.live(age=30)
        self.board.persist.remind(SID, self.now + 3600)
        s, close = self.closes()
        close.assert_not_called()
        self.assertFalse(s["remind_close"])

    def test_a_due_reminder_no_longer_closes(self):
        self.chat(age=30); self.live("busy", age=30)
        self.board.persist.remind(SID, self.now - 60, close=True)
        self.live("idle", age=30)
        s, close = self.closes()
        close.assert_not_called()
        self.assertFalse(s["remind_close"])

    def test_later_sits_above_closed_sorted_by_time(self):
        other, idle = "22222222-2222-4222-8222-222222222222", "44444444-4444-4444-8444-444444444444"
        self.chat(); self.chat(sid=other, age=500); self.chat(sid=idle, age=5)
        self.board.persist.remind(SID, self.now + 7200)
        self.board.persist.remind(other, self.now + 600)
        self.assertEqual([s["id"] for s in self.rows()], [other, SID, idle])


class Events(BoardCase):
    def test_rotation_keeps_the_window_and_the_state(self):
        self.chat(); self.live()
        self.event("Stop", age=state.EVENTS_KEEP + 60)
        self.event("Notification", age=5, notification_type="permission_prompt", message="m")
        self.assertEqual(self.state_of()[0], "needs")
        lines = (self.home / ".nizam" / "events.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        self.event("Stop", age=1)
        self.assertEqual(self.state_of()[0], "inbox")

    def test_events_without_a_session_are_ignored(self):
        self.chat(); self.live()
        fx.append_event(self.home, "", "Notification", self.now, notification_type="permission_prompt")
        self.assertEqual(self.state_of()[0], "inbox")


class Snapshot(BoardCase):
    def test_a_slow_build_is_logged_with_how_long_it_took(self):
        self.chat()
        with mock.patch.object(state, "SLOW_BUILD_SECS", -1), mock.patch.object(state.sys, "stderr") as err:
            self.board.snapshot()
        self.assertRegex(err.write.call_args[0][0], r"^board: build took \d+\.\ds\n$")

    def test_a_quick_build_logs_nothing(self):
        self.chat()
        with mock.patch.object(state.sys, "stderr") as err:
            self.board.snapshot()
        err.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class FollowupsInSession(BoardCase):
    def setUp(self):
        super().setUp()
        self.other = self.home / "work" / "ops"
        self.other.mkdir()
        (self.other / "CLAUDE.md").write_text("ops")
        self.items = {self.cwd: [self.fu("f:fin-today", self.cwd, 0), self.fu("f:fin-late", self.cwd, -1)],
                      str(self.other): [self.fu("f:ops-late", str(self.other), -7)]}
        p = mock.patch.object(state.followups_mod, "for_agent",
                              lambda agent, hour, now: [dict(f) for f in self.items.get(str(agent.root), [])])
        p.start()
        self.addCleanup(p.stop)
        self.chat()
        self.chat(sid="2" * 8 + SID[8:], cwd=str(self.other))

    def fu(self, fid, agent, days):
        return {"id": fid, "agent": agent, "at": self.now + days * 86400, "time": None,
                "due": "overdue" if days < 0 else "today", "title": fid, "days": days}

    def followups(self):
        return {f["id"]: f for f in self.board._build(self.now)["followups"]}

    def test_due_order_spans_agents(self):
        self.assertEqual(list(self.followups()), ["f:ops-late", "f:fin-late", "f:fin-today"])

    def test_an_open_session_sinks_it_until_the_session_ends(self):
        self.board.persist.link_followup("f:ops-late", str(self.other), SID)
        self.live()
        fus = self.followups()
        self.assertEqual(list(fus), ["f:fin-late", "f:fin-today", "f:ops-late"])
        self.assertEqual((fus["f:ops-late"]["in_session"], fus["f:ops-late"]["session_id"]), (True, SID))
        fx.write_runtime(self.home, SID, self.cwd, fx.dead_pid(), "idle")
        fus = self.followups()
        self.assertEqual((fus["f:ops-late"]["in_session"], fus["f:ops-late"]["session_id"]), (False, None))
        self.assertEqual(list(fus)[0], "f:ops-late")

    def test_a_task_started_from_the_phone_counts(self):
        with mock.patch.object(state.remote_mod, "tasks", lambda: {f"{self.cwd}#fin-late"}):
            fus = self.followups()
        self.assertTrue(fus["f:fin-late"]["in_session"])
        self.assertIsNone(fus["f:fin-late"]["session_id"])

    def test_no_message_while_in_session(self):
        self.items[self.cwd][0]["time"] = "09:00"
        self.board.persist.link_followup("f:fin-today", self.cwd, SID)
        self.assertIn("f:fin-today", state.needs_you(self.board._build(self.now)))
        self.live()
        self.assertNotIn("f:fin-today", state.needs_you(self.board._build(self.now)))

    def test_the_link_goes_with_the_follow_up(self):
        self.board.persist.link_followup("f:fin-late", self.cwd, SID)
        self.board.persist.link_followup("f:elsewhere", str(self.home / "gone"), SID)
        self.items[self.cwd].pop()
        self.followups()
        self.assertEqual(list(self.board.persist.data["followup_sessions"]), ["f:elsewhere"])
