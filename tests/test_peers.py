import http.client
import json
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from test_board import SID, BoardCase

from nizam import home, peers, remote, requests, server, settings as S, state, terminal

MINI_BOARD = {
    "agents": [{"root": "/a/genius", "name": "genius", "display_name": "The Genius", "display": "~/a/genius",
                "areas": [{"path": "/a/genius/live", "rel": "live"}]}],
    "sessions": [{"id": SID, "agent": "/a/genius", "agent_name": "The Genius", "cwd": "/a/genius", "bucket": "inbox"}],
    "followups": [{"id": "f:1", "agent": "/a/genius", "cwd": "/a/genius", "session_id": None}],
    "routines": [{"id": "r:x", "agent": "/a/genius", "cwd": "/a/genius", "file": "/a/genius/routines/x.md",
                  "last": {"run_id": "1", "session_id": SID}, "attention": None}],
    "requests": [], "agent_order": ["/a/genius"],
    "home": {"recent": {"total": 2, "quiet": 0, "ok": 1, "found": 0, "failed": 1, "running": 0, "routines": 2,
                        "notable": [{"id": "r:x", "name": "X", "agent": "/a/genius", "runs": 1, "state": "failing",
                                     "at": 100, "since": 0, "summary": "", "open": True}],
                        "clean": [{"id": "r:y", "name": "Y", "agent": "/a/genius", "runs": 1, "at": 90}]}},
}


class FakeBoard:
    def __init__(self, snap):
        self.persist = state.Persisted()
        self.snap = snap

    def invalidate(self):
        pass

    def snapshot(self):
        return self.snap


