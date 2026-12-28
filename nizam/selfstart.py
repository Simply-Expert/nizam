"""Follow-ups an agent set to start by themselves, on the user's word or one of their standing rules."""
from __future__ import annotations

import hashlib
import os
import re
import time
from pathlib import Path

from . import providers, reminders
from .paths import NIZAM_DIR

RULE_FILES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "INSTRUCTIONS.md")
MIN_RULE = 15
ITEM = ("agent", "area", "cwd", "file", "date", "time", "clock", "title", "body")
KEEP = 14 * 86400        # an item can leave its file for a moment while it is edited, so forget late
# First prompts Nizam writes itself: nobody typed them, though they reach the session as typed.
_OURS = re.compile(r'^(Follow-up due \d{4}-|Self-starting follow-up, |The agent "[^"]*" (left a request|woke you)|'
                   r'This agent left a request |The script routine "|Delete the routine ")')

_PASTED = re.compile(r"<pasted_content\b.*?(</pasted_content[^>]*>|\Z)", re.S)


class Refused(Exception):
    pass


def _plain(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return " ".join(re.sub(r"[*_`]", "", text).lower().split()).strip(" .!\"'")


def _holds(text: str, quote: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(quote)}(?!\w)", _plain(text)))


def key(f: dict) -> str:
    """What was agreed to: the item's own time and text."""
    return hashlib.md5(f"{f['time']}|{' '.join(f['body'].split())}".encode()).hexdigest()


def find(followups: list[dict], fid: str, rec: dict) -> dict | None:
    """The item as agreed; else the one now under its id, which does not tell items apart by time."""
    same = [f for f in followups if f["id"] == fid and not f.get("lost")]
    return next((f for f in same if key(f) == rec["key"]), same[0] if same else None)


def renamed(followups: list[dict], rec: dict) -> dict | None:
    """The same text and time under another title or date."""
    return next((f for f in followups if f["agent"] == rec["agent"] and f["body"] and not f.get("lost")
                 and (f["title"] == rec["item"]["title"] or f["date"] == rec["item"]["date"]) and key(f) == rec["key"]), None)


def words(session_id: str) -> list[str]:
    """What a person typed in the session, leaving out the prompts Nizam started it with."""
    typed = (_PASTED.sub(" ", t).strip() for t in providers.get(None).typed(session_id) if not _OURS.match(t))
    return [t for t in typed if t]


def _in_rules(f: dict, rule: str) -> bool:
    folders = {Path(f["agent"]), Path(f["cwd"]), Path.home() / ".claude"}
    for path in (d / n for d in folders for n in RULE_FILES):
        try:
            if _holds(path.read_text(encoding="utf-8", errors="ignore"), rule):
                return True
        except OSError:
            continue
    return False


def arm(board, fid: str, session: str, said: str = "", rule: str = "", now: float | None = None) -> dict:
    """Set a follow-up to start by itself; Refused says why not."""
    now = now or time.time()
    snap = board.snapshot(0)
    same = [x for x in snap["followups"] if x["id"] == fid and not x.get("lost")]
    if not same:
        raise Refused("that follow-up is not on the board")
    if len(same) > 1:
        raise Refused("two items have that date and title; give them different titles first")
    f = same[0]
    s = next((x for x in snap["sessions"] if x["id"] == session), None)
    typed = words(session) if s else []
    if not typed:
        raise Refused("only a session the user is talking in can do this; leave the follow-up for them on the board")
    said, rule = _plain(said), _plain(rule)
    if bool(said) == bool(rule):
        raise Refused("give either the user's own words or one of the agent's standing rules")
    if said and not any(_holds(t, said) for t in typed):
        raise Refused("the user did not type those words in this session; quote them exactly")
    if rule and s["agent"] != f["agent"]:
        raise Refused("another agent's follow-up needs the user's own words")
    if rule and (len(rule) < MIN_RULE or not _in_rules(f, rule)):
        raise Refused("that rule is not in this agent's instructions; quote it exactly")
    if f["at"] <= now:
        raise Refused("its time has already passed; give it a later one in FOLLOWUPS.md first")
    if not board.persist.arm_followup(fid, {"agent": f["agent"], "basis": "said" if said else "rule", "why": said or rule,
                                            "by": session, "set": now, "at": f["at"], "key": key(f), "state": "set",
                                            "item": {k: f[k] for k in ITEM}}):
        raise Refused("it is starting by itself right now")
    board.invalidate()
    return f


def mark(followups: list[dict], armed: dict, now: float) -> None:
    """Say on each row whether it starts by itself, or why it will not after all."""
    for fid, a in list(armed.items()):
        f = find(followups, fid, a)
        if not f:
            if a["state"] != "missed":
                continue
            # Its item left the file, so the miss needs a row of its own to be seen and dismissed.
            f = {**a["item"], "id": fid, "at": a["at"], "days": 0, "due": "overdue", "when": "not started",
                 "session_id": None, "in_session": False, "lost": True}
            followups.append(f)
        state, missed = a["state"], a.get("missed")
        if state == "set" and a["key"] != key(f):
            state, missed = "missed", "Won't start by itself: its text or time changed after that was agreed."
        f["auto"] = {"state": state, "basis": a["basis"], "why": a["why"], "starts": reminders.spoken(f["at"], now),
                     **({"missed": missed} if missed else {})}


def too_late(f: dict, now: float, limit: float) -> bool:
    # An untimed item asks for a day, not a moment.
    return now - f["at"] > limit if f["time"] else f["due"] == "overdue"


def claim(fid: str, rec: dict) -> bool:
    """Whether this Nizam is the one to start it: a second one running must not start it too."""
    folder = NIZAM_DIR / "selfstart"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(folder / f"{fid.replace(':', '-')}-{rec['set']:.0f}", os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False


def prompt(f: dict, rec: dict) -> str:
    when = f["date"] + (" " + f["time"] if f.get("time") else "")
    basis = (f"I agreed to it in a session, in these words: \"{rec['why']}\"" if rec["basis"] == "said"
             else f"one of your standing rules covers it: \"{rec['why']}\"")
    return (f"Self-starting follow-up, due {when}: {f['title']}\n\n{f['body']}\n\n"
            f"This comes from {f['file']}. On {time.strftime('%Y-%m-%d %H:%M', time.localtime(rec['set']))} it was set "
            f"to start by itself because {basis}. I may not be here.\n\n"
            "First check that it should still happen: every condition the text names is met (work it depends on "
            "really finished well, no freeze or other window is in the way), and your instructions still allow it. "
            "If a condition is not met or you cannot tell, change nothing and stop.\n"
            "Otherwise do the work now without waiting for a go-ahead. That covers this work and nothing more: at a "
            "step it does not cover and your instructions tell you to ask about, stop there.\n"
            "End with a short summary whose first line is DONE, STOPPED or NEEDS YOU, and why. When it is done, record "
            "the outcome where it belongs and delete the item from that file; otherwise leave the item in place.")
