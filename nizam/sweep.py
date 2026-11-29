"""Morning sweep: before the day starts, tidy the sessions left open overnight.
Off unless the `sweep` pref is on, since judging is a call on the user's Claude plan."""
from __future__ import annotations

import sys
import threading
import time
from datetime import datetime

from . import providers, terminal
from .reminders import clock
from .triage import TAIL_CHARS, _ask, _where

JUDGE_MODEL = "sonnet"
BATCH = 6
TICK_SECS = 30.0
RETRY_SECS = 600.0
RECENT_SECS = 30 * 60   # a session you were in this recently is yours, not the sweep's
CLOSE_SETTLE = 5.0      # a closing session writes its last hook events after it is told to go
DEFAULTS = {"sweep_at": "06:45", "sweep_back": "11:00", "sweep_days": [5, 6, 0, 1, 2, 3], "sweep_keep": 3}
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

JUDGE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["verdicts"],
    "properties": {"verdicts": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["id", "pending", "breaks_today", "reason", "by"],
        "properties": {
            "id": {"type": "string"},
            "pending": {"type": "boolean"},
            "breaks_today": {"enum": ["yes", "no", "unclear"]},
            "reason": {"type": "string"},
            "by": {"type": "string"},
        }}}},
}
JUDGE_PROMPT = """It is {now}. Before one busy person's workday starts, you sweep the Claude Code sessions they
left open. You get several sessions, each with its id, agent, title and the end of its conversation. Do not
try to continue any of them; only judge each one from what it last said.

- pending: false only when nothing is left for anyone to do: the work is finished and the last message only
  reports it, or the person closed the topic. If anything is asked, proposed, half done or waiting on
  someone, true. When unsure, true.
- breaks_today: "Does anything break today if the person doesn't see this before {back}?" yes only when
  someone is blocked waiting on them, there is a deadline today, or it is needed for a meeting today, and the
  conversation shows it. no when it can wait. unclear when you cannot tell.
- reason: when breaks_today is yes, at most 10 words naming who or what, like "Sara blocked on the API key"
  or "Board deck due at 13:00". Otherwise empty.
- by: when breaks_today is yes, the latest time today it must be seen, as HH:MM, if the conversation says or
  clearly implies one. Otherwise empty."""


def prefs_of(prefs: dict) -> dict:
    return {"on": bool(prefs.get("sweep")), **{k: prefs.get(k, v) for k, v in DEFAULTS.items()}}


def _at(day: datetime, hhmm: str) -> float:
    h, m = clock(hhmm)
    return day.replace(hour=h, minute=m, second=0, microsecond=0).timestamp()


def due(prefs: dict, last: dict | None, now: float) -> bool:
    """A sweep day, from its start until the return time, once: a Mac asleep at the start sweeps when it wakes."""
    p = prefs_of(prefs)
    day = datetime.fromtimestamp(now)
    if not p["on"] or day.weekday() not in p["sweep_days"] or (last or {}).get("day") == day.date().isoformat():
        return False
    return _at(day, p["sweep_at"]) <= now < _at(day, p["sweep_back"])


def _judge(batch: list[dict], now: float, back: str) -> dict[str, dict]:
    p = providers.get()
    text = "\n\n".join(f"=== SESSION {s['id']} ===\nAgent: {_where(s)}\nTitle: {s['title']}\n"
                       f"State: {s['label']}, last active {s['ago']} ago"
                       + (f"\nBlocked on: {s['detail']}" if s["bucket"] == "needs" and s["detail"] else "")
                       + f"\n\nConversation, newest last:\n{p.conversation_tail(s['id'], TAIL_CHARS)}"
                       for s in batch)
    system = JUDGE_PROMPT.format(now=datetime.fromtimestamp(now).strftime("%A %d %B %Y, %H:%M"), back=back)
    got = _ask(system, JUDGE_SCHEMA, text, JUDGE_MODEL) or {}
    return {v["id"]: v for v in got.get("verdicts") or [] if isinstance(v, dict) and v.get("id")}


