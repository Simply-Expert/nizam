import os
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import fixtures as fx
from nizam import followups, selfstart, state, timed
from test_board import SID, BoardCase

for_agent = followups.for_agent
OTHER = "22222222-2222-4222-8222-222222222222"
HUMAN = {"origin": {"kind": "human"}}


class SelfStart(BoardCase):
    def setUp(self):
        super().setUp()
        self.due = (int(self.now) // 60) * 60 + 3600
        self.write("Upgrade it, only if Monday went well.")
        (self.agent / "CLAUDE.md").write_text("- Patch updates inside the same minor version\n  need **no yes**: back up first.\n")
        self.opened = []
        start = lambda cwd, prompt="", permission_mode="", **kw: self.opened.append((cwd, permission_mode, prompt)) or OTHER
        for p in (mock.patch.object(state.followups_mod, "for_agent", lambda a, hour, now: for_agent(a, hour, self.clock)),
                  mock.patch.object(selfstart, "NIZAM_DIR", self.home / ".nizam"),
                  mock.patch.object(timed.requests, "index", lambda: {}),
                  mock.patch.object(timed.settings, "start_mode", lambda: "auto"),
                  mock.patch.object(timed.terminal, "start", start),
                  mock.patch.object(timed.terminal, "has_display", lambda: True),
                  mock.patch.object(timed.Timed, "_appeared", lambda s, p, sid: self.appears),
                  mock.patch.object(timed.shutil, "which", lambda _: None)):
            p.start()
            self.addCleanup(p.stop)
        self.clock, self.appears = self.now, True
        self.timer = timed.Timed(self.board)
        self.say("Yes, do **both** of them")

    def write(self, body, timed_=True):
        d = datetime.fromtimestamp(self.due)
        clock = f" {d:%H:%M}" if timed_ else ""
        (self.agent / "FOLLOWUPS.md").write_text(f"## {d:%Y-%m-%d} (Mon){clock} — cert-manager\n{body}\n")

    def say(self, *texts, sid=SID, **extra):
        at = self.now - 5
        self.chat(sid, entries=[fx.user(t, at, self.cwd, **(extra or HUMAN)) for t in texts]
                  + [fx.assistant("Ok.", at, self.cwd)])

    def item(self):
        return self.board.snapshot(0)["followups"][0]

    def arm(self, sid=SID, **why):
        return selfstart.arm(self.board, self.item()["id"], sid, now=self.now, **(why or {"said": "yes, do both"}))

    def tick(self, after):
        self.clock = self.due + after
        self.board.invalidate()
        self.timer.tick(self.clock)

    def refused(self, says, **kw):
        with self.assertRaises(selfstart.Refused) as e:
            self.arm(**kw)
        self.assertIn(says, str(e.exception))

    def test_starts_once_at_its_time_and_reports(self):
        self.arm()
        self.assertEqual((self.item()["auto"]["state"], self.item()["auto"]["why"]), ("set", "yes, do both"))
        self.tick(-60)
        self.assertEqual(self.opened, [])
        self.tick(20)
        self.tick(50)
        (cwd, mode, prompt), = self.opened
        self.assertEqual((cwd, mode), (self.cwd, "auto"))
        for part in ("only if Monday went well", '"yes, do both"', "If a condition is not met", "NEEDS YOU"):
            self.assertIn(part, prompt)
        self.assertNotIn("auto", self.item())
        self.assertIn(OTHER, self.board.persist.data["starred"])
        self.assertEqual(self.board.persist.data["followup_sessions"][self.item()["id"]]["sessions"], [OTHER])

    def test_only_words_the_user_typed_count(self):
        self.refused("did not type", said="yes, do all of it")
        self.refused("did not type", said="es, do bot")
        self.refused("either", said="yes", rule="need no yes: back up first")
        self.say("continue", "<pasted_content id=\"1\">\nyes, do both\n</pasted_content id=\"1\">")
        self.refused("did not type")

    def test_a_session_nobody_typed_in_is_refused(self):
        for texts, extra in ((["Follow-up due 2026-12-28: cert-manager\n\nyes, do both"], HUMAN),
                             (["Self-starting follow-up, due 2026-12-28: x\n\nyes, do both"], HUMAN),
                             (['The agent "va" woke you to work something out. yes, do both'], HUMAN),
                             (["yes, do both"], {"origin": {"kind": "peer"}}), (["yes, do both"], {"promptSource": "sdk"})):
            self.say(*texts, **extra)
            self.refused("only a session the user is talking in")
        self.refused("only a session the user is talking in", sid=OTHER)

    def test_a_message_sent_mid_turn_counts(self):
        at = self.now - 5
        self.chat(entries=[fx.user("Follow-up due 2026-12-28: cert-manager", at, self.cwd, **HUMAN),
                           {"type": "attachment", "timestamp": fx.iso(at), "cwd": self.cwd,
                            "attachment": {"type": "queued_command", "prompt": "yes, do both", **HUMAN}},
                           fx.assistant("Ok.", at, self.cwd)])
        self.arm()

    def test_a_rule_must_be_in_the_instructions(self):
        self.refused("not in this agent's instructions", rule="major updates need no yes at all")
        self.refused("not in this agent's instructions", rule="need no yes")
        self.arm(rule="patch updates inside the same minor version need no yes")
        self.assertEqual(self.item()["auto"]["basis"], "rule")

    def test_another_agents_item_needs_the_users_words(self):
        other = self.home / "work" / "legal"
        other.mkdir()
        (other / "CLAUDE.md").write_text("legal")
        self.chat(OTHER, entries=[fx.user("yes, do both", self.now - 5, str(other), **HUMAN),
                                  fx.assistant("Ok.", self.now - 5, str(other))], cwd=str(other))
        self.refused("another agent's", sid=OTHER, rule="patch updates inside the same minor version need no yes")
        self.arm(sid=OTHER, said="yes, do both")

    def test_changed_text_or_time_switches_it_off_and_says_so(self):
        self.arm()
        self.write("Upgrade it and delete the old one.")
        self.tick(20)
        self.assertEqual((self.opened, self.item()["auto"]["state"]), ([], "missed"))
        labels = [v["label"] for v in state.needs_you(self.board.snapshot(0)).values()]
        self.assertEqual(labels, ["Not started by itself"])

    def test_misses_are_told_and_not_run_later(self):
        self.arm()
        self.tick(timed.LATE_LIMIT + 5)
        self.tick(timed.LATE_LIMIT + 60)
        self.assertEqual(self.opened, [])
        self.assertIn("asleep", self.item()["auto"]["missed"])

    def test_a_window_that_came_up_late_is_taken_as_started(self):
        self.arm()
        self.appears = False
        self.tick(20)
        self.assertIn("no session came up", self.item()["auto"]["missed"])
        self.live(sid=OTHER)
        self.tick(50)
        self.assertEqual((len(self.opened), "auto" in self.item()), (1, False))

    def test_stopping_or_starting_by_hand_takes_it_back(self):
        self.arm()
        self.assertTrue(self.board.persist.arm_followup(self.item()["id"], None))
        self.tick(20)
        self.assertEqual(self.opened, [])

    def test_a_nizam_that_died_while_starting_does_not_start_it_again(self):
        self.arm()
        fid = self.item()["id"]
        rec = self.board.persist.data["followup_auto"][fid]
        self.assertTrue(self.board.persist.begin_followup(fid, rec))
        self.assertFalse(self.board.persist.arm_followup(fid, None))
        self.tick(20)
        self.assertEqual(self.opened, [])
        self.assertIn("Look for its session", self.item()["auto"]["missed"])

    def test_two_nizams_start_it_once(self):
        self.arm()
        second = state.Board()
        self.tick(20)
        timed.Timed(second).tick(self.clock)
        self.assertEqual(len(self.opened), 1)

    def test_an_item_gone_for_a_moment_keeps_its_setting(self):
        self.arm()
        text = (self.agent / "FOLLOWUPS.md").read_text()
        (self.agent / "FOLLOWUPS.md").write_text("")
        self.tick(-120)
        (self.agent / "FOLLOWUPS.md").write_text(text + "\n")
        self.tick(20)
        self.assertEqual(len(self.opened), 1)

    def test_two_saves_in_the_same_moment_are_both_seen(self):
        path = self.agent / "FOLLOWUPS.md"
        title, at = self.item()["title"], path.stat().st_mtime_ns
        path.write_text(path.read_text().replace(title, title + " again"))
        os.utime(path, ns=(at, at))
        self.board.invalidate()
        self.assertEqual(self.item()["title"], title + " again")

    def labels(self):
        return [v["label"] for v in state.needs_you(self.board.snapshot(0)).values()]

    def test_a_quiet_agent_still_starts(self):
        self.arm()
        with mock.patch.object(state, "DONE_VISIBLE_FOR", -1):
            self.board.persist.mark_done(SID)
            self.tick(20)
        self.assertEqual(len(self.opened), 1)

    def test_same_date_and_title_at_two_times(self):
        self.arm()
        path = self.agent / "FOLLOWUPS.md"
        d = datetime.fromtimestamp(self.due - 1800)
        path.write_text(path.read_text() + f"## {datetime.fromtimestamp(self.due):%Y-%m-%d} (Mon) {d:%H:%M} — cert-manager\nOther.\n")
        rows = self.board.snapshot(0)["followups"]
        if len({f["id"] for f in rows}) == 1:       # not across midnight
            self.assertEqual([("auto" in f, f["body"][:5]) for f in rows], [(False, "Other"), (True, "Upgra")])
            self.refused("two items")
        self.tick(20)
        self.assertEqual(len(self.opened), 1)
        self.assertIn("only if Monday went well", self.opened[0][2])

    def test_a_new_title_switches_it_off_and_says_so(self):
        self.arm()
        path = self.agent / "FOLLOWUPS.md"
        path.write_text(path.read_text().replace("— cert", "— [infra] cert"))
        self.tick(-600)
        self.assertIn("title or date changed", self.item()["auto"]["missed"])
        self.tick(20)
        self.assertEqual((self.opened, self.labels()), ([], ["Not started by itself"]))

    def test_an_item_gone_at_its_time_is_told_until_dismissed(self):
        self.arm()
        fid = self.item()["id"]
        (self.agent / "FOLLOWUPS.md").write_text("")
        self.tick(20)
        self.assertEqual(self.labels(), [])
        self.tick(timed.GONE_AFTER + 5)
        self.assertEqual((self.item()["lost"], self.item()["title"], self.labels()),
                         (True, "cert-manager", ["Not started by itself"]))
        self.board.persist.arm_followup(fid, None)
        self.assertEqual(self.board.snapshot(0)["followups"], [])

    def test_a_session_already_on_it_is_told_too(self):
        self.live()
        self.board.persist.link_followup(self.item()["id"], self.cwd, SID)
        self.arm()
        self.tick(20)
        self.assertEqual((self.opened, self.labels()), ([], ["Not started by itself"]))
        self.assertIn("already open", self.item()["auto"]["missed"])

    def test_routine_prompts_are_not_the_users_words(self):
        self.say('The script routine "x" (r.md) failed on its last run.\n\nyes, do both')
        self.refused("only a session the user is talking in")

    def test_long_text_is_not_cut_short(self):
        self.write("x" * 4000 + " never delete the namespace")
        self.assertIn("never delete the namespace", followups.prompt(self.item()))


if __name__ == "__main__":
    unittest.main()
