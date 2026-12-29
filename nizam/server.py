"""Local HTTP server: JSON API + the static board UI. Binds 127.0.0.1 only."""
from __future__ import annotations

import json
import mimetypes
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import autorun, home, osdep, peers, reminders, routines, selfstart, settings, sweep, telegram, terminal, timed, triage
from .agents import display_path, load_agent
from .paths import PORT_FILE, ensure_dirs
from .state import LOOKBACK, Board

UI_DIR = Path(__file__).parent / "ui"
DEFAULT_PORT = 7331


class Handler(BaseHTTPRequestHandler):
    board: Board

    def log_message(self, fmt, *args):
        pass

    def handle_one_request(self):
        start = time.monotonic()
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            # The caller stopped waiting; a slow board build is the usual reason.
            sys.stderr.write(f"server: {getattr(self, 'command', '')} {getattr(self, 'path', '')} "
                             f"gave up waiting after {time.monotonic() - start:.1f}s\n")

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path):
        if not path.is_file():
            return self._json({"error": "not found"}, 404)
        data = path.read_bytes()
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return {}

    def _local(self, post: bool = False) -> bool:
        """Refuse other sites: a web page can reach 127.0.0.1, directly or through a DNS-rebound name."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host", "") not in hosts:
            return False
        if not post:
            return True
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {f"http://{h}" for h in hosts}:
            return False
        # A JSON content type forces a CORS preflight, which is never answered.
        return self.headers.get("Content-Type", "").split(";")[0].strip().lower() == "application/json"

    def _peer(self) -> bool:
        """Asked by another Mac's Nizam through its SSH tunnel: sessions start in tmux for it to attach to."""
        return self.headers.get("X-Nizam-Peer") == "1"

    def _from(self) -> str:
        """The name the asking Mac goes by, or "" from one too old to say."""
        name = self.headers.get("X-Nizam-From") or ""
        return name if self._peer() and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,19}", name) else ""

    def _attach(self, s: dict | None, session_id: str, cwd: str, prefs: dict) -> dict:
        """How the other Mac reaches a session here: a tmux session to attach to, or the Claude app's link."""
        name = terminal.tmux_name(session_id)
        live = bool(s and s["live"])
        if terminal.tmux_has(name):
            if live:
                return {"ok": True, "tmux": name}
            terminal.tmux_kill(name)
        elif live:
            if s and s.get("remote_url"):
                return {"ok": True, "url": s["remote_url"]}
            return {"ok": False, "error": "It is open in a window on that Mac"}
        if terminal.resume(session_id, cwd, launcher=terminal.TMUX, provider=s and s["provider"],
                           remote=terminal.remote_for(prefs, s["title"] if s else "")):
            return {"ok": True, "tmux": name}
        return {"ok": False, "error": "Couldn't start it in tmux on that Mac; is tmux installed there?"}

    def _other_mac(self, action: str, body: dict):
        """What another Mac asks of this one: keep a request or drop it, hear how some ended, wake an agent, let it sleep."""
        from . import remote, requests
        try:
            if action == "deliver":
                ev = requests.deliver(body)
                self.board.invalidate()
                return self._json({"ok": True, "to_root": ev["to_root"]})
            if action == "withdraw":
                requests.withdraw_remote(str(body.get("id") or ""), str(body.get("from_root") or ""))
                self.board.invalidate()
                return self._json({"ok": True})
            if action == "outcomes":
                requests.sync(self._from(), body.get("rows"))
                self.board.invalidate()
                return self._json({"ok": True})
            me = str(body.get("from") or "")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", me):
                return self._json({"error": "the request is malformed"}, 400)
            root = requests.remote_root(str(body.get("root") or ""))
            if action == "sleep":
                return self._json({"ok": True, "stopped": remote.stop_task(root, f"talk-@{me}")})
            topic = requests.clean(str(body.get("topic") or ""))
            if not topic:
                return self._json({"error": "the topic is empty"}, 400)
            name = next((a["display_name"] for a in self.board.snapshot()["agents"] if a["root"] == str(root)), root.name)
            rec = remote.wake(root, name, settings.mode_or_mine(body.get("mode")), task=f"talk-@{me}",
                              prompt=requests.talk_prompt(me, topic), title=f"talk with {me}")
            return self._json({"ok": True, "already": bool(rec.get("already")), "session_url": rec.get("session_url")})
        except (requests.Refused, remote.WakeError) as e:
            return self._json({"error": str(e)}, 400)

    def _session(self, sid: str) -> dict | None:
        return next((s for s in self.board.snapshot()["sessions"] if s["id"] == sid), None)

    def do_GET(self):
        if not self._local():
            return self._json({"error": "forbidden"}, 403)
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._file(UI_DIR / "index.html")
        if u.path == "/api/board":
            if self._peer():
                from . import requests
                snap = {**self.board.snapshot(), "handed": requests.handed()}
                if mac := self._from():
                    peers.saw(mac)
                    snap["outbox"] = requests.outbox(mac)
            else:
                snap = peers.merge(self.board.snapshot())
            t = triage.get()
            view = t.view(snap) if t else {"enabled": False}
            now = snap["generated_at"]
            return self._json({**snap, "triage": view, "start_mode": settings.start_mode(),
                               "home": home.build(snap, view, routines.runs_since(now - home.RECENT_SECS), now,
                                                  [] if self._peer() else peers.recents(now))})
        if u.path == "/api/settings":
            return self._json(settings.read(self.board))
        if u.path.startswith("/api/agents/areas"):
            from urllib.parse import parse_qs
            root = parse_qs(u.query).get("root", [""])[0]
            if not root:
                return self._json({"error": "root required"}, 400)
            return self._json(load_agent(Path(root)).to_dict())
        if u.path.startswith("/static/"):
            rel = u.path[len("/static/"):]
            target = (UI_DIR / rel).resolve()
            if UI_DIR.resolve() not in target.parents:
                return self._json({"error": "forbidden"}, 403)
            return self._file(target)
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._local(post=True):
            return self._json({"error": "forbidden"}, 403)
        u = urlparse(self.path)
        parts = [p for p in u.path.split("/") if p]
        body = self._body()
        b = self.board
        prefs = b.persist.data["prefs"]
        launcher = prefs.get("launcher", "Terminal")
        term = terminal.terminal_for(prefs)
        peer = self._peer()
        if peer:
            launcher = term = terminal.TMUX
        elif fwd := peers.route(parts, body):
            if fwd[1] in (["api", "agents", "wake"], ["api", "start"]):
                fwd[2].setdefault("permission_mode", settings.start_mode())
            return self._json(peers.forward(*fwd, launcher=term, in_app=prefs.get("peer_open") == "claude"))

        if parts[:2] == ["api", "sessions"] and len(parts) == 4:
            sid, action = parts[2], parts[3]
            s = self._session(sid)
            if not s:
                return self._json({"error": "unknown session"}, 404)
            if action == "done":
                b.persist.mark_done(sid, by="user")
            elif action == "reopen":
                b.persist.reopen(sid)
            elif action == "rename":
                b.persist.rename(sid, str(body.get("name", "")))
            elif action == "star":
                b.persist.star(sid, not s["starred"] if body.get("on") is None else bool(body["on"]))
            elif action == "remind":
                now = time.time()
                try:
                    at = reminders.parse(str(body.get("when", "")), now)
                except ValueError as e:
                    return self._json({"error": str(e)[:1].upper() + str(e)[1:]}, 400)
                if at is not None and at > s["last_activity"] + LOOKBACK - 3600:
                    return self._json({"error": "This session leaves the board before then; add a follow-up instead"}, 400)
                if at is not None and s["bucket"] == "done":
                    b.persist.reopen(sid)
                closing = None
                if at is not None and body.get("close") and s["live"] and s["pid"]:
                    if not terminal.closable(s["pid"]):
                        closing = "no"
                    else:
                        closing = "now" if s["bucket"] in ("inbox", "later") else "after_turn"
                b.persist.remind(sid, at, close=closing in ("now", "after_turn"))
                b.invalidate()
                return self._json({"ok": True, "at": at, "label": at and reminders.label(at, now),
                                   "spoken": at and reminders.spoken(at, now), "closing": closing})
            elif action == "open" and peer:
                r = self._attach(s, sid, s["cwd"], prefs)
                if r["ok"] and s["remind_due"]:
                    b.persist.remind(sid, None)
                b.invalidate()
                return self._json(r)
            elif action == "open":
                ok = terminal.open_session(s, term, bool(body.get("paste")), terminal.remote_for(prefs))
                if ok and s["remind_due"]:
                    b.persist.remind(sid, None)
                b.invalidate()
                return self._json({"ok": ok})
            else:
                return self._json({"error": "unknown action"}, 400)
            b.invalidate()
            return self._json({"ok": True})

        if parts == ["api", "links", "set"]:
            try:
                r = autorun.set_rule(str(body.get("id") or ""), body.get("level"), body.get("limit"))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            b.invalidate()
            return self._json({"ok": True, **r})

        if parts in (["api", "links", "remove"], ["api", "links", "restore"]):
            try:
                (autorun.remove if parts[2] == "remove" else autorun.restore)(str(body.get("id") or ""))
            except (OSError, ValueError) as e:
                return self._json({"error": str(e)}, 400)
            b.invalidate()
            return self._json({"ok": True})

        if parts == ["api", "links", "pause"]:
            on = bool(body.get("on"))
            missed = autorun.pause(on) if peer else autorun.pause_everywhere(on)
            b.invalidate()
            return self._json({"ok": True, "missed": missed or []})

        if parts == ["api", "sweep", "run"]:
            sw = sweep.get()
            if not sw:
                return self._json({"error": "The sweep is not running in this Nizam"}, 503)
            r = sw.run(dry=bool(body.get("dry")))
            return self._json(r, 409 if r.get("error") else 200)

        if parts == ["api", "triage", "apply"]:
            t = triage.get()
            if t:
                t.apply()
            return self._json({"ok": bool(t)})

        if parts == ["api", "start"]:
            cwd = str(body.get("cwd") or "")
            if not cwd or not Path(cwd).is_dir():
                return self._json({"error": "cwd must be an existing folder"}, 400)
            if body.get("worktree") and not terminal.git_root(cwd):
                return self._json({"error": "Not a git repository, so no worktree can be created"}, 400)
            fu = next((f for f in b.snapshot().get("followups", []) if f["id"] == body.get("followup")), None)
            auto = fu and b.persist.data.get("followup_auto", {}).get(fu["id"])
            if fu and not b.persist.arm_followup(fu["id"], None):
                return self._json({"error": "It is starting by itself right now"}, 400)
            sid = terminal.start(cwd, prompt=str(body.get("prompt") or ""),
                                 permission_mode=settings.mode_or_mine(body.get("permission_mode")),
                                 worktree=bool(body.get("worktree")), paste_only=bool(body.get("paste")),
                                 launcher=term if body.get("worktree") else launcher,
                                 remote=terminal.remote_for(prefs, str(body.get("title") or "")))
            if auto and not sid and launcher != terminal.DESKTOP:
                b.persist.arm_followup(fu["id"], auto)
            b.persist.set_pref("last_start", {"cwd": cwd, "at": time.time()})
            if sid and body.get("title"):
                b.persist.rename(sid, str(body["title"]))
            if sid and fu:
                b.persist.link_followup(fu["id"], fu["agent"], sid)
                b.invalidate()
            if peer:
                return self._json({"ok": bool(sid), "session_id": sid, "tmux": sid and terminal.tmux_name(sid),
                                   **({} if sid else {"error": "Couldn't start it in tmux on that Mac"})})
            return self._json({"ok": True, "session_id": sid})

        if parts == ["api", "followups", "auto"]:
            fid = str(body.get("id") or "")
            if body.get("off"):
                if not b.persist.arm_followup(fid, None):
                    return self._json({"error": "It is starting by itself right now"}, 400)
                b.invalidate()
                return self._json({"ok": True})
            try:
                f = selfstart.arm(b, fid, str(body.get("session") or ""), str(body.get("said") or ""),
                                  str(body.get("rule") or ""))
            except selfstart.Refused as e:
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True, "title": f["title"], "starts": reminders.spoken(f["at"], time.time())})

        if parts == ["api", "sessions", "done-all"]:
            want_agent = body.get("agent")
            want_area = body.get("area")
            n = 0
            for s in b.snapshot()["sessions"]:
                if s["bucket"] != "closed":
                    continue
                if want_agent and s["agent"] != want_agent:
                    continue
                if want_area and not (s["area"] and (s["area"] == want_area or s["area"].startswith(want_area + "/"))):
                    continue
                b.persist.mark_done(s["id"], by="user")
                n += 1
            b.invalidate()
            return self._json({"ok": True, "marked": n})

        if parts == ["api", "agents", "set"]:
            root = str(body.get("root") or "")
            if not root:
                return self._json({"error": "root required"}, 400)
            fields = {}
            if "name" in body:
                fields["name"] = str(body["name"]).strip()[:60]
            if "pinned" in body:
                fields["pinned"] = bool(body["pinned"])
            if "hidden" in body:
                fields["hidden"] = bool(body["hidden"]) or None
            b.persist.set_agent(root, **fields)
            b.invalidate()
            return self._json({"ok": True})

        if parts[:2] == ["api", "agents"] and parts[2:] in (["wake"], ["sleep"]):
            from . import remote
            a = next((x for x in b.snapshot()["agents"] if x["root"] == body.get("root")), None)
            if not a:
                return self._json({"error": "unknown agent"}, 404)
            if parts[2] == "sleep":
                stopped = remote.stop(Path(a["root"]))
                b.invalidate()
                return self._json({"ok": True, "stopped": stopped})
            mode = settings.mode_or_mine(body.get("permission_mode"))
            try:
                rec = remote.wake(Path(a["root"]), a["display_name"], mode)
            except remote.WakeError as e:
                return self._json({"error": str(e)}, 400)
            b.invalidate()
            return self._json({"ok": True, "already": bool(rec.get("already")),
                               "session_url": rec.get("session_url"), "page_url": rec.get("page_url")})

        if parts == ["api", "groups"]:
            b.persist.set_groups(body.get("groups"))
            b.invalidate()
            return self._json({"ok": True, "groups": b.persist.data["groups"]})

        if parts == ["api", "agents", "order"]:
            b.persist.set_agent_order(list(body.get("roots") or []))
            b.invalidate()
            return self._json({"ok": True})

        if parts[:2] == ["api", "routines"] and len(parts) == 3:
            r = next((x for x in b.snapshot()["routines"] if x["id"] == body.get("id")), None)
            if not r:
                return self._json({"error": "unknown routine"}, 404)
            if parts[2] == "run":
                if r["status"] == "running":
                    return self._json({"error": "This routine is already running"}, 409)
                routines.ROUTINES_DIR.mkdir(parents=True, exist_ok=True)
                with open(routines.RUNNER_LOG, "ab") as log:
                    subprocess.Popen([sys.executable, "-X", "utf8", "-m", "nizam", "run", r["file"]], cwd=str(routines.SRC_ROOT),
                                     env=terminal.clean_env(), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     **osdep.BACKGROUND)
            elif parts[2] == "sync":
                msgs = routines.sync([Path(r["agent"])])
                b.invalidate()
                return self._json({"ok": not any(m.startswith("!") for m in msgs), "messages": msgs})
            elif parts[2] == "ack" and (seen := [x["run_id"] for x in (r["attention"], r["failing"] and r["last"]) if x]):
                # Only what is on show: a run still going may yet find something nobody has seen.
                b.persist.ack_routine(r["id"][2:], max(seen))
            elif parts[2] == "open" and (run := r["attention"] if body.get("run") == "attention" else r["last"]) \
                    and run["session_id"]:
                s = self._session(run["session_id"])
                res: dict = {}
                if peer:
                    res = self._attach(s, run["session_id"], r["cwd"], prefs)
                    ok = res["ok"]
                elif s and s["live"]:
                    ok = terminal.open_session(s, term, bool(body.get("paste")), terminal.remote_for(prefs))
                else:
                    ok = terminal.resume(run["session_id"], r["cwd"], bool(body.get("paste")), term)
                # Once you are in the run's session, the routine no longer waits on you; the session does.
                if ok and run["run_id"] in {r["attention"] and r["attention"]["run_id"],
                                            r["failing"] and r["last"]["run_id"]}:
                    b.persist.ack_routine(r["id"][2:], run["run_id"])
                    b.invalidate()
                return self._json(res if peer else {"ok": ok})
            else:
                return self._json({"error": "unknown action"}, 400)
            b.invalidate()
            return self._json({"ok": True})

        if peer and parts[:2] == ["api", "requests"] and parts[2:] in (["deliver"], ["withdraw"], ["outcomes"], ["talk"], ["sleep"]):
            return self._other_mac(parts[2], body)

        if parts[:2] == ["api", "requests"] and len(parts) == 3:
            from . import requests
            q = next((x for x in b.snapshot()["requests"] if x["id"] == body.get("id")), None)
            r = requests.index().get(q["rid"]) if q else None
            if not r:
                return self._json({"error": "unknown request"}, 404)
            if q["kind"] == "request" and r["status"] == "withdrawn":
                b.invalidate()
                return self._json({"error": "The agent that sent this has withdrawn it"}, 400)
            if q["kind"] == "reply" and parts[2] == "start":
                if not Path(r["from_root"]).is_dir():
                    return self._json({"error": "That agent's folder is missing"}, 400)
                text = requests.clean(str(body["body"])) if "body" in body else r["note"]
                if not text:
                    return self._json({"error": "The note is empty; dismiss it instead"}, 400)
                sid = terminal.start(r["from_root"], prompt=requests.reply_prompt(r, text), permission_mode="plan",
                                     paste_only=bool(body.get("paste")), launcher=term,
                                     remote=terminal.remote_for(prefs, f"Reply from {r['to']}: {q['title']}"[:90]))
                requests.set_reply(r["id"], "started", session_id=sid, **({"edited": text} if text != r["note"] else {}))
                if sid:
                    b.persist.rename(sid, f"Reply from {r['to']}: {q['title']}"[:90])
                b.invalidate()
                return self._json({"ok": True, "session_id": sid, **({"tmux": sid and terminal.tmux_name(sid)} if peer else {})})
            if q["kind"] == "reply" and parts[2] == "dismiss":
                requests.set_reply(r["id"], "dismissed")
                b.invalidate()
                return self._json({"ok": True})
            if parts[2] == "open" and r.get("session_id") and (r.get("run") or {}).get("log"):
                if autorun.running(r):
                    return self._json({"error": "It is still running; wait until it ends"}, 409)
                s = self._session(r["session_id"])
                if peer:
                    res = self._attach(s, r["session_id"], r["to_root"], prefs)
                elif s and s["live"]:
                    res = {"ok": bool(terminal.open_session(s, term, False, terminal.remote_for(prefs)))}
                else:
                    res = {"ok": bool(terminal.resume(r["session_id"], r["to_root"], False, term))}
                if res["ok"] and q.get("stuck"):
                    # In your hands now: the session waits on you, not the request.
                    requests.set_run(r["id"], state="taken")
                    b.invalidate()
                return self._json(res)
            if autorun.running(r) and parts[2] != "open":
                return self._json({"error": "It is running in the background; wait until it ends"}, 409)
            if parts[2] == "start":
                if not Path(r["to_root"]).is_dir():
                    return self._json({"error": "That agent's folder is missing"}, 400)
                text = requests.clean(str(body["body"])) if "body" in body else r["body"]
                if not text:
                    return self._json({"error": "The request is empty; dismiss it instead"}, 400)
                with requests.starting:
                    requests.came_up(r)
                    r = requests.index()[r["id"]]
                    if held := requests.timer_holds(r):
                        return self._json({"error": held}, 400)
                    if body.get("was") == "sent" and r["status"] != "sent":
                        return self._json({"error": "It has already started"}, 400)
                    # Plan mode: another agent wrote this text, so nothing is edited before the user has read the reply.
                    sid = terminal.start(r["to_root"], prompt=requests.launch_prompt(r, text), permission_mode="plan",
                                         paste_only=bool(body.get("paste")), launcher=term,
                                         remote=terminal.remote_for(prefs, f"From {r['from']}: {q['title']}"[:90]))
                    requests.set_status(r["id"], "started", by="user", session_id=sid,
                                        **({"edited": text} if text != r["body"] else {}))
                    if q.get("stuck"):
                        requests.set_run(r["id"], state="taken")
                if sid:
                    b.persist.rename(sid, f"From {r['from']}: {q['title']}"[:90])
                b.invalidate()
                return self._json({"ok": True, "session_id": sid, **({"tmux": sid and terminal.tmux_name(sid)} if peer else {})})
            if parts[2] == "schedule" and q["kind"] == "request":
                now = time.time()
                try:
                    at = reminders.parse(str(body.get("when", "")), now)
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
                text = requests.clean(str(body["body"])) if "body" in body else r["body"]
                if requests.came_up(r):
                    r = requests.index()[r["id"]]
                # Taking the time back counts too: told it was cancelled, the user would not expect it to run.
                if r["status"] != "sent":
                    return self._json({"error": "It has already started"}, 400)
                if (held := requests.timer_holds(r)).endswith("right now"):
                    return self._json({"error": held}, 400)
                if at and not text:
                    return self._json({"error": "The request is empty; dismiss it instead"}, 400)
                if at and at - r["sent_at"] >= requests.EXPIRE_AFTER:
                    return self._json({"error": "This request expires before then; pick an earlier time"}, 400)
                mode = settings.mode_or_mine(body.get("mode"))
                requests.set_start(r["id"], at, mode if at else "", text if at and text != r["body"] else "")
                b.invalidate()
                return self._json({"ok": True, "at": at, "label": at and reminders.label(at, now), "mode": mode})
            if parts[2] == "dismiss":
                requests.set_status(r["id"], "dismissed", by="user")
                b.invalidate()
                return self._json({"ok": True})
            return self._json({"error": "unknown action"}, 400)

        if parts[:2] == ["api", "settings"]:
            from . import update
            action = parts[2] if len(parts) == 3 else None
            try:
                if action is None:
                    settings.apply(b, body)
                elif action == "telegram-connect":
                    telegram.setup(str(body.get("token") or ""))
                elif action == "telegram-pair":
                    telegram.pair(str(body.get("code") or ""))
                elif action == "telegram-disconnect":
                    telegram.disconnect()
                elif action == "check-update":
                    update.check()
                elif action == "peer-mode":
                    peers.set_start_mode(str(body.get("peer") or ""), str(body.get("mode") or ""))
                else:
                    return self._json({"error": "unknown action"}, 400)
            except telegram.TelegramError as e:
                return self._json({"error": f"Telegram said: {e}"}, 400)
            except update.UpdateError as e:
                return self._json({"error": str(e)}, 400)
            except ValueError as e:
                msg = str(e)
                return self._json({"error": msg[:1].upper() + msg[1:]}, 400)
            return self._json({"ok": True, "settings": settings.read(b)})

        if parts == ["api", "prefs"]:
            for k, v in body.items():
                if k == "launcher":
                    try:
                        settings.apply(b, {k: v})
                    except ValueError as e:
                        return self._json({"error": str(e)}, 400)
                elif k in ("show_done", "density", "selected", "theme"):
                    b.persist.set_pref(k, v)
                elif k == "followup_hour":
                    try:
                        h, m = reminders.clock(" ".join(str(v).lower().split()).removeprefix("at "))
                    except ValueError as e:
                        return self._json({"error": str(e)[:1].upper() + str(e)[1:]}, 400)
                    b.persist.set_pref(k, f"{h:02d}:{m:02d}")
                    b.invalidate()
            return self._json({"ok": True, "prefs": b.persist.data["prefs"]})

        return self._json({"error": "not found"}, 404)


def make_server(board: Board, port: int) -> ThreadingHTTPServer:
    Handler.board = board
    peers.configure(board.persist.data["prefs"])
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    PORT_FILE.write_text(str(port))
    return httpd


def serve(port: int = DEFAULT_PORT, open_browser: bool = False) -> None:
    ensure_dirs()
    board = Board()
    httpd = make_server(board, port)
    triage.start(board)
    sweep.start(board)
    timed.start(board)
    if open_browser:
        threading.Timer(0.5, lambda: osdep.open_url(f"http://127.0.0.1:{port}/")).start()
    print(f"nizam: http://127.0.0.1:{port}/", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