def _by(v: dict) -> tuple:
    try:
        return clock(v.get("by") or "")
    except ValueError:
        return (24, 0)


def judged(s: dict, now: float) -> bool:
    """Exited windows are left to the board's own auto-done; parking them would only bring them back."""
    if s["runtime_status"] == "busy" or now - s["last_activity"] < RECENT_SECS:
        return False
    if s["bucket"] == "needs":
        return bool(s["remind_due"] and s.get("remind_sweep"))
    return s["bucket"] == "inbox" and s["live"]


def plan(sessions: list[dict], verdicts: dict[str, dict], keep_max: int, now: float) -> dict:
    """A session with no verdict is left as it is, since parking it could hide something urgent."""
    kept, parked, closed, skipped, candidates = [], [], [], [], []
    for s in sessions:
        if s["bucket"] == "done":
            if s["live"] and s.get("closable") and judged({**s, "bucket": "inbox"}, now):
                closed.append(s["id"])
        elif not judged(s, now):
            continue
        elif s["starred"]:
            kept.append({"id": s["id"], "reason": "Starred"})
        elif not (v := verdicts.get(s["id"])):
            skipped.append(s["id"])
        elif v.get("pending") is False:
            closed.append(s["id"])
        elif v.get("breaks_today") == "yes":
            candidates.append((s, v))
        else:
            parked.append(s["id"])
    candidates.sort(key=lambda c: (_by(c[1]), -c[0]["last_activity"]))
    kept += [{"id": s["id"], "reason": (v.get("reason") or "Needed today").strip()} for s, v in candidates[:keep_max]]
    parked += [s["id"] for s, _ in candidates[keep_max:]]
    return {"kept": kept, "parked": parked, "closed": closed, "skipped": skipped}


def merge(old: dict | None, new: dict) -> dict:
    """A second sweep the same day adds to the first: what it decided now wins, the rest of the first stays."""
    if not old or old.get("running") or old.get("day") != new["day"]:
        return new
    ids = {k["id"] for k in new["kept"]} | {*new["parked"], *new["closed"], *new["skipped"]}
    out = {**new, "at": old["at"]}
    out["kept"] = new["kept"] + [k for k in old["kept"] if k["id"] not in ids]
    for key in ("parked", "closed", "skipped"):
        out[key] = new[key] + [i for i in old.get(key, []) if i not in ids]
    return out


def line(rec: dict, back_label: str) -> str:
    kept = rec["kept"]
    parts = [f"Kept {len(kept)}" + (f" ({'; '.join(k['reason'] for k in kept)})" if kept else "")]
    parts.append(f"parked {len(rec['parked'])} until {back_label}")
    parts.append(f"closed {len(rec['closed'])}")
    if rec.get("skipped"):
        parts.append(f"{len(rec['skipped'])} left as they were")
    return " · ".join(parts) + "."


