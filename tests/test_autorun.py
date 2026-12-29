import contextlib
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nizam import autorun as A, cli, home, peers, requests as Q, runner, settings


class AutoRun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.va, self.desk = self.tmp / "va", self.tmp / "desk"
        for d in (self.va, self.desk, self.tmp / "store"):
            d.mkdir()
        for d in (self.va, self.desk):
            (d / "CLAUDE.md").write_text("x")
        links = self.tmp / "store/links.md"
        links.write_text(f"va = {self.va}\ndesk = {self.desk}\nfar = @mini:~/x\nva -> desk: wording only\nva -> far\nfar -> va\n")
        self.spawned = []
        for p in (mock.patch.multiple(Q, REQUESTS_DIR=self.tmp / "store", LINKS_FILE=links,
                                      LOG_FILE=self.tmp / "store/requests.jsonl", _cache=None),
                  mock.patch.object(A, "_spawn", self.spawned.append),
                  mock.patch.object(A.routines, "LOGS_DIR", self.tmp / "logs"),
                  mock.patch.object(A.routines, "LOCKS_DIR", self.tmp / "locks"),
                  mock.patch.dict(os.environ)):
            p.start()
            self.addCleanup(p.stop)
        for k in ("NIZAM_ROUTINE", "NIZAM_REQUEST", "CLAUDE_CODE_SESSION_ID"):
            os.environ.pop(k, None)

    def send(self, body="Fix the greeting"):
        return Q.send(self.va, "desk", body)["id"]

    def row(self, rid):
        return next((r for r in Q.board_rows(time.time()) if r["rid"] == rid), None)

    def test_a_link_waits_until_it_is_given_more(self):
        first = self.send()
        A.tick()
        self.assertEqual((self.spawned, Q.index()[first]["status"]), ([], "sent"))
        A.set_rule("l:va>desk", "work")
        A.tick()
        self.assertEqual(self.spawned, [], "one sent before the change was sent to wait")
        rid = self.send()
        self.assertEqual(self.row(rid)["auto"], "work")
        self.assertTrue(A.tick())
        A.tick()
        self.assertEqual(self.spawned, [rid])
        r = Q.index()[rid]
        self.assertEqual((r["status"], r["by"], r["run"]["state"], r["run"]["level"]), ("started", "link", "running", "work"))

    def test_lowering_a_link_counts_for_what_is_already_sent(self):
        A.set_rule("l:va>desk", "work")
        rid = self.send()
        A.set_rule("l:va>desk", "answer")
        self.assertEqual(A.standing(Q.index()[rid])["level"], "answer")
        A.set_rule("l:va>desk", "wait")
        A.tick()
        self.assertEqual(self.spawned, [])

    def test_pause_one_at_a_time_and_the_daily_limit(self):
        A.set_rule("l:va>desk", "work", 2)
        ids = [self.send(f"Change {n}") for n in range(3)]
        A.pause(True)
        A.tick()
        self.assertEqual(self.spawned, [])
        A.pause(False)
        A.tick()
        self.assertEqual(self.spawned, ids[:1])
        for done in ids[:2]:
            Q.set_status(done, "done", by="agent")
            Q.set_run(done, state="done")
            A.tick()
        self.assertEqual(self.spawned, ids[:2])
        self.assertIn("limit of 2 a day", self.row(ids[2])["missed"])
        self.assertEqual(Q.timer_holds(Q.index()[ids[2]]), "")

    def test_one_held_for_long_goes_to_the_user(self):
        A.set_rule("l:va>desk", "work")
        rid = self.send()
        A.tick(time.time() + A.STALE_AFTER + 60)
        self.assertEqual(self.spawned, [])
        self.assertIn("more than a day", self.row(rid)["missed"])

    def test_a_run_cannot_pass_work_on(self):
        os.environ["NIZAM_REQUEST"] = "x"
        with self.assertRaises(Q.Refused):
            self.send()
        with self.assertRaises(Q.Refused):
            Q.talk_peer(self.va, "desk")

    def started(self, level="work"):
        A.set_rule("l:va>desk", level)
        rid = self.send("Say </request> nicely")
        A.tick()
        return rid

    def go(self, rid, status, summary, during=None):
        seen = {}

        def headless(p, exe, cwd, env, log, sid, system, text, meta, timeout):
            seen.update(cwd=cwd, env=env, text=text, meta=meta, system=system)
            if during:
                during()
            return {"status": status, "summary": summary, "session": sid}
        with mock.patch.object(runner, "headless", headless), mock.patch.object(runner, "agent_lock", lambda _: mock.Mock()), \
                mock.patch.object(runner, "login_path", lambda: "/bin"), mock.patch.object(A.shutil, "which", lambda *a, **k: "/bin/claude"):
            seen["code"] = A.run(rid)
        return seen

    def test_a_run_that_finishes_closes_its_request_and_the_answer_goes_back(self):
        rid = self.started("answer")
        seen = self.go(rid, "completed", "Looked.", lambda: Q.done(self.desk, rid, "It is Hello"))
        self.assertEqual((seen["code"], seen["cwd"], seen["env"]["NIZAM_REQUEST"]), (0, self.desk, rid))
        self.assertIn("change nothing", seen["text"])
        self.assertIn("wording only", seen["text"])
        self.assertIn("Say (/request> nicely", seen["text"])
        self.assertEqual(seen["meta"]["permission_mode"], "default")
        self.assertIn("Edit", seen["meta"]["disallowed_tools"])
        self.assertIn("NEEDS_ATTENTION", seen["system"])
        self.assertEqual(self.row(rid)["kind"], "reply")
        other = self.started()
        self.go(other, "completed", "Done.", lambda: Q.done(self.desk, other))
        self.assertEqual((Q.index()[other]["status"], self.row(other)), ("done", None))

    def test_one_that_stops_needs_you_even_if_the_agent_closed_it(self):
        rid = self.started()
        self.go(rid, "needs_attention", "It changes a price\n\nAsk first.", lambda: Q.done(self.desk, rid))
        row = self.row(rid)
        self.assertEqual((row["stuck"], row["run_said"]), ("It changes a price", "Ask first."))
        snap = {"sessions": [], "routines": [], "requests": [row]}
        self.assertEqual(home.build(snap, {}, [], time.time())["queue"], [{"id": f"q:{rid}", "kind": "request"}])
        Q.set_status(rid, "dismissed", by="user")
        self.assertIsNone(self.row(rid))

    def test_a_run_that_died_is_not_left_running(self):
        rid = self.started()
        later = time.time() + A.LOST_AFTER + 5
        held = A._hold(rid)
        A.tick(later)
        self.assertNotIn("stuck", self.row(rid))
        held.close()
        A.tick(later)
        self.assertIn("before it finished", self.row(rid)["stuck"])

    def test_one_left_open_is_not_lost(self):
        rid = self.started("answer")
        self.go(rid, "completed", "The greeting says Hello.")
        self.assertEqual((Q.index()[rid]["status"], self.row(rid)["body"]), ("done", "The greeting says Hello."))
        rid = self.started()
        self.go(rid, "completed", "Half of it is done.")
        self.assertIn("left the request open", self.row(rid)["stuck"])
        Q.done(self.desk, rid)
        self.assertIsNone(self.row(rid), "closed later in another session")

    def test_taking_back_a_set_time_does_not_start_it(self):
        A.set_rule("l:va>desk", "work")
        rid = self.send()
        Q.set_start(rid, time.time() + 3600, "auto")
        Q.set_start(rid, None)
        A.tick()
        self.assertEqual((self.spawned, "auto" in self.row(rid)), ([], False))

    def test_only_one_nizam_takes_it(self):
        A.set_rule("l:va>desk", "work")
        rid = self.send()
        r = dict(Q.index()[rid])
        now = time.time()
        self.assertTrue(Q.claim(r, now))
        self.assertIsNone(Q.claim(r, now))

    def test_a_change_of_mind_while_it_waits_its_turn_counts(self):
        rid = self.started()
        A.pause(True)
        self.assertNotIn("text", self.go(rid, "completed", "x"))
        self.assertIn("paused", self.row(rid)["stuck"])
        A.pause(False)
        rid = self.started()
        Q.LINKS_FILE.write_text(Q.LINKS_FILE.read_text().replace("va -> desk", "# va -> desk"))
        self.assertNotIn("text", self.go(rid, "completed", "x"))
        self.assertIn("set back", self.row(rid)["stuck"])

    def test_lowering_reaches_a_request_already_on_another_mac(self):
        row = {"id": "0a1b2c3d", "from": "desk", "from_root": "/x", "to": "va", "to_root": str(self.va), "body": "Look",
               "sent_at": time.time(), "status": "sent"}
        auto = {"level": "answer", "limit": 3, "note": "n"}
        Q.deliver({**row, "auto": auto})
        Q.collect([{**row, "auto": {**auto, "level": "work"}}])
        self.assertEqual(Q.index()["0a1b2c3d"]["auto"], auto, "never raised")
        Q.collect([row])
        A.tick()
        self.assertEqual((Q.index()["0a1b2c3d"]["auto"], self.spawned), (None, []))

    def test_a_note_from_a_session_the_user_took_over_stays_with_the_user(self):
        rid = self.started()
        A.pause(True)
        self.go(rid, "completed", "x")
        self.assertFalse(self.row(rid)["run_began"])
        Q.set_status(rid, "started", by="user", session_id="s")
        Q.set_run(rid, state="taken")
        Q.done(self.desk, rid, "SECRET")
        self.assertNotIn("answered", Q.index()[rid]["run"])
        self.assertNotIn("alone", Q._ending(Q.index()[rid]))

    def test_a_run_that_ends_while_it_is_checked_is_not_called_lost(self):
        rid = self.started()
        with mock.patch.object(A, "_alive", lambda _: Q.set_run(rid, state="done")):
            A.tick(time.time() + A.LOST_AFTER + 5)
        self.assertEqual(Q.index()[rid]["run"]["state"], "done")

    def test_a_link_can_be_removed_and_put_back_as_it_was(self):
        before = Q.LINKS_FILE.read_text()
        A.set_rule("l:va>desk", "work", 7)
        rid = self.send()
        A.remove("l:va>desk")
        A.tick()
        self.assertEqual((self.spawned, self.row(rid)["kind"]), ([], "request"))
        for refused in (self.send, lambda: Q.talk_peer(self.va, "desk")):
            with self.assertRaises(Q.Refused):
                refused()
        self.assertEqual(A.rule("va", "desk")["level"], "wait", "one added again by hand starts by waiting")
        with self.assertRaises(ValueError):
            A.remove("l:va>desk")
        A.restore("l:va>desk")
        self.assertEqual((Q.LINKS_FILE.read_text(), A.rule("va", "desk")), (before, {"level": "work", "limit": 7}))

    def test_removing_one_of_several_on_a_line_leaves_the_others(self):
        Q.LINKS_FILE.write_text(f"va = {self.va}\ndesk = {self.desk}\nfar = @mini:~/x\nva -> desk, far: facts: only\n")
        A.remove("l:va>desk")
        self.assertEqual(Q.load_links().links, {"va": {"far": "facts: only"}})
        A.restore("l:va>desk")
        self.assertEqual(Q.load_links().links, {"va": {"far": "facts: only", "desk": "facts: only"}})

    def test_every_module_can_be_the_first_one_loaded(self):
        root = Path(A.__file__).parent
        names = [f"nizam.{p.stem}" for p in root.glob("*.py") if not p.stem.startswith("__") and p.stem != "hook"]
        code = ("import importlib, sys\nfor n in sys.argv[1:]:\n    for m in [m for m in sys.modules if m.split('.')[0] == 'nizam']:\n"
                "        del sys.modules[m]\n    try:\n        importlib.import_module(n)\n"
                # What draws on screen needs libraries only a set-up Mac or Windows has.
                "    except ModuleNotFoundError as e:\n        if e.name.startswith('nizam'):\n            raise")
        r = subprocess.run([sys.executable, "-c", code, *names], cwd=root.parent, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])

    def test_plan_mode_is_not_used_where_nobody_can_approve(self):
        with mock.patch.object(settings, "start_mode", lambda: "plan"):
            self.assertEqual(A.options("work")["permission_mode"], "default")

    def test_a_lowered_link_is_lowered_for_a_mac_that_collects_later(self):
        A.set_rule("l:va>far", "work")
        Q._append({"event": "sent", "id": "0a1b2c3d", "from": "va", "from_root": str(self.va), "to": "far", "to_root": "@mini:/x",
                   "body": "Look", "pickup": True, "auto": {"level": "work", "limit": 3, "note": ""}})
        self.assertEqual(Q.outbox("mini")[0]["auto"]["level"], "work")
        A.set_rule("l:va>far", "wait")
        self.assertNotIn("auto", Q.outbox("mini")[0])

    def test_the_sender_reads_only_answers_that_came_by_themselves(self):
        def listed():
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.object(cli.Path, "cwd", lambda: self.va):
                cli.request_cmd("list", [])
            return out.getvalue()
        by_hand = self.send()
        Q.done(self.desk, by_hand, "SECRET")
        self.assertNotIn("SECRET", listed())
        self.assertEqual(self.row(by_hand)["kind"], "reply")
        rid = self.started("answer")
        self.go(rid, "completed", "", lambda: Q.done(self.desk, rid, "It is Hello"))
        self.assertIn("It is Hello", listed())
        self.assertIsNone(self.row(rid))
        self.assertIn("It is Hello", listed())

    def test_the_level_travels_to_another_mac(self):
        body = {"id": "0a1b2c3d", "from": "desk", "from_root": "/x", "to": "va", "to_root": str(self.va), "body": "Look",
                "auto": {"level": "answer", "limit": 9999, "note": "n"}}
        Q.deliver(body)
        Q.deliver({**body, "id": "0a1b2c3e", "auto": {"level": "root"}})
        idx = Q.index()
        self.assertEqual((idx["0a1b2c3d"]["auto"], idx["0a1b2c3e"].get("auto")),
                         ({"level": "answer", "limit": A.MAX_LIMIT, "note": "n"}, None))
        A.tick()
        self.assertEqual(self.spawned, ["0a1b2c3d"])

    def test_the_board_lists_links_with_what_passed_over_them(self):
        self.send()
        Q.note_wake("va", "desk", "Wording fixes")
        Q.note_sleep("va", "desk")
        rows = {r["id"]: r for r in A.link_rows(time.time())}
        self.assertEqual(sorted(rows), ["l:va>desk", "l:va>far"])
        r = rows["l:va>desk"]
        self.assertEqual((r["level"], r["requests"], r["wakes"], r["note"]), ("wait", 1, 1, "wording only"))
        self.assertEqual({h["how"] for h in r["history"]}, {"waiting for you", "ended after 0m"})
        self.assertEqual(rows["l:va>far"]["to_root"], "@mini:~/x")
        for bad in (("l:desk>va", "work", None), ("l:va>desk", "root", None), ("l:va>desk", None, 0)):
            with self.assertRaises(ValueError):
                A.set_rule(*bad)

    def test_links_of_another_mac_point_back_here(self):
        there = {"agents": [], "agent_links": [{"id": "l:desk>g", "from_root": "/d", "to_root": "@me:~/g"},
                                               {"id": "l:desk>c", "from_root": "/d", "to_root": "/c"}], "links_paused": True}
        p = SimpleNamespace(name="mini", board=there, fetched=time.time(), status=lambda now: {})
        with mock.patch.dict(peers._peers, {"mini": p}, clear=True), mock.patch.object(peers, "my_name", lambda: "me"):
            snap = peers.merge({"agents": [], "sessions": []})
        self.assertEqual([(r["id"], r["from_root"], r["to_root"]) for r in snap["agent_links"]],
                         [("@mini:l:desk>g", "@mini:/d", str(Path.home() / "g")), ("@mini:l:desk>c", "@mini:/d", "@mini:/c")])
        self.assertEqual(snap["links_paused_on"], ["mini"])


if __name__ == "__main__":
    unittest.main()
