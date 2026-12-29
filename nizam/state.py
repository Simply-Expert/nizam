"""Turn raw signals into a board.

Buckets:
  needs   — the agent is blocked on you (permission prompt, question, plan).
  working — the agent is processing.
  inbox   — the agent finished its turn in a session that is still open.
  later   — you asked to come back at a set time; at that time it needs you.
  closed  — the session exited without being marked done.
  done    — you marked it done, or it went 2 days without activity.
Done is sticky until new activity lands on the session, which reopens it.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import agents as agents_mod
from . import followups as followups_mod
from . import selfstart as selfstart_mod
from . import groups as groups_mod
from . import autorun as autorun_mod
from . import requests as requests_mod
from . import routines as routines_mod
from . import osdep, providers
from . import reminders as reminders_mod
from . import remote as remote_mod
from . import terminal as terminal_mod
from .providers.base import ENDED, NEEDS, ACTIVITY, TURN_DONE, WORKING, Runtime, Transcript
from .paths import EVENTS_FILE, STATE_FILE, ensure_dirs

STUCK_AFTER = 5 * 60
AUTO_DONE_AFTER = 2 * 86400
LOOKBACK = 14 * 86400          # transcripts older than this aren't loaded at all
DONE_VISIBLE_FOR = 5 * 86400   # done sessions drop off the board after this
DONE_MAX = 40
EVENTS_KEEP = LOOKBACK         # an event outside the transcript window can't change the board
ROTATE_EVERY = 6 * 3600
SLOW_BUILD_SECS = 1.0
CLOSE_SETTLE = 5               # a turn that just ended may still be writing its last lines

_QUESTION_PHRASES = ("should i", "want me to", "would you like", "do you want", "let me know",
                     "which would you prefer", "shall i", "ok to proceed", "does that work")


@dataclass
class HookState:
    last_event: str | None = None
    last_ts: float = 0.0
    needs_label: str | None = None
    needs_text: str = ""
    last_stop_ts: float = 0.0
    last_working_ts: float = 0.0
    ended: bool = False
    cwd: str | None = None
    permission_mode: str | None = None


def rotate_events(now: float, keep: float = EVENTS_KEEP) -> int:
    """Drop events older than `keep` seconds; returns the bytes removed.

    In place and locked, so a concurrent append is not lost with the old inode.
    """
    try:
        with open(EVENTS_FILE, "r+b") as f:
            try:
                osdep.lock(f)
            except OSError:
                pass
            raw = f.read()
            lines = raw.splitlines(keepends=True)
            cutoff = now - keep
            cut = 0
            for i, line in enumerate(lines):
                try:
                    ts = float(json.loads(line).get("ts") or 0)
                except (ValueError, AttributeError):
                    cut = i + 1
                    continue
                if ts >= cutoff:
                    break
                cut = i + 1
            if not cut:
                return 0
            kept = b"".join(lines[cut:])
            f.seek(0)
            f.write(kept)
            f.truncate()
            return len(raw) - len(kept)
    except (OSError, ValueError):
        return 0


def events_summary() -> tuple[int, int, float]:
    """(bytes, events, span in days)."""
    try:
        raw = EVENTS_FILE.read_bytes()
    except OSError:
        return 0, 0, 0.0
    stamps = []
    for line in raw.splitlines():
        try:
            stamps.append(float(json.loads(line).get("ts") or 0))
        except (ValueError, AttributeError):
            continue
    span = (max(stamps) - min(stamps)) / 86400 if stamps else 0.0
    return len(raw), len(stamps), span


class HookTail:
    """Incrementally consume ~/.nizam/events.jsonl."""

    def __init__(self) -> None:
        self.offset = 0
        self.sessions: dict[str, HookState] = {}
        self.next_rotate = 0.0

    def poll(self) -> None:
        now = time.time()
        if now >= self.next_rotate:
            self.next_rotate = now + ROTATE_EVERY
            self.offset = max(0, self.offset - rotate_events(now))
        try:
            size = EVENTS_FILE.stat().st_size
        except OSError:
            return
        if size < self.offset:           # rotated/truncated
            self.offset = 0
            self.sessions.clear()
        if size == self.offset:
            return
        with open(EVENTS_FILE, "rb") as f:
            f.seek(self.offset)
            chunk = f.read()
        nl = chunk.rfind(b"\n")
        if nl < 0:
            return
        self.offset += nl + 1
        for raw in chunk[:nl].split(b"\n"):
            try:
                self._apply(json.loads(raw))
            except ValueError:
                continue

    def _apply(self, ev: dict) -> None:
        sid = ev.get("session_id")
        if not sid:
            return
        h = self.sessions.setdefault(sid, HookState())
        sig = providers.get(ev.get("provider")).signal(ev)
        ts = float(ev.get("ts") or 0)
        h.last_event, h.last_ts = ev.get("hook_event_name"), ts
        h.cwd = ev.get("cwd") or h.cwd
        h.permission_mode = ev.get("permission_mode") or h.permission_mode
        if sig.kind == NEEDS:
            h.needs_label, h.needs_text = sig.label, sig.text
        elif sig.kind != ACTIVITY:
            h.needs_label, h.needs_text = None, ""
        if sig.kind == TURN_DONE:
            h.last_stop_ts = ts
            h.ended = False
        if sig.kind == WORKING:
            h.last_working_ts = ts
            h.ended = False
        if sig.kind == ENDED:
            h.ended = True


class Persisted:
    """~/.nizam/state.json — the user's decisions (done flags, names)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.data: dict = {"done": {}, "names": {}, "prefs": {}}
        self.load()

    def load(self) -> None:
        try:
            self.data.update(json.loads(STATE_FILE.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        ensure_dirs()
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        osdep.replace(tmp, STATE_FILE)

    def mark_done(self, sid: str, by: str = "user", at: float | None = None) -> None:
        with self.lock:
            self.data["done"][sid] = {"at": at or time.time(), "by": by}
            self.data.get("reminders", {}).pop(sid, None)
            self.data.get("starred", {}).pop(sid, None)
            self.save()

    def reopen(self, sid: str) -> None:
        with self.lock:
            if self.data["done"].pop(sid, None) is not None:
                self.data.setdefault("reopened", {})[sid] = time.time()
                self.save()

    def rename(self, sid: str, name: str) -> None:
        with self.lock:
            if name.strip():
                self.data["names"][sid] = name.strip()
            else:
                self.data["names"].pop(sid, None)
            self.save()

    def star(self, sid: str, on: bool) -> None:
        with self.lock:
            stars = self.data.setdefault("starred", {})
            if on:
                stars[sid] = time.time()
            else:
                stars.pop(sid, None)
            self.save()

    def remind(self, sid: str, at: float | None, close: bool = False, by: str = "user") -> None:
        with self.lock:
            reminders = self.data.setdefault("reminders", {})
            if at is None:
                reminders.pop(sid, None)
            else:
                reminders[sid] = {"at": at, "set": time.time(), **({"close": True} if close else {}),
                                  **({"by": by} if by != "user" else {})}
            self.save()

    def set_sweep(self, rec: dict) -> None:
        with self.lock:
            self.data["sweep"] = rec
            self.save()

    def close_settled(self, sid: str) -> None:
        with self.lock:
            if self.data.get("reminders", {}).get(sid, {}).pop("close", None):
                self.save()

    def set_pref(self, key: str, value) -> None:
        with self.lock:
            self.data["prefs"][key] = value
            self.save()

    def link_followup(self, fid: str, agent: str, sid: str) -> None:
        with self.lock:
            link = self.data.setdefault("followup_sessions", {}).setdefault(fid, {"agent": agent, "sessions": []})
            link["sessions"].append(sid)
            self.save()

    def arm_followup(self, fid: str, rec: dict | None) -> bool:
        """Set a follow-up to start by itself, or with None stop that; False while it is starting."""
        with self.lock:
            armed = self.data.setdefault("followup_auto", {})
            if armed.get(fid, {}).get("state") == "starting":
                return False
            if rec:
                armed[fid] = rec
            elif armed.pop(fid, None) is None:
                return True
            self.save()
            return True

    def begin_followup(self, fid: str, rec: dict) -> bool:
        """Take a follow-up for starting; False when it is no longer set as it was in rec."""
        with self.lock:
            cur = self.data.get("followup_auto", {}).get(fid)
            if not cur or cur["state"] != "set" or cur["set"] != rec["set"]:
                return False
            self.data["followup_auto"][fid] = {**cur, "state": "starting"}
            self.save()
            return True

    def end_followup(self, fid: str, missed: str = "", sid: str | None = None) -> None:
        """Its start is over: it runs now, or `missed` says why it does not."""
        with self.lock:
            armed = self.data.get("followup_auto", {})
            if fid in armed and missed:
                armed[fid] = {**armed[fid], "state": "missed", "missed": missed, **({"sid": sid} if sid else {})}
            else:
                armed.pop(fid, None)
            self.save()

    def move_followup(self, fid: str, to: str, missed: str) -> None:
        """An item set to start by itself got another title or date: the row it became says it will not."""
        with self.lock:
            armed = self.data.get("followup_auto", {})
            rec = armed.get(fid)
            if rec and rec["state"] == "set":
                del armed[fid]
                armed.setdefault(to, {**rec, "state": "missed", "missed": missed})
                self.save()

    def prune_followup_links(self, agents: set[str], current: set[str]) -> None:
        """Forget links to follow-ups that left the file, or were moved to another date."""
        with self.lock:
            links = self.data.get("followup_sessions", {})
            gone = [fid for fid, l in links.items() if l["agent"] in agents and fid not in current]
            for fid in gone:
                del links[fid]
            if gone:
                self.save()

    def ack_routine(self, routine_id: str, run_id: str) -> None:
        with self.lock:
            self.data.setdefault("routine_acks", {})[routine_id] = run_id
            self.save()

    def set_agent(self, root: str, **fields) -> None:
        with self.lock:
            a = self.data.setdefault("agents", {}).setdefault(root, {})
            for k, v in fields.items():
                if v in (None, ""):
                    a.pop(k, None)
                else:
                    a[k] = v
            if not a:
                self.data["agents"].pop(root, None)
            self.save()

    def set_groups(self, groups) -> None:
        with self.lock:
            self.data["groups"] = groups_mod.clean(groups)
            self.save()

    def set_agent_order(self, roots: list[str]) -> None:
        with self.lock:
            self.data["agent_order"] = [r for r in roots if isinstance(r, str)]
            self.save()


def _preview(text: str, limit: int = 320) -> str:
    """Last paragraph(s) of the assistant's message, cut at a paragraph
    boundary so it never starts mid-sentence."""
    import re
    text = re.sub(r"```.*?```", "[code]", text, flags=re.S)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.M)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    paras = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    out: list[str] = []
    for p in reversed(paras):
        if out and len("\n".join(out)) + len(p) > limit:
            break
        out.insert(0, p)
        if len("\n".join(out)) >= limit:
            break
    s = "\n".join(out)
    return s if len(s) <= limit + 80 else "…" + s[-limit:]


def _looks_like_question(text: str) -> bool:
    if not text:
        return False
    tail = text.rstrip().rstrip("\"'*])")
    low = text.lower()[-300:]
    return tail.endswith("?") or any(p in low for p in _QUESTION_PHRASES)


_KINDS = ("agent", "shell", "monitor", "task")


def _waiting(t: Transcript, rt: Runtime | None) -> str:
    # Tasks from before this process started died with the one that ran them.
    since = rt.started_at if rt else 0
    counts = {k: 0 for k in _KINDS}
    for kind, ts in t.background.values():
        if ts >= since:
            counts[kind if kind in counts else "task"] += 1
    return " · ".join(f"{n} {k}{'s' if n > 1 else ''}" for k, n in counts.items() if n)


def _title(t: Transcript, override: str | None) -> str:
    if override:
        return override
    if t.custom_title:
        return t.custom_title
    if t.summary:
        return t.summary
    p = t.first_user_prompt.strip().splitlines()
    first = p[0].strip() if p else ""
    return (first[:90] + "…") if len(first) > 90 else (first or t.session_id[:8])


def _ago(secs: float) -> str:
    secs = max(0, int(secs))
    if secs < 60: return f"{secs}s"
    if secs < 3600: return f"{secs // 60}m"
    if secs < 86400: return f"{secs // 3600}h"
    return f"{secs // 86400}d"


def needs_you(snap: dict) -> dict[str, dict]:
    """What newly asks for the person, keyed so the same thing keeps its key: blocked sessions, each
    finished turn of a starred one, timed follow-ups due today, and routine runs that failed or found something."""
    names = {a["root"]: a["display_name"] for a in snap["agents"]}
    out: dict[str, dict] = {}
    for s in snap["sessions"]:
        if s["bucket"] == "needs":
            out[s["id"]] = {"kind": "session", "agent": s["agent"], "agent_name": s["agent_name"], "label": s["label"],
                            "title": s["title"], "target": s["id"], "url": s.get("remote_url")}
        elif s["bucket"] == "inbox" and s["starred"] and s["last_activity"] > s["starred_at"]:
            out[f"{s['id']}:turn:{s['last_activity']}"] = {
                "kind": "session", "agent": s["agent"], "agent_name": s["agent_name"], "label": "★ Your turn",
                "title": s["title"], "target": s["id"], "url": s.get("remote_url")}
    for f in snap.get("followups", []):
        auto = f.get("auto")
        if auto and auto["state"] == "missed":
            out[f"{f['id']}:{auto['missed']}"] = {
                "kind": "followup", "agent": f["agent"], "agent_name": names.get(f["agent"], ""),
                "label": "Not started by itself", "title": f["title"], "target": f["id"],
                # Often found as Nizam starts, when what already waited is not announced.
                "always": True}
        # A time on a follow-up asks to be noticed then.
        elif not auto and f["time"] and f["due"] == "today" and not f.get("in_session"):
            out[f["id"]] = {"kind": "followup", "agent": f["agent"], "agent_name": names.get(f["agent"], ""),
                            "label": "Follow-up due",
                            "title": f["title"], "target": f["id"]}
    for r in snap.get("routines", []):
        base = {"kind": "routine", "agent": r["agent"], "agent_name": names.get(r["agent"], ""), "target": r["id"]}
        if r["failing"]:
            out[f"{r['id']}:{r['last']['run_id']}"] = {**base, "label": "Routine " + r["status"].replace("_", " "),
                                                       "title": r["name"]}
        if r["attention"]:
            what = next((l for l in r["attention"]["summary"].splitlines() if l.strip()), "")
            # Keyed by the first run that found it, so the runs that find it again tell nobody.
            first = r["attention"].get("first_run_id") or r["attention"]["run_id"]
            out[f"{r['id']}:{first}"] = {**base, "label": r["name"], "title": what[:120] or "needs attention"}
    for q in snap.get("requests", []):
        if q.get("stuck"):
            out[f"{q['id']}:stuck"] = {"kind": "request", "agent": q["agent"], "agent_name": names.get(q["agent"], ""),
                                      "label": f"Request from {q['from']} needs you", "title": q["stuck"][:120], "target": q["id"]}
    return out


class Board:
    def __init__(self) -> None:
        self.hooks = HookTail()
        self.persist = Persisted()
        self._cache: tuple[float, dict] | None = None
        self._lock = threading.Lock()

    def snapshot(self, max_age: float = 2.0) -> dict:
        with self._lock:
            now = time.time()
            if self._cache and now - self._cache[0] < max_age:
                return self._cache[1]
            snap = self._build(now)
            took = time.time() - now
            if took > SLOW_BUILD_SECS:
                sys.stderr.write(f"board: build took {took:.1f}s\n")
            self._cache = (now, snap)
            return snap

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None

    def _build(self, now: float) -> dict:
        self.hooks.poll()
        found: list[tuple[Transcript, Runtime | None]] = []
        links: dict[str, str] = {}   # includes sessions with no message yet, which have no card
        for p in providers.active():
            runtimes = p.runtimes()
            found += [(t, runtimes.get(t.session_id)) for t in p.transcripts(LOOKBACK)]
            links.update((sid, rt.remote_url) for sid, rt in runtimes.items() if rt.alive and rt.remote_url)
        done_map: dict = self.persist.data["done"]
        reopened: dict = self.persist.data.get("reopened", {})
        names: dict = self.persist.data["names"]
        starred: dict = self.persist.data.get("starred", {})
        reminders: dict = self.persist.data.get("reminders", {})

        sessions = []
        agents: dict[str, dict] = {}
        routine_sessions = routines_mod.hidden_sessions()
        for t, rt in found:
            sid = t.session_id
            h = self.hooks.sessions.get(sid)
            # Launch cwd, not the hook's: a `cd` inside the session must not
            # move the card to another agent.
            cwd = (rt and rt.cwd) or t.cwd
            if cwd in ("/", str(agents_mod.HOME)) or cwd.startswith(("/tmp", "/private/tmp")):
                continue          # stray sessions launched from /, ~ or a temp dir aren't an agent
            agent, area = agents_mod.resolve(cwd)
            live = bool(rt and rt.alive)
            if sid in routine_sessions and t.last_role == "assistant":
                routines_mod.settle_resumed(routine_sessions[sid], t.last_assistant_text, t.last_prompt_ts)
            if (t.scripted and not live) or (sid in routine_sessions and (not live or routines_mod.is_running(routine_sessions[sid]))):
                # Headless runs (a routine's, or a script's claude -p) aren't conversations until you resume one.
                agents.setdefault(str(agent.root), agent.to_dict())
                continue
            # Not the file's mtime when it has messages: a running CLI keeps appending bookkeeping lines.
            last_activity = max(t.last_ts or t.mtime, h.last_ts if h else 0,
                                rt.updated_at if rt else 0)

            done = done_map.get(sid)
            if done and last_activity > done["at"] + 1:
                self.persist.reopen(sid)
                done = None
            remind = reminders.get(sid)
            if remind and ((t.last_prompt_ts or 0) > remind["set"] or (rt and rt.started_at > remind["at"])):
                # You wrote to it, or resumed it once it was back, so the reminder has done its job.
                self.persist.remind(sid, None)
                remind = None
            if not done and not remind and now - last_activity > AUTO_DONE_AFTER and reopened.get(sid, 0) < last_activity:
                # Dated at the moment it went stale so old sessions age out of Done.
                self.persist.mark_done(sid, by="auto", at=last_activity + AUTO_DONE_AFTER)
                done = done_map.get(sid)

            waiting = _waiting(t, rt) if live else ""
            asks = _looks_like_question(t.last_assistant_text.strip())
            bucket, label, detail = self._classify(now, t, rt, h, live, last_activity, waiting, asks)
            remind_label = reminders_mod.label(remind["at"], now) if remind else None
            if remind and remind.get("close"):
                if not live or now >= remind["at"]:
                    self.persist.close_settled(sid)
                elif bucket == "inbox" and rt and rt.status == "idle" and now - last_activity >= CLOSE_SETTLE:
                    # One attempt: a window that will not close must not be retried on every build.
                    self.persist.close_settled(sid)
                    threading.Thread(target=self._close, args=(rt.pid,), daemon=True).start()
            if remind and now >= remind["at"]:
                if bucket != "needs" and remind.get("by") == "sweep":
                    bucket, label = "needs", "Back from sweep"
                    detail = f"The morning sweep parked this until {reminders_mod.label(remind['at'], now)}"
                elif bucket != "needs":
                    bucket, label = "needs", "Reminder"
                    detail = f"You asked to come back to this {reminders_mod.spoken(remind['at'], now)}"
            elif remind and bucket in ("inbox", "closed"):
                bucket, label = "later", f"Back {reminders_mod.spoken(remind['at'], now)}"
            if done:
                bucket, label = "done", ("Done" if done["by"] == "user" else "Auto-done")
            if bucket == "done" and now - done["at"] > DONE_VISIBLE_FOR:
                continue

            preview = t.last_assistant_text.strip()
            a_key = str(agent.root)
            agents.setdefault(a_key, agent.to_dict())
            sessions.append({
                "id": sid,
                "provider": t.provider,
                "title": _title(t, names.get(sid)),
                "auto_title": _title(t, None),
                "agent": a_key,
                "agent_name": agent.name,
                "area": area.rel if area else None,
                "cwd": cwd,
                "bucket": bucket,
                "label": label,
                "detail": detail,
                "live": live,
                "pid": rt.pid if rt else None,
                "runtime_status": rt.status if rt else None,
                "remote_url": rt.remote_url if live else None,
                "last_activity": last_activity,
                "ago": _ago(now - last_activity),
                "started": t.first_ts or t.mtime,
                "last_prompt": t.last_user_prompt[:300],
                "preview": _preview(preview),
                "question": asks if bucket in ("inbox", "closed") else False,
                "waiting": waiting,
                "done": done,
                "starred": sid in starred,
                "starred_at": starred.get(sid),
                "remind_at": remind["at"] if remind else None,
                "remind_label": remind_label,
                "remind_due": bool(remind and now >= remind["at"]),
                "remind_close": bool(remind and remind.get("close")),
                "remind_sweep": bool(remind and remind.get("by") == "sweep"),
                "hooked": h is not None,
            })
        order = {"needs": 0, "working": 1, "inbox": 2, "later": 3, "closed": 4, "done": 5}
        sessions.sort(key=lambda s: (order[s["bucket"]], s["remind_at"] if s["bucket"] == "later" else -s["last_activity"]))
        done_seen = 0
        kept = []
        for s in sessions:
            if s["bucket"] == "done":
                done_seen += 1
                if done_seen > DONE_MAX:
                    continue
            kept.append(s)
        sessions = kept
        overrides = self.persist.data.get("agents", {})
        # Pinned agents stay on the board even with no recent sessions.
        for root, o in overrides.items():
            if o.get("pinned") and root not in agents and Path(root).is_dir():
                agents[root] = agents_mod.load_agent(Path(root)).to_dict()
        awake = remote_mod.awake()
        for root in awake:
            if root not in agents and Path(root).is_dir():
                agents[root] = agents_mod.load_agent(Path(root)).to_dict()
        requests = requests_mod.board_rows(now)
        for q in requests:
            if q["agent"] not in agents and Path(q["agent"]).is_dir():
                agents[q["agent"]] = agents_mod.load_agent(Path(q["agent"])).to_dict()
        # An agent quiet for days leaves the board, but not while it owes a start.
        for rec in list(self.persist.data.get("followup_auto", {}).values()):
            if rec["agent"] not in agents and Path(rec["agent"]).is_dir():
                agents[rec["agent"]] = agents_mod.load_agent(Path(rec["agent"])).to_dict()
        # A folder that now lives on another Mac can stay here as a copy without showing twice.
        for root, o in overrides.items():
            if o.get("hidden"):
                agents.pop(root, None)
        sessions = [s for s in sessions if s["agent"] in agents]
        requests = [q for q in requests if q["agent"] in agents]
        followups: list[dict] = []
        routines: list[dict] = []
        acks = self.persist.data.get("routine_acks", {})
        hour = followups_mod.default_hour(self.persist.data["prefs"])
        for root in agents:
            loaded = agents_mod.load_agent(Path(root))
            followups.extend(followups_mod.for_agent(loaded, hour, now))
            routines.extend(routines_mod.board_rows(loaded, acks))
        self._mark_in_session(followups, sessions, set(agents))
        selfstart_mod.mark(followups, self.persist.data.get("followup_auto", {}), now)
        for a in agents.values():
            o = overrides.get(a["root"], {})
            a["display_name"] = o.get("name") or a["name"]
            a["pinned"] = bool(o.get("pinned"))
            a["awake"] = awake[a["root"]]["started"] if a["root"] in awake else None
        for s in sessions:
            s["agent_name"] = agents[s["agent"]]["display_name"]
        limits = [{"provider": p.name, **asdict(l)} for p in providers.active() for l in p.limits(now)]
        return {"generated_at": now, "agents": sorted(agents.values(), key=lambda a: a["display_name"].lower()),
                "sessions": sessions, "links": links, "limits": limits, "followups": followups, "routines": routines, "requests": requests,
                "agent_links": autorun_mod.link_rows(now), "links_paused": autorun_mod.paused(), "prefs": self.persist.data["prefs"],
                "sweep": self.persist.data.get("sweep"), "agent_order": self.persist.data.get("agent_order", []),
                "groups": self.persist.data.get("groups", [])}

    def _close(self, pid: int) -> None:
        terminal_mod.close_session(pid)
        self.invalidate()

    def _mark_in_session(self, followups: list[dict], sessions: list[dict], agents: set[str]) -> None:
        """Kept on the list rather than hidden: the session may end with the work unfinished."""
        open_ = {s["id"] for s in sessions if s["live"] and s["bucket"] != "done"}
        tasks = remote_mod.tasks()
        links = self.persist.data.get("followup_sessions", {})
        for f in followups:
            on = [sid for sid in links.get(f["id"], {}).get("sessions", []) if sid in open_]
            f["session_id"] = on[-1] if on else None
            # Started from the phone: remote keeps the task while its session runs.
            f["in_session"] = bool(on) or f"{f['agent']}#{f['id'][2:]}" in tasks
        followups.sort(key=lambda f: (f["in_session"], f["at"]))
        self.persist.prune_followup_links(agents, {f["id"] for f in followups})

    @staticmethod
    def _classify(now, t: Transcript, rt: Runtime | None, h: HookState | None, live: bool,
                  last_activity: float, waiting: str = "", asks: bool = False) -> tuple[str, str, str]:
        silent = now - last_activity
        if live and h and h.needs_label:
            return "needs", h.needs_label, h.needs_text
        if live and not h and t.pending_label:
            return "needs", t.pending_label, ""
        busy = bool(rt and rt.status == "busy")
        if not rt and h and not h.ended and h.last_working_ts > h.last_stop_ts:
            busy = True
        if not rt and not h and t.last_role == "user" and silent < STUCK_AFTER:
            busy = True
        if busy:
            if silent > STUCK_AFTER and not waiting:
                return "needs", "Maybe stuck", f"No progress for {_ago(silent)}"
            return "working", "Working", ""
        if live and waiting and not asks:
            # Claude takes its next turn on its own when the work reports back.
            return "working", f"Waiting on {waiting}", ""
        if live:
            return "inbox", "Turn finished", ""
        return "closed", "Closed", ""