class Sweep:
    def __init__(self, board):
        self.board = board
        self.lock = threading.Lock()
        self.retry_at = 0.0

    def last(self) -> dict | None:
        return self.board.persist.data.get("sweep")

    def run(self, now: float | None = None, dry: bool = False) -> dict:
        if not self.lock.acquire(blocking=False):
            return {"error": "A sweep is already running"}
        try:
            return self._run(now or time.time(), dry)
        finally:
            self.lock.release()

    def _snapshot(self) -> list[dict]:
        return [{**s, "closable": bool(s["live"] and s["pid"] and terminal.closable(s["pid"]))}
                for s in self.board.snapshot(max_age=0)["sessions"]]

    def _run(self, now: float, dry: bool) -> dict:
        b = self.board
        p = prefs_of(b.persist.data["prefs"])
        day = datetime.fromtimestamp(now)
        back_at = _at(day, p["sweep_back"])
        if back_at <= now and not dry:
            return {"error": f"It is past {p['sweep_back']}, the time parked sessions come back"}
        sessions = self._snapshot()
        judge = [s for s in sessions if judged(s, now) and not s["starred"]]
        # A preview after the return time is judged as of this morning's sweep, or nothing could break before it.
        asof = now if now < back_at else _at(day, p["sweep_at"])
        verdicts: dict[str, dict] = {}
        for i in range(0, len(judge), BATCH):
            verdicts.update(_judge(judge[i:i + BATCH], asof, p["sweep_back"]))
        if judge and not verdicts:
            return {"error": "Claude gave no verdict on any session; nothing was changed"}
        if len(verdicts) < len(judge):
            sys.stderr.write(f"sweep: no verdict for {len(judge) - len(verdicts)} of {len(judge)}; leaving them\n")
        rec = {"day": day.date().isoformat(), "at": now, "back_at": back_at,
               **plan(sessions, verdicts, int(p["sweep_keep"]), now)}
        titles = {s["id"]: s["title"] for s in sessions}
        if not dry:
            # Claimed before acting, so a crash part way through is not repeated on the same day.
            b.persist.set_sweep({"day": rec["day"], "at": now, "running": True, "prev": self.last()})
            rec = self._act(rec, {s["id"]: s for s in sessions})
            rec = merge((self.last() or {}).get("prev"), rec)
            b.persist.set_sweep(rec)
            b.invalidate()
        back = datetime.fromtimestamp(back_at).strftime("%H:%M")
        return {**rec, "line": line(rec, back),
                "titles": {sid: titles.get(sid, sid) for sid in (*rec["parked"], *rec["closed"], *rec["skipped"])}}

    def _act(self, rec: dict, judged_as: dict[str, dict]) -> dict:
        """Re-checked on a fresh board: judging takes minutes, and a session may have moved on meanwhile."""
        b = self.board
        now = {s["id"]: s for s in self._snapshot()}

        def same(sid: str) -> bool:
            s, was = now.get(sid), judged_as[sid]
            return bool(s) and all(s[k] == was[k] for k in ("last_activity", "bucket", "pid", "starred", "runtime_status"))

        out = {**rec, "kept": [k for k in rec["kept"] if same(k["id"])], "parked": [], "closed": [],
               "skipped": [i for i in rec["skipped"] if i in now]}
        moved = [i for i in (*rec["parked"], *rec["closed"]) if not same(i)]
        if time.time() < rec["back_at"]:
            for sid in rec["parked"]:
                if same(sid):
                    b.persist.remind(sid, rec["back_at"], close=now[sid]["closable"], by="sweep")
                    out["parked"].append(sid)
        else:
            moved += [i for i in rec["parked"] if same(i)]
        closing = [sid for sid in rec["closed"] if same(sid)]
        gone = {sid: terminal.close_session(now[sid]["pid"]) for sid in closing if now[sid]["closable"]}
        if gone:
            time.sleep(CLOSE_SETTLE)
        for sid in closing:
            if gone.get(sid) is False:
                out["skipped"].append(sid)
                continue
            # After the window goes: its last events would otherwise count as new activity and reopen it.
            b.persist.mark_done(sid, by=(now[sid]["done"] or {}).get("by", "sweep"))
            out["closed"].append(sid)
        out["skipped"] += moved
        return out

    def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        if now >= self.retry_at and due(self.board.persist.data["prefs"], self.last(), now):
            self.retry_at = now + RETRY_SECS
            r = self.run(now)
            if r.get("error"):
                sys.stderr.write(f"sweep: {r['error']}; trying again in {RETRY_SECS / 60:.0f}m\n")

    def loop(self) -> None:
        while True:
            try:
                self.tick()
            except Exception as e:  # keep the worker alive no matter what
                sys.stderr.write(f"sweep: {e!r}\n")
            time.sleep(TICK_SECS)


_sweep: Sweep | None = None


def start(board) -> Sweep:
    global _sweep
    if _sweep is None:
        _sweep = Sweep(board)
        threading.Thread(target=_sweep.loop, daemon=True).start()
    return _sweep


def get() -> Sweep | None:
    return _sweep
