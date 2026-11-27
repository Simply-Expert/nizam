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

from nizam import home, peers, server, settings as S, state, terminal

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
        self.mini = self._serve(FakeBoard({"agents": [], "sessions": [self.session]}))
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
                mock.patch.object(peers.subprocess, "Popen") as popen:
            r = self.post(f"/api/sessions/@mini:{SID}/open", {})
        self.assertEqual(r["url"], "https://claude.ai/code/session_X")
        self.assertEqual(popen.call_args.args[0], ["open", "https://claude.ai/code/session_X"])

    def test_a_live_session_in_tmux_there_is_attached_not_resumed(self):
        self.session.update(live=True)
        with mock.patch.object(terminal, "tmux_has", return_value=True), \
                mock.patch.object(terminal, "resume") as resume, \
                mock.patch.object(terminal, "run_in_new_terminal"):
            r = self.post(f"/api/sessions/@mini:{SID}/open", {})
        self.assertEqual(r["tmux"], "nizam-11111111")
        resume.assert_not_called()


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
