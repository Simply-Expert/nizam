"""The settings page: every setting Nizam has, read and changed in one place.

Settings live where their owners already keep them: board prefs in state.json,
the phone bot in telegram.json, start-at-login as a LaunchAgent. Settings the
menu bar app applies itself (the badge, Mac notifications, a pinned board) are
read here but changed through the app.
"""
from __future__ import annotations

import json
import re

from . import __version__, osdep, peers, reminders, sweep, telegram, terminal, update
from .followups import default_hour
from .launch import app_running, login_enabled, set_login
from .paths import STATE_FILE

PERMISSION_MODES = ("acceptEdits", "default", "plan", "auto")
DEFAULT_START_MODE = "acceptEdits"
PEER_OPEN = ("terminal", "claude")


def start_mode() -> str:
    """The permission mode sessions this Mac starts or wakes begin in."""
    try:
        mode = json.loads(STATE_FILE.read_text(encoding="utf-8"))["prefs"].get("start_mode")
    except (OSError, ValueError, KeyError):
        mode = None
    # Older versions kept it with the phone settings.
    mode = mode or telegram.load_config().get("permission_mode")
    return mode if mode in PERMISSION_MODES else DEFAULT_START_MODE


def mode_or_mine(mode) -> str:
    """A mode another Mac passed along, or this Mac's own when it passed none we know."""
    return mode if mode in PERMISSION_MODES else start_mode()


def read(board) -> dict:
    prefs = board.persist.data["prefs"]
    cfg = telegram.load_config()
    h, m = default_hour(prefs)
    info = update.poll()
    return {
        "app": {"version": __version__, "running": app_running(), "login": login_enabled(),
                "platform": "windows" if osdep.WINDOWS else "mac",
                "badge": bool(prefs.get("badge", True)), "board_pinned": bool(prefs.get("board_pinned")),
                "notifications": bool(prefs.get("notifications")),
                "launcher": prefs.get("launcher", "Terminal"), "launchers": list(terminal.LAUNCHERS),
                "terminal": terminal.terminal_for(prefs),
                "remote_control": bool(prefs.get("remote_control", True)),
                "triage": bool(prefs.get("triage")),
                "start_mode": start_mode(), "modes": list(PERMISSION_MODES),
                "current": info and info.get("current"), "latest": info and info.get("latest")},
        "followups": {"hour": f"{h:02d}:{m:02d}"},
        "sweep": {**sweep.prefs_of(prefs), "day_names": list(sweep.DAY_NAMES)},
        "peers": {"open": prefs.get("peer_open", "terminal"),
                  "list": [{"name": p["name"], "ssh": p["ssh"]} for p in prefs.get("peers") or []],
                  "status": peers.merge({"agents": [], "sessions": []}).get("peers", [])},
        "telegram": {"bot": cfg.get("bot") if cfg.get("token") else None, "paired": len(cfg.get("users") or []),
                     "notify": cfg.get("notify", "off"),
                     "away_minutes": cfg.get("away_minutes", telegram.DEFAULT_AWAY_MINUTES),
                     "idle_hours": cfg.get("idle_hours", telegram.DEFAULT_IDLE_HOURS)},
    }


def _number(v, lo: float, hi: float, what: str) -> float:
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number") from None
    if not lo <= n <= hi:
        raise ValueError(f"{what} must be between {lo:g} and {hi:g}")
    return int(n) if n == int(n) else n


def _clock(v) -> str:
    try:
        h, m = reminders.clock(" ".join(str(v).lower().split()).removeprefix("at "))
    except ValueError as e:
        raise ValueError(str(e)[:1].upper() + str(e)[1:]) from None
    return f"{h:02d}:{m:02d}"


def _peers(v) -> list[dict]:
    if not isinstance(v, list):
        raise ValueError("Other Macs is a list")
    out: list[dict] = []
    for p in v:
        name = str((p or {}).get("name") or "").strip().lower()
        ssh = str((p or {}).get("ssh") or "").strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,19}", name):
            raise ValueError("A Mac's short name is letters, digits and dashes, like mini")
        if not re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*@)?[A-Za-z0-9][A-Za-z0-9._-]*", ssh):
            raise ValueError("Reach it as user@host, like you would with ssh")
        if any(x["name"] == name for x in out):
            raise ValueError(f"Two Macs are called {name}")
        out.append({"name": name, "ssh": ssh, **({"port": int(p["port"])} if p.get("port") else {})})
    return out