class Merge(unittest.TestCase):
    def setUp(self):
        self.peer = peers.Peer("mini", "me@mini.local")
        self.peer.board, self.peer.fetched = MINI_BOARD, time.time()
        p = mock.patch.dict(peers._peers, {"mini": self.peer}, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def test_everything_from_the_other_mac_is_prefixed_and_named(self):
        snap = peers.merge({"agents": [], "sessions": [], "agent_order": []})
        a, s = snap["agents"][0], snap["sessions"][0]
        self.assertEqual((a["root"], a["areas"][0]["path"], a["display_name"], a["base_name"]),
                         ("@mini:/a/genius", "@mini:/a/genius/live", "The Genius · mini", "The Genius"))
        self.assertEqual((s["id"], s["agent"], s["cwd"], s["agent_name"], s["machine"]),
                         (f"@mini:{SID}", "@mini:/a/genius", "@mini:/a/genius", "The Genius · mini", "mini"))
        self.assertEqual(snap["followups"][0]["id"], "@mini:f:1")
        self.assertEqual(snap["routines"][0]["last"]["session_id"], f"@mini:{SID}")
        self.assertIsNone(snap["routines"][0]["attention"])
        self.assertEqual(snap["agent_order"], ["@mini:/a/genius"])
        self.assertTrue(snap["peers"][0]["ok"])

    def test_a_mac_gone_quiet_for_long_leaves_the_board_but_stays_listed(self):
        self.peer.fetched = time.time() - peers.STALE_SECS - 1
        snap = peers.merge({"agents": [], "sessions": []})
        self.assertEqual((snap["agents"], snap["peers"][0]["ok"]), ([], False))

    def test_its_recent_routine_runs_join_this_macs(self):
        mine = {"total": 1, "quiet": 0, "ok": 0, "found": 1, "failed": 0, "running": 0, "routines": 1,
                "notable": [{"id": "r:z", "name": "Z", "agent": "/me", "runs": 1, "state": "found", "at": 200}],
                "clean": []}
        r = home._merge_recent(mine, peers.recents())
        self.assertEqual((r["total"], r["failed"], r["routines"]), (3, 1, 3))
        self.assertEqual([(i["id"], i["agent"]) for i in r["notable"]], [("@mini:r:x", "@mini:/a/genius"), ("r:z", "/me")])
        self.assertEqual(r["clean"][0]["id"], "@mini:r:y")

    def test_route_takes_the_prefixes_off(self):
        self.assertEqual(peers.route(["api", "sessions", f"@mini:{SID}", "star"], {}),
                         (self.peer, ["api", "sessions", SID, "star"], {}))
        self.assertEqual(peers.route(["api", "start"], {"cwd": "@mini:/a/genius", "followup": "@mini:f:1"}),
                         (self.peer, ["api", "start"], {"cwd": "/a/genius", "followup": "f:1"}))

    def test_route_leaves_local_actions_alone(self):
        self.assertIsNone(peers.route(["api", "sessions", SID, "star"], {}))
        self.assertIsNone(peers.route(["api", "agents", "order"], {"roots": ["@mini:/a/genius"]}))
        self.assertIsNone(peers.route(["api", "prefs"], {"theme": "@mini:x"}))

    def test_a_session_started_there_opens_here_over_ssh(self):
        with mock.patch.object(self.peer, "request", return_value={"ok": True, "session_id": SID, "tmux": "nizam-11111111"}), \
                mock.patch.object(terminal, "run_in_new_terminal") as run:
            r = peers.forward(self.peer, ["api", "start"], {"cwd": "/a/genius"}, launcher="Ghostty")
        self.assertEqual(r["session_id"], f"@mini:{SID}")
        cmd, = run.call_args.args
        self.assertEqual(shlex.split(cmd), ["ssh", "-t", "me@mini.local", "PATH=/opt/homebrew/bin:/usr/local/bin:$PATH "
                                            "TERM=xterm-256color tmux -L nizam attach -t '=nizam-11111111'"])
        self.assertEqual(run.call_args.kwargs, {"launcher": "Ghostty"})

    def opened(self, link, parts=("api", "sessions", SID, "open")):
        """Where a session in tmux there opens with the Claude app picked: (urls, terminal commands)."""
        done = threading.Event()

        def answer(method, path, body=None):
            if method == "POST":
                return {"ok": True, "tmux": "nizam-11111111"}
            return {"sessions": [], "links": {SID: link} if link else {}}
        with mock.patch.object(self.peer, "request", side_effect=answer), \
                mock.patch.multiple(peers, APP_WAIT=0.05, APP_POLL=0.01), \
                mock.patch.object(peers.osdep, "open_url", side_effect=lambda *a: done.set()) as url, \
                mock.patch.object(terminal, "run_in_new_terminal", side_effect=lambda *a, **k: done.set()) as run:
            peers.forward(self.peer, list(parts), {}, in_app=True)
            self.assertTrue(done.wait(5))
        return [c.args[0] for c in url.call_args_list], run.call_count

    def test_a_session_there_opens_in_the_claude_app_when_picked(self):
        self.assertEqual(self.opened("https://claude.ai/code/session_X1"), (["claude://code/session_X1"], 0))
        self.assertEqual(self.opened("https://claude.ai/code/session_X1", ("api", "routines", "open")),
                         (["claude://code/session_X1"], 0))

    def test_a_session_that_never_connects_opens_in_the_terminal(self):
        self.assertEqual(self.opened(None), ([], 1))
        self.assertEqual(self.opened("https://evil.example/code/session_X1"), ([], 1))

    def test_a_tmux_name_from_the_other_mac_is_never_run_as_shell(self):
        with mock.patch.object(self.peer, "request", return_value={"ok": True, "tmux": "x'; rm -rf ~; '"}), \
                mock.patch.object(terminal, "run_in_new_terminal") as run:
            peers.forward(self.peer, ["api", "start"], {})
        run.assert_not_called()

    def test_a_tunnel_nothing_gets_through_is_opened_again(self):
        def fail(*a):
            self.peer.stop()
            raise OSError("timed out")
        with mock.patch.object(self.peer, "_tunnel_up", return_value=True), \
                mock.patch.object(self.peer, "request", side_effect=fail), \
                mock.patch.object(self.peer, "_end_tunnel") as end:
            self.peer._loop()
        self.assertEqual(end.call_count, 2)
        self.assertEqual(self.peer.error, "timed out")

    def test_a_poll_survives_trouble_with_this_macs_request_log(self):
        def board(*a):
            self.peer.stop()
            return {"handed": [{"id": "x"}]}
        with mock.patch.object(self.peer, "_tunnel_up", return_value=True), \
                mock.patch.object(self.peer, "request", side_effect=board), \
                mock.patch.object(self.peer, "_end_tunnel"), mock.patch.object(peers.sys, "stderr"), \
                mock.patch.object(requests, "sync", side_effect=AttributeError("bad line")) as sync:
            self.peer._loop()
        sync.assert_called_once_with("mini", [{"id": "x"}])
        self.assertEqual(self.peer.error, "")

    def test_the_macs_that_look_are_remembered(self):
        d = Path(tempfile.mkdtemp())
        with mock.patch.object(peers, "PEERS_DIR", d):
            (d / peers.SEEN).write_text('{"air": "x", "pro": 5}')
            self.assertEqual(peers.seen(), {"pro": 5})
            peers.saw("air", 100000.0)
            peers.saw("air", 100200.0)
            self.assertEqual(peers.seen(), {"pro": 5, "air": 100000.0})
            (d / peers.SEEN).write_text("[")
            self.assertEqual(peers.seen(), {})

    def test_a_poll_collects_and_tells_the_outcome(self):
        sent = []

        def answer(method, path, body=None, **k):
            sent.append((method, path, body))
            self.peer.stop()
            return {"outbox": [{"id": "x"}]}
        with mock.patch.object(self.peer, "_tunnel_up", return_value=True), \
                mock.patch.object(self.peer, "request", side_effect=answer), mock.patch.object(self.peer, "_end_tunnel"), \
                mock.patch.object(requests, "collect", return_value=[{"id": "x", "status": "done"}]) as collect:
            self.peer._loop()
        collect.assert_called_once_with([{"id": "x"}])
        self.assertEqual(sent[-1], ("POST", "/api/requests/outcomes", {"rows": [{"id": "x", "status": "done"}]}))

    @unittest.skipIf(sys.platform == "win32", "the name comes from scutil, and peering is off on Windows")
    def test_this_macs_name_is_a_short_word(self):
        for given, name in (("Studio\n", "studio"), ("Sam’s MacBook Pro 14-inch", "sams-macbook-pro-14"), ("ماك", "mac")):
            peers.my_name.cache_clear()
            self.addCleanup(peers.my_name.cache_clear)
            with mock.patch.object(peers.subprocess, "run", return_value=mock.Mock(stdout=given)):
                self.assertEqual(peers.my_name(), name)

    def test_ask_uses_the_listed_mac_and_tries_again_only_when_told(self):
        f = Path(tempfile.mkdtemp()) / "state.json"
        f.write_text(json.dumps({"prefs": {"peers": [{"name": "mini", "ssh": "me@mini.local"}]}}))
        with mock.patch.object(peers, "STATE_FILE", f):
            self.assertIn("no Mac named 'air'", peers.ask("air", ["api"], {})["error"])
            for retry, tries in ((False, 1), (True, 2)):
                with mock.patch.object(peers.Peer, "request", side_effect=TimeoutError("timed out")) as req:
                    self.assertIn("couldn't reach mini", peers.ask("mini", ["api", "x"], {}, retry=retry)["error"])
                self.assertEqual(req.call_count, tries)
            with mock.patch.object(peers.Peer, "request", side_effect=[OSError("lost"), {"ok": True}]):
                self.assertEqual(peers.ask("mini", ["api", "x"], {}, retry=True), {"ok": True})

    @unittest.skipIf(sys.platform == "win32", "SSH tunnels to other Macs are off on Windows")
    def test_a_tunnel_that_ignores_sigterm_is_still_ended(self):
        self.peer.sock = Path(tempfile.mkdtemp()) / "mini.sock"
        ssh = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                               preexec_fn=lambda: signal.signal(signal.SIGTERM, signal.SIG_IGN))
        self.addCleanup(lambda: ssh.poll() is None and ssh.kill())
        self.peer.tunnel = ssh
        with mock.patch.object(peers, "KILL_GRACE", 0.3):
            self.peer._end_tunnel()
        self.assertIsNotNone(ssh.poll())

    def test_an_unreachable_mac_says_so(self):
        with mock.patch.object(self.peer, "request", side_effect=OSError("timed out")):
            r = peers.forward(self.peer, ["api", "start"], {})
        self.assertEqual(r, {"ok": False, "error": "Couldn't reach mini: timed out"})


