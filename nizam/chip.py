"""The team chip: a full-width capsule with one segment per agent that has something going on.

Agents keep the board's order (pinned, then the order you dragged them into), never the order of
urgency, so each one stays where your eye expects it.
"""
from __future__ import annotations

import hashlib
import re
import time

from . import groups as groups_mod
from . import routines
from .state import _ago

PALETTE = ["#c2410c", "#7c3aed", "#059669", "#be185d", "#2563eb", "#0e7490", "#a16207", "#4f46e5", "#b91c1c", "#0f766e"]
STATES = ("needs", "working", "inbox", "quiet")
ROWS_MAX = 10
FOLLOWUPS_MAX = 4
IDLE_AFTER = 12 * 3600
DRAWER = "@idle"
GROUP = "@group:"


def _words(name: str) -> list[str]:
    return re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z0-9]+", name.split(" · ")[0].replace("_", " "))


def initials(name: str) -> str:
    words = _words(name)
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    return (words[0][:2] if words else "?").upper()


def _unique_initials(names: list[str]) -> list[str]:
    """Earlier names keep their initials; a later clash takes its first letter plus another one,
    trying the last word's letters first (nizam after Noory infrastructure becomes NZ)."""
    taken, out = set(), []
    for name in names:
        words = _words(name) or ["?"]
        first = words[0][0].upper()
        rest = (words[-1] if len(words) > 1 else words[-1][1:]) + "".join(words[:-1])[1:]
        pick = next((c for c in [initials(name)] + [first + ch.upper() for ch in rest] if c not in taken),
                    initials(name))
        taken.add(pick)
        out.append(pick)
    return out


def color(root: str) -> str:
    return PALETTE[int(hashlib.md5(root.encode()).hexdigest(), 16) % len(PALETTE)]


def _order(snap: dict) -> list[dict]:
    rank = {r: i for i, r in enumerate(snap.get("agent_order", []))}
    return sorted(snap["agents"], key=lambda a: (not a.get("pinned"), rank.get(a["root"], len(rank)),
                                                 a["display_name"].lower()))


def _open_followups(snap: dict, root: str) -> list[dict]:
    return [f for f in snap.get("followups", []) if f["agent"] == root and not f.get("in_session")]


def _entries(snap: dict, now: float) -> list[dict]:
    ordered = _order(snap)
    marks = dict(zip((a["root"] for a in ordered), _unique_initials([a["display_name"] for a in ordered])))
    out = []
    for a in ordered:
        root = a["root"]
        mine = [s for s in snap["sessions"] if s["agent"] == root]
        last = max((s.get("last_activity") or 0 for s in mine), default=0)
        live = [s for s in mine if s["bucket"] in ("needs", "working", "inbox")]
        broken = [r for r in snap.get("routines", []) if r["agent"] == root and (r["failing"] or r["attention"])]
        due = sum(f["due"] != "upcoming" for f in _open_followups(snap, root))
        first = {b: next((s for s in live if s["bucket"] == b), None) for b in ("needs", "working", "inbox")}
        if first["needs"]:
            state, status = "needs", f"{first['needs']['label']} · {first['needs']['ago']}"
        elif broken:
            r = broken[0]
            state, status = "needs", ("Routine " + r["status"].replace("_", " ")) if r["failing"] else "Routine found something"
        elif first["working"]:
            state, status = "working", first["working"]["label"]
        elif first["inbox"]:
            n = sum(s["bucket"] == "inbox" for s in live)
            state, status = "inbox", f"Your turn{f' ({n})' if n > 1 else ''} · {first['inbox']['ago']}"
        else:
            state, status = "quiet", f"{due} follow-up{'s' * (due != 1)} due" if due else ""
        if state == "quiet" and not due and not a.get("pinned"):
            continue
        out.append({"root": root, "name": a["display_name"], "initials": marks[root], "color": color(root),
                    "state": state, "status": status, "due": due, "compact": state == "quiet", "last": last,
                    "idle": state in ("inbox", "quiet") and now - last >= IDLE_AFTER})
    return out


def _group_status(members: list[dict]) -> tuple[str, str]:
    count = {s: sum(m["state"] == s for m in members) for s in STATES}
    if count["needs"]:
        return "needs", f"{count['needs']} need{'s' * (count['needs'] == 1)} you"
    if count["working"]:
        return "working", f"{count['working']} working"
    if count["inbox"]:
        return "inbox", "Your turn" + (f" ({count['inbox']})" if count["inbox"] > 1 else "")
    return "quiet", ""


def active_group(snap: dict) -> str | None:
    """The group the chip shows in full: the one you picked, or the first."""
    names = groups_mod.names(snap.get("groups") or [])
    picked = (snap.get("prefs") or {}).get("chip_group")
    return picked if picked in names else (names[0] if names else None)


def agents(snap: dict, now: float | None = None) -> list[dict]:
    """Agents with nothing needing you and no session activity for IDLE_AFTER fold into one drawer at the end.
    With groups, every group is a tab at the start, and only the active group's agents follow."""
    now = time.time() if now is None else now
    entries = _entries(snap, now)
    groups = snap.get("groups") or []
    active = active_group(snap)
    out = []
    for name in groups_mod.names(groups):
        members = [e for e in entries if groups_mod.group_of(groups, e["root"]) == name]
        state, status = _group_status(members)
        out.append({"root": GROUP + name, "group": name, "name": name, "initials": "", "color": "#6b7280",
                    "state": state, "status": status, "count": sum(m["state"] == state for m in members),
                    "due": sum(m["due"] for m in members), "compact": True, "drawer": True, "members": members,
                    "active": name == active})
    mine = [e for e in entries if groups_mod.group_of(groups, e["root"]) == active]
    out += [e for e in mine if not e["idle"]]
    idle = [e for e in mine if e["idle"]]
    if idle:
        out.append({"root": DRAWER, "name": f"{len(idle)} idle", "initials": "", "color": "#6b7280",
                    "state": "quiet", "status": "", "due": sum(m["due"] for m in idle), "compact": True,
                    "drawer": True, "members": idle})
    return out