def apply(board, changes: dict) -> None:
    """Change the given settings; ValueError says what was wrong, in words for the page."""
    tg: dict = {}
    for k, v in changes.items():
        if k == "launcher":
            if v not in terminal.LAUNCHERS:
                raise ValueError(f"Unknown launcher: {v}")
            # Moving to the Claude app keeps the terminal it replaces for what the app cannot open.
            board.persist.set_pref("terminal", terminal.terminal_for(board.persist.data["prefs"]))
            board.persist.set_pref("launcher", v)
            if v in terminal.TERMINALS:
                board.persist.set_pref("terminal", v)
        elif k == "terminal":
            if v not in terminal.TERMINALS:
                raise ValueError(f"Unknown terminal: {v}")
            board.persist.set_pref("terminal", v)
        elif k == "notifications" and osdep.WINDOWS:
            # On a Mac the menu bar app turns these on, once macOS has asked the user.
            if not isinstance(v, bool):
                raise ValueError("Notifications are on or off")
            board.persist.set_pref("notifications", v)
        elif k == "remote_control":
            if not isinstance(v, bool):
                raise ValueError("Reachable from your phone is on or off")
            board.persist.set_pref("remote_control", v)
        elif k == "triage":
            if not isinstance(v, bool):
                raise ValueError("Check first is on or off")
            board.persist.set_pref("triage", v)
        elif k == "sweep":
            if not isinstance(v, bool):
                raise ValueError("The morning sweep is on or off")
            board.persist.set_pref("sweep", v)
        elif k in ("sweep_at", "sweep_back"):
            hh = _clock(v)
            ok = "sweep_back" if k == "sweep_at" else "sweep_at"
            other = _clock(changes[ok]) if ok in changes else board.persist.data["prefs"].get(ok, sweep.DEFAULTS[ok])
            if (hh >= other) if k == "sweep_at" else (hh <= other):
                raise ValueError("The sweep runs before parked sessions come back")
            board.persist.set_pref(k, hh)
        elif k == "sweep_days":
            if not isinstance(v, list) or not all(type(d) is int and 0 <= d <= 6 for d in v):
                raise ValueError("Sweep days are weekdays")
            board.persist.set_pref(k, sorted(set(v)))
        elif k == "sweep_keep":
            board.persist.set_pref(k, int(_number(v, 0, 9, "Sessions to keep")))
        elif k == "followup_hour":
            board.persist.set_pref("followup_hour", _clock(v))
        elif k == "peers":
            board.persist.set_pref("peers", _peers(v))
            peers.configure(board.persist.data["prefs"])
        elif k == "peer_open":
            if v not in PEER_OPEN:
                raise ValueError(f"Unknown place to open sessions: {v}")
            board.persist.set_pref("peer_open", v)
        elif k == "login":
            set_login(bool(v))
        elif k == "notify":
            if v not in telegram.NOTIFY_MODES:
                raise ValueError(f"Unknown notify mode: {v}")
            tg["notify"] = v
        elif k == "away_minutes":
            tg["away_minutes"] = _number(v, 1, 240, "Minutes away")
        elif k == "idle_hours":
            tg["idle_hours"] = _number(v, 0, 72, "Hours")
        elif k == "start_mode":
            if v not in PERMISSION_MODES:
                raise ValueError(f"Unknown permission mode: {v}")
            board.persist.set_pref("start_mode", v)
        else:
            raise ValueError(f"Unknown setting: {k}")
    if tg:
        # Waking from the board or a terminal uses the phone settings too; only messaging needs the bot.
        if ("notify" in tg or "away_minutes" in tg) and not telegram.load_config().get("token"):
            raise ValueError("Connect the Telegram bot first")
        telegram.configure(**tg)
    board.invalidate()
