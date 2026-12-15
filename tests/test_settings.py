import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import sys

import fixtures  # noqa: F401  (puts the repo on sys.path)
from urllib.parse import parse_qs, urlparse

from nizam import providers, server, settings as S, state, telegram as T, terminal


class Board:
    def __init__(self):
        self.persist = state.Persisted()
        self.invalidated = 0

    def invalidate(self):
        self.invalidated += 1

    def snapshot(self):
        return {"agents": [], "sessions": []}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.login = False
        for p in (mock.patch.object(state, "STATE_FILE", self.tmp / "state.json"),
                  mock.patch.object(S, "STATE_FILE", self.tmp / "state.json"),
                  mock.patch.object(T, "CONFIG_FILE", self.tmp / "telegram.json"),
                  mock.patch.object(T, "NIZAM_DIR", self.tmp),
                  mock.patch.object(S, "login_enabled", lambda: self.login),
                  mock.patch.object(S, "set_login", lambda on: setattr(self, "login", on)),
                  mock.patch.object(S, "app_running", lambda: True),
                  mock.patch.object(S.update, "poll", lambda: {"current": "v0.2.5", "latest": None})):
            p.start()
            self.addCleanup(p.stop)
        self.board = Board()


class Settings(Case):
    def test_defaults(self):
        s = S.read(self.board)
        self.assertEqual((s["app"]["login"], s["app"]["badge"], s["app"]["launcher"], s["followups"]["hour"]),
                         (False, True, "Terminal", "10:00"))
        self.assertEqual((s["telegram"]["bot"], s["telegram"]["notify"], s["telegram"]["away_minutes"]),
                         (None, "off", 5))

    def test_the_morning_sweep_is_off_until_turned_on_and_checks_its_times(self):
        self.assertEqual({k: v for k, v in S.read(self.board)["sweep"].items() if k != "day_names"},
                         {"on": False, "sweep_at": "06:45", "sweep_back": "11:00", "sweep_days": [5, 6, 0, 1, 2, 3],
                          "sweep_keep": 3})
        S.apply(self.board, {"sweep": True, "sweep_at": "7am", "sweep_back": "10:30", "sweep_days": [6, 0, 0],
                             "sweep_keep": "2"})
        p = self.board.persist.data["prefs"]
        self.assertEqual((p["sweep"], p["sweep_at"], p["sweep_back"], p["sweep_days"], p["sweep_keep"]),
                         (True, "07:00", "10:30", [0, 6], 2))
        with self.assertRaisesRegex(ValueError, "before parked sessions come back"):
            S.apply(self.board, {"sweep_back": "06:00"})
        with self.assertRaisesRegex(ValueError, "weekdays"):
            S.apply(self.board, {"sweep_days": [7]})

    @unittest.skipIf(sys.platform == "win32", "Ghostty is a macOS launcher")
    def test_changes_land_where_their_owners_keep_them(self):
        T.save_config({"token": "TOKEN", "bot": "nizam_bot", "users": [1]})
        S.apply(self.board, {"launcher": "Ghostty", "followup_hour": "8pm", "login": True,
                             "notify": "away", "away_minutes": "10", "idle_hours": 0, "start_mode": "plan"})
        self.assertEqual(tuple(self.board.persist.data["prefs"][k] for k in ("launcher", "followup_hour", "start_mode")),
                         ("Ghostty", "20:00", "plan"))
        self.assertTrue(self.login)
        cfg = T.load_config()
        self.assertEqual((cfg["notify"], cfg["away_minutes"], cfg["idle_hours"], cfg["token"]),
                         ("away", 10, 0, "TOKEN"))
        self.assertEqual(S.read(self.board)["telegram"]["paired"], 1)

    def test_sessions_on_other_macs_open_in_the_terminal_until_changed(self):
        self.assertEqual(S.read(self.board)["peers"]["open"], "terminal")
        S.apply(self.board, {"peer_open": "claude"})
        self.assertEqual(S.read(self.board)["peers"]["open"], "claude")

    def test_bad_values_are_refused(self):
        for change in ({"launcher": "Hyper"}, {"followup_hour": "teatime"}, {"start_mode": "yolo"},
                       {"idle_hours": -1}, {"peer_open": "safari"}, {"nope": 1}):
            with self.subTest(change=change):
                self.assertRaises(ValueError, S.apply, self.board, change)

    def test_messaging_needs_the_bot_but_the_start_mode_does_not(self):
        self.assertRaisesRegex(ValueError, "Connect the Telegram bot", S.apply, self.board, {"notify": "always"})
        S.apply(self.board, {"start_mode": "default"})
        self.assertFalse(T.CONFIG_FILE.exists())
        self.assertEqual((S.start_mode(), S.read(self.board)["app"]["start_mode"]), ("default", "default"))

    def test_the_start_mode_falls_back_to_where_older_versions_kept_it(self):
        self.assertEqual(S.start_mode(), "acceptEdits")
        T.save_config({"permission_mode": "auto"})
        self.assertEqual(S.start_mode(), "auto")
        T.save_config({"token": "TOKEN", "users": [1], "permission_mode": "plan"})
        T.disconnect()
        self.assertEqual((T.load_config(), S.start_mode()), ({"permission_mode": "plan"}, "plan"))
        S.apply(self.board, {"start_mode": "default"})
        self.assertEqual(S.start_mode(), "default")

    def test_a_mode_another_mac_passes_along_wins_unless_it_is_unknown(self):
        S.apply(self.board, {"start_mode": "plan"})
        self.assertEqual((S.mode_or_mine("auto"), S.mode_or_mine("bypassPermissions"), S.mode_or_mine(None)),
                         ("auto", "plan", "plan"))

    def test_phone_reach_is_on_until_turned_off(self):
        prefs = self.board.persist.data["prefs"]
        self.assertTrue(S.read(self.board)["app"]["remote_control"])
        self.assertEqual(terminal.remote_for(prefs, "Ops"), "Ops")
        S.apply(self.board, {"remote_control": False})
        self.assertFalse(S.read(self.board)["app"]["remote_control"])
        self.assertIsNone(terminal.remote_for(prefs, "Ops"))
        self.assertRaises(ValueError, S.apply, self.board, {"remote_control": "yes"})

    @unittest.skipIf(sys.platform == "win32", "Ghostty is a macOS launcher")
    def test_the_claude_app_keeps_the_terminal_it_replaces(self):
        S.apply(self.board, {"launcher": "Ghostty"})
        S.apply(self.board, {"launcher": "Claude"})
        s = S.read(self.board)["app"]
        self.assertEqual((s["launcher"], s["terminal"]), ("Claude", "Ghostty"))
        S.apply(self.board, {"terminal": "Terminal"})
        self.assertEqual(terminal.terminal_for(self.board.persist.data["prefs"]), "Terminal")
        self.assertRaises(ValueError, S.apply, self.board, {"terminal": "Claude"})