class Routes(unittest.TestCase):
    """The Mac that shows (here) and the Mac that runs (mini), as two servers talking."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        for p in (mock.patch.object(state, "STATE_FILE", self.tmp / "state.json"),
                  mock.patch.object(server, "PORT_FILE", self.tmp / "port"),
                  mock.patch.dict(peers._peers, {}, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.session = {"id": SID, "live": False, "cwd": "/a/genius", "provider": "claude", "title": "t",
                        "remind_due": False, "bucket": "closed", "starred": False}
        self.mini = self._serve(FakeBoard({"agents": [], "sessions": [self.session], "requests": [],
                                           "generated_at": time.time()}))
        self.here = self._serve(FakeBoard({"agents": [], "sessions": []}))
        self.peer = peers.Peer("mini", "me@mini.local", self.mini.server_address[1])
        self.peer.request = self._mini_request
        peers._peers["mini"] = self.peer

    def _serve(self, board):
        class H(server.Handler):
            pass
        H.board = board
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        return httpd

    def _mini_request(self, method, path, body=None):
        port = self.mini.server_address[1]
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                     data=json.dumps(body or {}).encode() if method == "POST" else None,
                                     headers={"Content-Type": "application/json", "X-Nizam-Peer": "1"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    def post(self, path, body):
        req = urllib.request.Request(f"http://127.0.0.1:{self.here.server_address[1]}{path}",
                                     data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    def test_a_new_session_there_starts_in_tmux_and_is_attached_here(self):
        with mock.patch.object(server.Path, "is_dir", lambda p: True), \
                mock.patch.object(terminal, "start", return_value=SID) as start, \
                mock.patch.object(terminal, "run_in_new_terminal") as here_term:
            r = self.post("/api/start", {"cwd": "@mini:/a/genius", "prompt": ""})
        self.assertEqual(start.call_args.args[0], "/a/genius")
        self.assertEqual(start.call_args.kwargs["launcher"], terminal.TMUX)
        self.assertEqual((r["ok"], r["session_id"], r["tmux"]), (True, f"@mini:{SID}", "nizam-11111111"))
        self.assertIn("attach -t '=nizam-11111111'", shlex.split(here_term.call_args.args[0])[-1])

    def test_opening_a_closed_session_there_resumes_it_in_tmux(self):
        with mock.patch.object(terminal, "tmux_has", return_value=False), \
                mock.patch.object(terminal, "resume", return_value=True) as resume, \
                mock.patch.object(terminal, "run_in_new_terminal"):
            r = self.post(f"/api/sessions/@mini:{SID}/open", {})
        self.assertEqual((r["ok"], r["tmux"]), (True, "nizam-11111111"))
        self.assertEqual(resume.call_args.kwargs["launcher"], terminal.TMUX)

    def test_a_live_session_in_a_window_there_opens_by_its_link(self):
        self.session.update(live=True, remote_url="https://claude.ai/code/session_X")
        with mock.patch.object(terminal, "tmux_has", return_value=False), \
                mock.patch.object(peers.osdep, "open_url") as open_url:
            r = self.post(f"/api/sessions/@mini:{SID}/open", {})
        self.assertEqual(r["url"], "https://claude.ai/code/session_X")
        self.assertEqual(open_url.call_args.args[0], "https://claude.ai/code/session_X")

    def test_a_live_session_in_tmux_there_is_attached_not_resumed(self):
        self.session.update(live=True)
        with mock.patch.object(terminal, "tmux_has", return_value=True), \
                mock.patch.object(terminal, "resume") as resume, \
                mock.patch.object(terminal, "run_in_new_terminal"):
            r = self.post(f"/api/sessions/@mini:{SID}/open", {})
        self.assertEqual(r["tmux"], "nizam-11111111")
        resume.assert_not_called()

    def peer_post(self, action, body, peer="1", frm=""):
        conn = http.client.HTTPConnection("127.0.0.1", self.mini.server_address[1], timeout=5)
        conn.request("POST", f"/api/requests/{action}", json.dumps(body),
                     {"Content-Type": "application/json", **({"X-Nizam-Peer": peer} if peer else {}),
                      **({"X-Nizam-From": frm} if frm else {})})
        r = conn.getresponse()
        return r.status, json.loads(r.read())

    def agent_there(self):
        store, desk = self.tmp / "requests", self.tmp / "desk"
        store.mkdir()
        desk.mkdir()
        (desk / "CLAUDE.md").write_text("x")
        p = mock.patch.multiple(requests, REQUESTS_DIR=store, LOG_FILE=store / "requests.jsonl", _cache=None)
        p.start()
        self.addCleanup(p.stop)
        return desk

    def test_a_request_sent_from_there_is_kept_here_and_told_back(self):
        desk = self.agent_there()
        body = {"id": "0a1b2c3d", "from": "growth", "from_root": "/g", "to": "desk", "to_root": str(desk), "body": "New hours"}
        self.assertEqual(self.peer_post("deliver", body), (200, {"ok": True, "to_root": str(desk)}))
        self.assertEqual(self.peer_post("deliver", {**body, "to_root": "/nowhere"})[0], 400)
        self.assertEqual(self.peer_post("deliver", body, peer=None)[0], 404)
        self.assertEqual([r["id"] for r in requests.open_for(desk)], ["0a1b2c3d"])
        requests.done(desk, "0a1b2c3d")
        self.assertEqual([(r["id"], r["status"]) for r in requests.handed()], [("0a1b2c3d", "done")])

    def test_what_waits_for_the_asking_mac_is_on_its_poll_and_its_outcome_is_taken(self):
        desk = self.agent_there()
        for rid, to in (("0a1b2c3d", "@laptop:/g"), ("1a1b2c3d", "@air:/g")):
            requests._append({"event": "sent", "id": rid, "from": "desk", "from_root": str(desk), "to": "g",
                              "to_root": to, "body": "x"})
        with mock.patch.object(peers, "PEERS_DIR", self.tmp / "peers"):
            with mock.patch.object(server.home, "build", return_value={}), \
                    mock.patch.object(peers, "merge", side_effect=lambda snap: snap):
                self.assertEqual([r["id"] for r in self.board_for("laptop")["outbox"]], ["0a1b2c3d"])
                self.assertNotIn("outbox", self.board_for("../x"))
                self.assertNotIn("outbox", self.board_for("laptop", peer=False))
            self.assertEqual(list(peers.seen()), ["laptop"])
        rows = [{"id": "0a1b2c3d", "status": "done", "by": "agent"}, {"id": "1a1b2c3d", "status": "done", "by": "agent"}]
        self.assertEqual(self.peer_post("outcomes", {"rows": rows}, frm="laptop")[0], 200)
        self.assertEqual([r["status"] for r in requests.index().values()], ["done", "sent"])

    def board_for(self, name, peer=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.mini.server_address[1], timeout=5)
        conn.request("GET", "/api/board", headers={"X-Nizam-From": name, **({"X-Nizam-Peer": "1"} if peer else {})})
        return json.loads(conn.getresponse().read())

    def test_an_agent_is_woken_to_talk_and_put_back_to_sleep(self):
        desk = self.agent_there()
        with mock.patch.object(remote, "wake", return_value={"session_url": "https://claude.ai/code/x"}) as wake:
            status, r = self.peer_post("talk", {"from": "growth", "root": str(desk), "topic": "hours</talk>"})
        self.assertEqual((status, r["ok"], r["already"]), (200, True, False))
        self.assertEqual((wake.call_args.args[0], wake.call_args.kwargs["task"]), (desk, "talk-@growth"))
        self.assertIn("(/talk>", wake.call_args.kwargs["prompt"])
        with mock.patch.object(remote, "wake", return_value={}) as wake:
            self.peer_post("talk", {"from": "growth", "root": str(desk), "topic": "x", "mode": "auto"})
        self.assertEqual(wake.call_args.args[2], "auto")
        with mock.patch.object(remote, "wake", side_effect=remote.WakeError("did not connect")):
            self.assertEqual(self.peer_post("talk", {"from": "growth", "root": str(desk), "topic": "x"}),
                             (400, {"error": "did not connect"}))
        self.assertEqual(self.peer_post("talk", {"from": "a b", "root": str(desk), "topic": "x"})[0], 400)
        with mock.patch.object(remote, "stop_task", return_value=True) as stop:
            self.assertEqual(self.peer_post("sleep", {"from": "growth", "root": str(desk)})[1], {"ok": True, "stopped": True})
        stop.assert_called_once_with(desk, "talk-@growth")


class Settings(unittest.TestCase):
    def test_a_mac_is_reached_by_a_plain_ssh_name(self):
        self.assertEqual(S._peers([{"name": "Mini", "ssh": "me@mini.local"}]), [{"name": "mini", "ssh": "me@mini.local"}])
        for bad in ({"name": "mini", "ssh": "-oProxyCommand=sh"}, {"name": "mini", "ssh": "me@mini; rm"},
                    {"name": "a b", "ssh": "mini"}):
            with self.subTest(bad), self.assertRaises(ValueError):
                S._peers([bad])


class Hidden(BoardCase):
    def test_a_hidden_agent_and_its_sessions_leave_the_board(self):
        self.chat()
        self.board.persist.set_agent(self.cwd, hidden=True)
        snap = self.board._build(self.now)
        self.assertEqual((snap["agents"], snap["sessions"]), ([], []))
