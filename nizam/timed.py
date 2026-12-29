"""Requests and follow-ups set to start by themselves: each starts when its time comes."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import autorun, providers, reminders, remote, requests, selfstart, settings, terminal

TICK_SECS = 30
LATE_LIMIT = 30 * 60       # a start this late has lost its moment, such as a maintenance window
HOLD_AHEAD = 12 * 3600
GONE_AFTER = 120           # an item missing from its file this long past its time is not coming back
START_WAIT = 45            # how long a new window gets to show a running session


class Timed:
    def __init__(self, board):
        self.board = board
        self.awake: subprocess.Popen | None = None

    def tick(self, now: float | None = None) -> None:
        clock = (lambda: now) if now else time.time
        if [r for r in list(requests.index().values()) if requests.came_up(r)]:
            self.board.invalidate()
        for r in requests.timed(clock()):
            at = clock()
            if r["start_at"] > at:
                break
            # Read again: a start can take a minute, and this one may have been dismissed or started since.
            got = requests.claim(r, at)
            if not got:
                continue
            when = reminders.label(r["start_at"], at)
            if at - r["start_at"] > LATE_LIMIT:
                requests.set_start(r["id"], None, missed=f"Not started: its {when} start passed while this Mac "
                                                         "was asleep or Nizam was not running.")
            elif not requests.came_up(got):
                why, sid = self._start(got)
                if why:
                    requests.set_start(r["id"], None, missed=f"Not started at {when}: {why}", sid=sid or "")
            self.board.invalidate()
        if autorun.tick(clock()):
            self.board.invalidate()
        ahead = self._followups(clock)
        t = clock()
        self._hold(any(0 < at - t <= HOLD_AHEAD for at in [*ahead, *(r["start_at"] for r in requests.timed(t))]))

    def _start(self, r: dict) -> tuple[str, str | None]:
        """Start the request's session: what went wrong, or '' once it runs, and the session id if one was made."""
        root = Path(r["to_root"])
        text = r.get("approved_body") or r["body"]
        title = f"From {r['from']}: {(text.splitlines() or [''])[0]}"[:90]
        why, sid = self._open(root, root, requests.approved_prompt(r, text), settings.mode_or_mine(r.get("start_mode")),
                              title, r["id"])
        if why:
            return why, sid
        if requests.index()[r["id"]]["status"] == "sent":
            requests.set_status(r["id"], "started", by="timer", **({"session_id": sid} if sid else {}))
        if sid:
            self.board.persist.rename(sid, title)
        return "", sid

    def _open(self, root: Path, cwd: Path, prompt: str, mode: str, title: str, task: str) -> tuple[str, str | None]:
        if not root.is_dir() or not cwd.is_dir():
            return "that agent's folder is missing.", None
        prefs = self.board.persist.data["prefs"]
        if terminal.has_display():
            p = providers.get(None)
            sid = terminal.start(str(cwd), prompt=prompt, permission_mode=mode, launcher=terminal.terminal_for(prefs),
                                 remote=terminal.remote_for(prefs, title))
            if p.takes_session_id and not (sid and self._appeared(p, sid)):
                # Kept with the miss: if it comes up late after all, it is marked started, not run again.
                return "no session came up in a terminal window.", sid
            return "", sid
        try:
            # The bare id is how the phone bot knows which open item a background session belongs to.
            remote.wake(root, root.name, mode, task=task, prompt=prompt, title=title, cwd=cwd)
        except remote.WakeError as e:
            return str(e), None
        return "", None

    def _followups(self, clock) -> list[float]:
        """Start the follow-ups whose time has come; when the ones still to come start."""
        persist = self.board.persist
        ahead: list[float] = []
        for fid, rec in list(persist.data.get("followup_auto", {}).items()):
            now = clock()
            rows = self.board.snapshot()["followups"]
            f = selfstart.find(rows, fid, rec)
            if not f:
                if now - rec["at"] > selfstart.KEEP:
                    persist.end_followup(fid)
                elif rec["state"] == "missed":
                    continue
                elif rec["state"] == "set" and (other := selfstart.renamed(rows, rec)):
                    persist.move_followup(fid, other["id"], "Won't start by itself: its title or date changed after "
                                                            "that was agreed.")
                elif now - rec["at"] > GONE_AFTER:
                    persist.end_followup(fid, "Not started: it was no longer in FOLLOWUPS.md at its time. If it was "
                                              "already done, dismiss this.")
                else:
                    # It can be out of the file only while that is being edited.
                    ahead.append(rec["at"])
                    continue
                self.board.invalidate()
                continue
            if rec["state"] == "starting":
                persist.end_followup(fid, "Not started for certain: Nizam stopped while it was starting this. "
                                          "Look for its session before you start it.")
            elif rec["state"] == "missed":
                rt = rec.get("sid") and providers.get(None).runtimes().get(rec["sid"])
                if rt and rt.alive:
                    self._began(f, rec["sid"])
            elif rec["key"] != selfstart.key(f):
                continue
            elif f["at"] > now:
                ahead.append(f["at"])
                continue
            else:
                self._start_followup(fid, rec, clock)
            self.board.invalidate()
        return ahead

    def _start_followup(self, fid: str, rec: dict, clock) -> None:
        persist = self.board.persist
        # Read again: an earlier start can take a minute, and the file may have changed since.
        f = selfstart.find(self.board.snapshot(0)["followups"], fid, rec)
        now = clock()
        if not f or rec["key"] != selfstart.key(f) or not persist.begin_followup(fid, rec):
            return
        when = reminders.label(f["at"], now)
        if not selfstart.claim(fid, rec):
            persist.end_followup(fid, "Another Nizam took this start. Look for its session before you start it.")
        elif selfstart.too_late(f, now, LATE_LIMIT):
            persist.end_followup(fid, f"Not started: its {when} start passed while this Mac was asleep or Nizam was "
                                      "not running.")
        elif f.get("in_session"):
            persist.end_followup(fid, f"Not started at {when}: a session was already open on it.")
        else:
            try:
                why, sid = self._open(Path(f["agent"]), Path(f["cwd"]), selfstart.prompt(f, rec), settings.start_mode(),
                                      f["title"][:90], fid[2:])
            except Exception as e:
                sys.stderr.write(f"follow-up start: {e!r}\n")
                persist.end_followup(fid, f"Not started for certain at {when}: {e!r}. Look for its session before "
                                          "you start it.")
                return
            if why:
                persist.end_followup(fid, f"Not started at {when}: {why}", sid)
            else:
                self._began(f, sid)

    def _began(self, f: dict, sid: str | None) -> None:
        persist = self.board.persist
        if sid:
            persist.link_followup(f["id"], f["agent"], sid)
            persist.rename(sid, f["title"][:90])
            persist.star(sid, True)      # so the user hears when it finishes
        persist.end_followup(f["id"])

    def _appeared(self, p, sid: str) -> bool:
        """Opening a window reports success even when nothing ran in it, so look for the session itself."""
        deadline = time.time() + START_WAIT
        while True:
            rt = p.runtimes().get(sid)
            if rt and rt.alive:
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.5)

    def _hold(self, soon: bool) -> None:
        """Keep this Mac from sleeping through a start that is near."""
        if self.awake and (not soon or self.awake.poll() is not None):
            if self.awake.poll() is None:
                self.awake.terminate()
            self.awake = None
        if soon and not self.awake and shutil.which("caffeinate"):
            # -s holds only on AC power, so a Mac on battery still sleeps and the start is reported as missed.
            self.awake = subprocess.Popen(["caffeinate", "-s", "-w", str(os.getpid())])

    def loop(self) -> None:
        while True:
            try:
                self.tick()
            except Exception as e:  # keep the worker alive no matter what
                sys.stderr.write(f"timed requests: {e!r}\n")
            time.sleep(TICK_SECS)


_timed: Timed | None = None


def start(board) -> Timed:
    global _timed
    if _timed is None:
        _timed = Timed(board)
        threading.Thread(target=_timed.loop, daemon=True).start()
    return _timed