class DesktopLaunch(unittest.TestCase):
    def test_url_carries_folder_and_prompt(self):
        url = providers.get("claude").desktop_new_url("/Users/me/work/my app", "راجع & أرسل")
        u = urlparse(url)
        self.assertEqual((u.scheme, u.netloc, u.path), ("claude", "code", "/new"))
        self.assertEqual(parse_qs(u.query), {"folder": ["/Users/me/work/my app"], "q": ["راجع & أرسل"],
                                             "source": ["nizam"]})
        self.assertNotIn("q=", providers.get("claude").desktop_new_url("/w"))

    def test_start_opens_the_app_instead_of_a_terminal(self):
        with mock.patch.object(terminal.osdep, "open_url") as open_url, \
                mock.patch.object(terminal, "run_in_new_terminal") as term:
            self.assertIsNone(terminal.start("/w", "hi", launcher="Claude"))
            self.assertTrue(open_url.call_args.args[0].startswith("claude://code/new?folder=%2Fw&q=hi"))
            term.assert_not_called()


class Routes(Case):
    def setUp(self):
        super().setUp()
        with mock.patch.object(server, "PORT_FILE", self.tmp / "port"):
            self.httpd = server.make_server(self.board, 0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def call(self, path, body=None):
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    @unittest.skipIf(sys.platform == "win32", "Ghostty is a macOS launcher")
    def test_read_and_change(self):
        code, s = self.call("/api/settings")
        self.assertEqual((code, s["app"]["launcher"]), (200, "Terminal"))
        code, r = self.call("/api/settings", {"launcher": "Ghostty"})
        self.assertEqual((code, r["settings"]["app"]["launcher"]), (200, "Ghostty"))
        code, r = self.call("/api/settings", {"followup_hour": "teatime"})
        self.assertEqual(code, 400)
        self.assertTrue(r["error"][0].isupper())

    def test_pair_and_disconnect(self):
        code, r = self.call("/api/settings/telegram-pair", {"code": "NOPE00"})
        self.assertEqual((code, r["error"]), (400, "No bot is set up; run: nizam telegram setup <token>"))
        T.save_config({"token": "TOKEN", "bot": "nizam_bot"})
        code, r = self.call("/api/settings/telegram-disconnect", {})
        self.assertEqual((code, r["settings"]["telegram"]["bot"]), (200, None))
        self.assertFalse(T.CONFIG_FILE.exists())

    def test_opening_a_routine_run_takes_it_off_your_plate(self):
        run = {"run_id": "2", "session_id": "abc"}
        routine = {"id": "r:daily", "cwd": "/w", "failing": False, "attention": run, "last": {**run, "run_id": "3"}}
        session = {"id": "abc", "live": True}
        self.board.snapshot = lambda: {"agents": [], "sessions": [session], "routines": [routine]}
        with mock.patch.object(terminal, "open_session", return_value=True) as focus, \
                mock.patch.object(terminal, "resume", return_value=True) as resume:
            self.call("/api/routines/open", {"id": "r:daily"})
            self.assertEqual(self.board.persist.data.get("routine_acks"), None)
            self.call("/api/routines/open", {"id": "r:daily", "run": "attention"})
            self.assertEqual(self.board.persist.data["routine_acks"], {"daily": "2"})
            session["live"] = False
            self.call("/api/routines/open", {"id": "r:daily"})
        self.assertEqual((focus.call_count, resume.call_count), (2, 1))


if __name__ == "__main__":
    unittest.main()