def _idle_row(m: dict, now: float) -> dict:
    when = f"Your turn · {_ago(now - m['last'])}" if m["state"] == "inbox" else (
        f"Last active {_ago(now - m['last'])} ago" if m["last"] else "No recent sessions")
    due = f" · {m['due']} due" if m["due"] else ""
    return {"id": None, "agent": m["root"], "avatar": (m["initials"], m["color"]), "title": m["name"],
            "sub": when + due}


def _member_row(m: dict, now: float) -> dict:
    if m["idle"] or not m["status"]:
        return _idle_row(m, now)
    due = f" · {m['due']} due" if m["due"] and m["state"] != "quiet" else ""
    return {"id": None, "agent": m["root"], "avatar": (m["initials"], m["color"]), "title": m["name"],
            "sub": m["status"] + due, "state": m["state"]}


def rows(snap: dict, root: str, cards: dict | None = None) -> list[dict]:
    """What hovering an agent lists: its open sessions (a closed one only when starred), routines that
    need a look, then follow-ups that are due or late. The idle drawer and a group list their agents instead."""
    if root == DRAWER or root.startswith(GROUP):
        now = time.time()
        drawer = next((a for a in agents(snap, now) if a["root"] == root), None)
        return [_member_row(m, now) for m in drawer["members"]] if drawer else []
    cards = cards or {}
    out = []
    for s in snap["sessions"]:
        if s["agent"] != root or s["bucket"] == "done" or (s["bucket"] == "closed" and not s["starred"]):
            continue
        c = cards.get(s["id"])
        title = c["headline"] if c else s["title"]
        out.append({"id": s["id"], "session": s, "icon": s["bucket"], "title": f"★ {title}" if s["starred"] else title,
                    "sub": c["needs"] if c and s["bucket"] == "needs" else f"{s['label']} · {s['ago']}"})
    for r in snap.get("routines", []):
        if r["agent"] == root and (r["failing"] or r["attention"]):
            why = "Routine " + r["status"].replace("_", " ") if r["failing"] \
                else (routines.headline(r["attention"]) or "Routine found something") + routines.repeats(r["attention"])
            out.append({"id": r["id"], "icon": "routine", "title": r["name"], "sub": why})
    fus = sorted((f for f in _open_followups(snap, root) if f["due"] != "upcoming"), key=lambda f: f["at"])
    for f in fus[:FOLLOWUPS_MAX]:
        out.append({"id": f["id"], "icon": "followup", "title": f["title"], "sub": f"Follow-up · {f['when']}"})
    more = len(out) - ROWS_MAX
    if more > 0:
        out = out[:ROWS_MAX] + [{"id": None, "title": f"+{more} more", "sub": "Open the board"}]
    return out


def layout(agents: list[dict], width: float, named_w, compact_w: float, gap: float, needs_weight: float,
           full_min: float = 180, full_max: float = 320) -> list[tuple]:
    """(agent, x0, x1) per segment. Quiet agents show their name while the strip has room for it and
    shrink to the avatar only when it does not; busy agents share whatever is left, up to full_max each."""
    if not agents:
        return []
    quiet = [a for a in agents if a["compact"]]
    room = width - 12 - gap * (len(agents) - 1)
    named = sum(named_w(a) for a in quiet) + full_min * (len(agents) - len(quiet)) <= room
    quiet_w = [named_w(a) if named or a.get("drawer") else compact_w for a in quiet]
    weight = lambda a: needs_weight if a["state"] == "needs" else 1
    weights = sum(weight(a) for a in agents if not a["compact"])
    free = room - sum(quiet_w)
    spans, x, q = [], 6.0, iter(quiet_w)
    for a in agents:
        w = next(q) if a["compact"] else min(free * weight(a) / weights, full_max)
        spans.append((a, x, x + w))
        x += w + gap
    return spans


EDGE_TOLERANCE = 24   # macOS tiling leaves a small margin, so "reaches the edge" is approximate
MIN_WINDOW_H = 120


def clear_of_chip(win: tuple, chip_rect: tuple, usable: tuple, gap: float) -> tuple | None:
    """Rects are (x, y, w, h), y down. Only a window reaching the screen edge past the chip (a fill or
    a tile) is pulled back; one placed over the chip by hand stays."""
    wx, wy, ww, wh = win
    cx, cy, cw, ch = chip_rect
    ux, uy, uw, uh = usable
    if wx >= cx + cw or wx + ww <= cx or wy >= cy + ch or wy + wh <= cy:
        return None
    if cy + ch / 2 > uy + uh / 2:
        if wy + wh < uy + uh - EDGE_TOLERANCE:
            return None
        h = cy - gap - wy
        return (wx, wy, ww, h) if h >= MIN_WINDOW_H else None
    if wy > uy + EDGE_TOLERANCE:
        return None
    top = cy + ch + gap
    h = wy + wh - top
    return (wx, top, ww, h) if h >= MIN_WINDOW_H else None
