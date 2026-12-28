"""Claude Code: what it leaves on disk, how its hooks speak, how to run it.

Two sources on disk:
  * ~/.claude/sessions/<pid>.json — live runtime status per running
    process (sessionId, cwd, name, status busy|idle). Authoritative for
    "is Claude processing right now".
  * ~/.claude/projects/<slug>/<sessionId>.jsonl — transcripts. Give us
    cwd, timestamps, the last user prompt and the last assistant text.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from .. import osdep
from ..osdep import pid_alive, replace
from ..paths import NIZAM_DIR
from .base import (ACTIVITY, ANSWERED, ENDED, NEEDS, TURN_DONE, WORKING, HeadlessResult, Limit, Provider, Runtime,
                   Signal, Transcript)

CLAUDE_DIR = Path.home() / ".claude"
CLAUDE_PROJECTS = CLAUDE_DIR / "projects"
CLAUDE_SESSIONS = CLAUDE_DIR / "sessions"      # runtime status files (Claude >= 2.1.158)
CLAUDE_SETTINGS = CLAUDE_DIR / "settings.json"
CLAUDE_JSON = Path.home() / ".claude.json"
SKILL_DST = CLAUDE_DIR / "skills" / "nizam" / "SKILL.md"
# The Claude app's own data folder: Electron's userData, which Windows keeps under %APPDATA%.
DESKTOP_SESSIONS = (Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") if sys.platform == "win32"
                    else Path.home() / "Library" / "Application Support") / "Claude" / "claude-code-sessions"
_DESKTOP_ID = re.compile(r"^local_[A-Za-z0-9-]{1,64}$")

TAIL_BYTES = 256 * 1024
MAX_TAIL_BYTES = 16 * 1024 * 1024
MIN_VERSION = (2, 1, 158)
TESTED_VERSION = (2, 1, 278)   # newest Claude Code this was run against
PENDING_TOOLS = {"ExitPlanMode": "Plan to review", "AskUserQuestion": "Asking you"}
TASK_ENDED = {"completed", "failed", "killed", "stopped"}
_NOTIFICATION = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
_TASK_ID = re.compile(r"<task-id>([\w-]+)</task-id>")
_STATUS = re.compile(r"<status>(\w+)</status>")
_EXPIRED = re.compile(r"<event>\[Monitor expired\b")

HOOK_EVENTS = {
    "SessionStart": None,
    "UserPromptSubmit": None,
    "Stop": None,
    "SessionEnd": None,
    "Notification": "permission_prompt|idle_prompt|elicitation_dialog|elicitation_url_dialog|agent_needs_input",
    "PreToolUse": "AskUserQuestion|ExitPlanMode",
    "PostToolUse": "AskUserQuestion|ExitPlanMode",
    "ElicitationResult": None,
}
HOOK_SCRIPT = Path(__file__).resolve().parents[1] / "hook.py"
WINDOWS = sys.platform == "win32"
MARK = "nizam/hook.py"
STATUSLINE_SCRIPT = Path(__file__).resolve().parents[1] / "statusline.py"
STATUSLINE_MARK = "nizam/statusline.py"
USAGE_FILE = NIZAM_DIR / "usage-claude.json"
USAGE_ROWS_FILE = NIZAM_DIR / "usage-claude-rows.json"   # /usage's meters, polled
USAGE_POLL_SECS = 15 * 60
USAGE_TIMEOUT = 60
# rate_limits keys (Claude >= 2.1.251) -> label, length of the window
LIMIT_WINDOWS = {"five_hour": ("5-hour", 5 * 3600.0), "seven_day": ("Weekly", 7 * 86400.0)}
# /usage row group -> label, length of the window; and the unscoped kinds the status line also reports
USAGE_GROUPS = {"session": LIMIT_WINDOWS["five_hour"], "weekly": LIMIT_WINDOWS["seven_day"]}
STATUS_LINE_KINDS = {"session": "five_hour", "weekly_all": "seven_day"}

NEEDS_EVENTS = {
    ("Notification", "permission_prompt"): "Permission needed",
    ("Notification", "elicitation_dialog"): "Input needed",
    ("Notification", "elicitation_url_dialog"): "Input needed",
    ("Notification", "agent_needs_input"): "Input needed",
    ("PreToolUse", "AskUserQuestion"): "Asking you",
    ("PreToolUse", "ExitPlanMode"): "Plan to review",
}
EVENT_KINDS = {"UserPromptSubmit": WORKING, "PostToolUse": WORKING, "SessionStart": WORKING,
               "Stop": TURN_DONE, "SessionEnd": ENDED, "ElicitationResult": ANSWERED}
ENV_MARKERS = ("AI_AGENT", "ENABLE_CLAUDEAI_MCP_SERVERS")
QUICK_MODEL = "haiku"
DEFAULT_EFFORT = "medium"
_RC_SESSION = re.compile(r"https://claude\.ai/code/session_[A-Za-z0-9]+")
_RC_ENVIRONMENT = re.compile(r"https://claude\.ai/code\?environment=env_[A-Za-z0-9]+")
_BRIDGE_ID = re.compile(r"^session_[A-Za-z0-9]+$")
_SESSION_ID = re.compile(r"^[0-9a-fA-F-]{8,64}$")


def _pid_alive(pid: int) -> bool:
    return pid_alive(pid)


def read_runtimes() -> dict[str, Runtime]:
    """Live runtime records keyed by sessionId. Stale files (dead pid) are
    reported with status 'exited' so callers can distinguish 'Claude is
    idle' from 'Claude is gone'."""
    out: dict[str, Runtime] = {}
    if not CLAUDE_SESSIONS.is_dir():
        return out
    for f in CLAUDE_SESSIONS.glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            pid = int(d.get("pid") or f.stem)
            sid = d.get("sessionId")
            if not sid:
                continue
            status = d.get("status") or "idle"
            if not _pid_alive(pid):
                status = "exited"
            bridge = d.get("bridgeSessionId")
            rt = Runtime(pid=pid, session_id=sid, cwd=d.get("cwd") or "",
                         status=status, name=d.get("name"),
                         updated_at=(d.get("statusUpdatedAt") or d.get("updatedAt") or 0) / 1000,
                         started_at=(d.get("startedAt") or 0) / 1000,
                         remote_url=(f"https://claude.ai/code/{bridge}"
                                     if isinstance(bridge, str) and _BRIDGE_ID.match(bridge) else None))
            prev = out.get(sid)
            if prev is None or rt.updated_at > prev.updated_at:
                out[sid] = rt
        except (OSError, ValueError):
            continue
    return out


def _parse_ts(s: str | None) -> float | None:
    if not s:
        return None
    from datetime import datetime
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _read_json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _window(w) -> dict | None:
    return w if isinstance(w, dict) and isinstance(w.get("used_percentage"), (int, float)) else None


def _usage_row(r, seen_at: float) -> Limit | None:
    """One of /usage's meter rows, e.g. {"kind": "weekly_scoped", "group": "weekly", "percent": 85,
    "resets_at": "<iso>", "scope": {"model": {"display_name": "Fable"}}}."""
    if not isinstance(r, dict) or not isinstance(r.get("percent"), (int, float)):
        return None
    group = str(r.get("group") or "")
    label, window = USAGE_GROUPS.get(group, (group.replace("_", " ").capitalize() or "Plan", None))
    scope = r.get("scope")
    if not isinstance(scope, dict):
        scope = {}
    name = next((s["display_name"] for s in (scope.get("model"), scope.get("surface"))
                 if isinstance(s, dict) and isinstance(s.get("display_name"), str)), None)
    resets = r.get("resets_at")
    return Limit(f"{label} ({name})" if name else label, float(r["percent"]),
                 _parse_ts(resets) if isinstance(resets, str) else None, seen_at, window)


def _usage_rows(stdout: str) -> list[dict] | None:
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        report = ev.get("usage_report") if isinstance(ev, dict) else None
        if isinstance(report, dict):
            limits = report.get("rate_limits")
            rows = limits.get("limits") if isinstance(limits, dict) else None
            return rows if isinstance(rows, list) else None
    return None


def _user_text(content) -> str | None:
    """Text of a real user prompt; None for tool_result-only entries."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        if parts:
            return "\n".join(parts)
    return None


def _strip_system_noise(text: str) -> str:
    # Local command echoes and system-reminder wrappers aren't the user's words.
    if text.startswith("<") and any(k in text[:80] for k in (
            "command-name", "system-reminder", "local-command", "task-notification",
            "task-status")):
        return ""
    if text.startswith("[Image:") and text.count("\n") == 0:
        return ""
    return text.strip()


def _assistant_text(content) -> str:
    out = []
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text" and b.get("text"):
            out.append(b["text"])
        elif b.get("type") == "tool_use":
            name, inp = b.get("name", ""), b.get("input") or {}
            if name == "AskUserQuestion":
                out.append("[asks] " + json.dumps(inp.get("questions"), ensure_ascii=False)[:1500])
            elif name == "ExitPlanMode":
                out.append("[plan for approval] " + str(inp.get("plan", ""))[:2000])
            else:
                out.append(f"[tool {name}]")
    return "\n".join(out)


def typed(session_id: str) -> list[str]:
    if not _SESSION_ID.match(session_id):
        return []
    path = next(CLAUDE_PROJECTS.glob(f"*/{session_id}.jsonl"), None)
    out: list[str] = []
    try:
        with open(path or "", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if '"human"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict) or e.get("isSidechain") or e.get("isMeta"):
                    continue
                # A message sent while a turn runs is kept as an attachment.
                src = e.get("attachment") if e.get("type") == "attachment" else e if e.get("type") == "user" else None
                if not isinstance(src, dict) or (src.get("origin") or {}).get("kind") != "human":
                    continue
                text = _user_text(src.get("prompt") if src is not e else (e.get("message") or {}).get("content"))
                if text and (text := _strip_system_noise(text)):
                    out.append(text)
    except OSError:
        pass
    return out


def conversation_tail(session_id: str, chars: int) -> str:
    if not _SESSION_ID.match(session_id):
        return ""
    path = next(CLAUDE_PROJECTS.glob(f"*/{session_id}.jsonl"), None)
    try:
        with open(path or "", "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - TAIL_BYTES))
            lines = f.read().split(b"\n")[1 if size > TAIL_BYTES else 0:]
    except OSError:
        return ""
    turns: list[tuple[str, list[str]]] = []
    for raw in lines:
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        role = e.get("type") if isinstance(e, dict) else None
        if role not in ("user", "assistant") or e.get("isSidechain") or e.get("isMeta"):
            continue
        content = (e.get("message") or {}).get("content")
        text = _strip_system_noise(_user_text(content) or "") if role == "user" else _assistant_text(content).strip()
        if not text:
            continue
        if turns and turns[-1][0] == role:
            turns[-1][1].append(text)
        else:
            turns.append((role, [text]))
    out, used = [], 0
    for role, parts in reversed(turns):
        block = ("PERSON" if role == "user" else "CLAUDE") + ":\n" + "\n".join(parts)
        if used + len(block) > chars:
            out.append(block[len(block) - (chars - used):])
            break
        out.append(block)
        used += len(block)
    return "\n\n".join(reversed(out))


def _track_task(bg: dict, r: dict, ts: float) -> None:
    if r.get("backgroundTaskId"):
        bg[r["backgroundTaskId"]] = ("shell", ts)
    elif r.get("isAsync") and r.get("agentId"):
        bg[r["agentId"]] = ("agent", ts)
    elif r.get("taskId"):
        bg[r["taskId"]] = ("monitor" if "persistent" in r or "timeoutMs" in r else "task", ts)
    elif r.get("task_id") and str(r.get("message", "")).startswith("Successfully stopped"):
        bg.pop(r["task_id"], None)


def _end_tasks(bg: dict, e: dict) -> None:
    # Monitor events arrive as notifications too; only the final one carries a <status>, or says it expired.
    if e.get("type") == "user":
        text = _user_text((e.get("message") or {}).get("content")) or ""
    elif e.get("type") == "attachment":
        text = str((e.get("attachment") or {}).get("prompt") or "")
    elif e.get("type") == "queue-operation":
        text = str(e.get("content") or "")
    else:
        return
    for block in _NOTIFICATION.findall(text):
        tid, status = _TASK_ID.search(block), _STATUS.search(block)
        if tid and ((status and status.group(1) in TASK_ENDED) or _EXPIRED.search(block)):
            bg.pop(tid.group(1), None)


_tasks: dict[Path, tuple[int, bytes, dict]] = {}
_SEAM = 64


def _background(path: Path, f) -> dict[str, tuple[str, float]]:
    """Tasks still running, across the whole file since screenshots can put a launch megabytes back."""
    offset, seam, bg = _tasks.get(path, (0, b"", {}))
    f.seek(max(0, offset - _SEAM))
    if f.read(len(seam)) != seam:
        offset, seam, bg = 0, b"", {}
    f.seek(offset)
    bg = dict(bg)
    for raw in f:
        if not raw.endswith(b"\n"):
            break           # still being written
        offset += len(raw)
        seam = (seam + raw)[-_SEAM:]
        if b"toolUseResult" not in raw and b"task-notification" not in raw:
            continue
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if b"task-notification" in raw:
            _end_tasks(bg, e)
        if e.get("type") in ("user", "assistant") and not e.get("isSidechain") \
                and isinstance(e.get("toolUseResult"), dict):
            _track_task(bg, e["toolUseResult"], _parse_ts(e.get("timestamp")) or 0.0)
    _tasks[path] = (offset, seam, bg)
    return dict(bg)


def _has_live_state(lines: list[bytes]) -> bool:
    messages, replied = 0, False
    for raw in filter(None, lines):
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if e.get("type") not in ("user", "assistant") or e.get("isSidechain"):
            continue
        messages += 1
        content = (e.get("message") or {}).get("content")
        if e["type"] == "assistant" and isinstance(content, list):
            replied = replied or any(isinstance(b, dict) and b.get("type") == "text" and b.get("text") for b in content)
    return messages >= 2 and replied


def _tail_lines(f, size: int) -> list[bytes]:
    """The file's last lines, reaching back to a reply: one screenshot can outweigh TAIL_BYTES."""
    reach = TAIL_BYTES
    while True:
        f.seek(max(0, size - reach))
        tail = f.read()
        lines = tail[tail.find(b"\n") + 1:].split(b"\n")
        if reach >= min(size, MAX_TAIL_BYTES) or _has_live_state(lines):
            return lines
        reach *= 2


def read_transcript(path: Path, full: bool = False) -> Transcript | None:
    try:
        st = path.stat()
    except OSError:
        return None
    t = Transcript(session_id=path.stem, path=path, cwd="", mtime=st.st_mtime, provider="claude")
    try:
        with open(path, "rb") as f:
            if not full and st.st_size > TAIL_BYTES:
                # Head for cwd/first prompt/summary, tail for the live state.
                head = f.read(64 * 1024)
                lines = head.split(b"\n") + _tail_lines(f, st.st_size)
            else:
                lines = f.read().split(b"\n")
            t.background = _background(path, f)
    except OSError:
        return None
    scripted = typed = False
    for raw in lines:
        if not raw.strip():
            continue
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        typ = e.get("type")
        if typ == "summary":
            t.summary = e.get("summary") or t.summary
            continue
        if typ in ("custom-title", "ai-title"):
            t.custom_title = e.get("customTitle") or e.get("aiTitle") or e.get("title") or t.custom_title
            continue
        if typ not in ("user", "assistant") or e.get("isSidechain"):
            continue
        t.entries += 1
        if ep := e.get("entrypoint"):
            if not ep.startswith("sdk"):
                typed = True
            elif t.entries == 1:
                scripted = True
        if not t.cwd and e.get("cwd"):
            t.cwd = e["cwd"]
        ts = _parse_ts(e.get("timestamp"))
        if ts:
            t.first_ts = t.first_ts or ts
            t.last_ts = ts
        msg = e.get("message") or {}
        content = msg.get("content")
        if typ == "user":
            txt = _user_text(content)
            if txt is not None:
                txt = _strip_system_noise(txt)
                if txt:
                    t.last_role = "user"
                    t.last_user_prompt = txt
                    t.last_prompt_ts = ts or t.last_prompt_ts
                    if not t.first_user_prompt:
                        t.first_user_prompt = txt
        else:
            t.last_role = "assistant"
            texts, tools = [], []
            for b in (content if isinstance(content, list) else []):
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and b.get("text"):
                    texts.append(b["text"])
                elif b.get("type") == "tool_use":
                    tools.append(b.get("name", ""))
            if texts:
                t.last_assistant_text = "\n".join(texts)
            t.last_assistant_tools = tools
    t.scripted = scripted and not typed
    if t.last_role == "assistant":
        t.pending_label = next((PENDING_TOOLS[n] for n in PENDING_TOOLS if n in t.last_assistant_tools), None)
    if not t.cwd:
        return None
    return t


_cache: dict[Path, tuple[float, Transcript | None]] = {}


def iter_transcripts(max_age_secs: float) -> list[Transcript]:
    """Top-level transcripts touched within max_age_secs. Sub-agent
    transcripts live in <session>/subagents/ and are skipped on purpose.
    Parsed results are cached by mtime so a quiet refresh costs stats only."""
    cutoff = time.time() - max_age_secs
    out: list[Transcript] = []
    if not CLAUDE_PROJECTS.is_dir():
        return out
    for d in CLAUDE_PROJECTS.iterdir():
        if not d.is_dir():
            continue
        for f in d.glob("*.jsonl"):
            try:
                mtime = f.stat().st_mtime
            except OSError:
                continue
            if mtime < cutoff:
                continue
            hit = _cache.get(f)
            if hit and hit[0] == mtime:
                t = hit[1]
            else:
                t = read_transcript(f)
                _cache[f] = (mtime, t)
            if t and t.entries >= 2:
                out.append(t)
    return out


def _load_settings() -> dict:
    try:
        return json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_settings(d: dict) -> None:
    bak = CLAUDE_SETTINGS.with_suffix(".json.bak-nizam")
    if CLAUDE_SETTINGS.exists() and not bak.exists():
        shutil.copy2(CLAUDE_SETTINGS, bak)
    CLAUDE_SETTINGS.parent.mkdir(parents=True, exist_ok=True)   # Nizam installed before Claude Code
    tmp = CLAUDE_SETTINGS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    replace(tmp, CLAUDE_SETTINGS)


def _strip_ours(hooks: dict) -> dict:
    out = {}
    for ev, groups in hooks.items():
        kept = []
        for g in groups or []:
            inner = [h for h in g.get("hooks", []) if MARK not in str(h.get("command", ""))]
            if inner:
                kept.append({**g, "hooks": inner})
        if kept:
            out[ev] = kept
    return out


def _unwrap_statusline(d: dict) -> None:
    """Put the user's own status line command back where ours wraps it."""
    sl = d.get("statusLine")
    if not isinstance(sl, dict) or STATUSLINE_MARK not in str(sl.get("command", "")):
        return
    theirs = shlex.split(sl["command"])[3:]
    if theirs and theirs[0]:
        sl["command"] = theirs[0]
    else:
        d.pop("statusLine")


def _cmd_path(p, quote: bool = True) -> str:
    """A path inside a hook or status line command. On Windows Claude runs those through Git Bash,
    which takes C:/... paths, and forward slashes keep MARK matching."""
    if WINDOWS:
        return shlex.quote(Path(p).as_posix())
    return shlex.quote(str(p)) if quote else str(p)


class Claude(Provider):
    name = "claude"
    cli = "claude"
    cli_dirs = (CLAUDE_DIR / "local",)
    desktop_app = "Claude"
    permission_modes = ("acceptEdits", "plan", "auto", "default")
    _usage_tried = 0.0

    def transcripts(self, max_age_secs: float) -> list[Transcript]:
        return iter_transcripts(max_age_secs)

    def runtimes(self) -> dict[str, Runtime]:
        return read_runtimes()

    def marks_agent(self, folder: Path) -> bool:
        if (folder / "CLAUDE.md").is_file():
            return True
        dot = folder / ".claude"
        if dot.is_dir():
            # Claude drops settings.local.json wherever you grant a permission;
            # only a deliberately configured .claude folder marks an agent.
            try:
                return any(c.name != "settings.local.json" for c in dot.iterdir())
            except OSError:
                # macOS privacy (e.g. ~/Documents) lets the folder be seen but not listed.
                return False
        return False

    def install_hooks(self) -> list[str]:
        d = _load_settings()
        hooks = _strip_ours(d.get("hooks") or {})
        command = f"{_cmd_path(sys.executable or 'python3', False)} {_cmd_path(HOOK_SCRIPT, False)} {self.name}"
        for ev, matcher in HOOK_EVENTS.items():
            g = {"hooks": [{"type": "command", "command": command, "timeout": 5, "async": True}]}
            if matcher:
                g["matcher"] = matcher
            hooks.setdefault(ev, []).append(g)
        d["hooks"] = hooks
        # The status line is the only place Claude reports plan usage, and there is one slot: wrap what is there.
        _unwrap_statusline(d)
        sl = d.get("statusLine") if isinstance(d.get("statusLine"), dict) else {}
        theirs = sl.get("command", "") if sl.get("type", "command") == "command" else ""
        if theirs or not sl:
            wrapped = f"{_cmd_path(sys.executable or 'python3')} {_cmd_path(STATUSLINE_SCRIPT)} {self.name}"
            d["statusLine"] = {**sl, "type": "command",
                               "command": f"{wrapped} {shlex.quote(theirs)}" if theirs else wrapped}
        _save_settings(d)
        return [f"✓ hooks installed in {CLAUDE_SETTINGS} (backup: settings.json.bak-nizam)",
                "  Live sessions pick them up on their next event; no restart needed."]

    def uninstall_hooks(self) -> list[str]:
        d = _load_settings()
        d["hooks"] = _strip_ours(d.get("hooks") or {})
        if not d["hooks"]:
            d.pop("hooks")
        _unwrap_statusline(d)
        _save_settings(d)
        return ["✓ nizam hooks removed"]

    def install_skill(self, src: Path) -> list[str]:
        SKILL_DST.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, SKILL_DST)
        return [f"✓ /nizam skill installed at {SKILL_DST}"]

    def uninstall_skill(self) -> list[str]:
        if not SKILL_DST.exists():
            return []
        SKILL_DST.unlink()
        return ["✓ /nizam skill removed"]

    def _version_check(self) -> tuple[bool, str]:
        exe = shutil.which(self.cli) or next((str(d / self.cli) for d in self.cli_dirs if (d / self.cli).exists()), None)
        if not exe:
            return False, "! claude CLI not found on PATH"
        try:
            out = subprocess.run([*osdep.cli_argv(exe), "--version"], capture_output=True, text=True, timeout=15,
                                 stdin=subprocess.DEVNULL).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
        if not m:
            return True, "! claude version: could not be read"
        v = tuple(int(x) for x in m.groups())
        dotted = ".".join(map(str, v))
        if v < MIN_VERSION:
            return False, f"! claude {dotted} is older than {'.'.join(map(str, MIN_VERSION))}; live status will be missing"
        if v > TESTED_VERSION:
            # Not a failure: what is read from ~/.claude is undocumented, so a newer release is only a suspect.
            return True, (f"! claude {dotted} is newer than the last one tested ({'.'.join(map(str, TESTED_VERSION))}); "
                          "if the board looks wrong, upgrade Nizam")
        return True, f"claude version: {dotted}"

    def doctor(self) -> tuple[bool, list[str]]:
        version_ok, version_line = self._version_check()
        ours = sum(1 for gs in (_load_settings().get("hooks") or {}).values() for g in gs
                   for h in g.get("hooks", []) if MARK in str(h.get("command", "")))
        runtime_files = len(list(CLAUDE_SESSIONS.glob("*.json"))) if CLAUDE_SESSIONS.is_dir() else 0
        wrapped = STATUSLINE_MARK in str((_load_settings().get("statusLine") or {}).get("command", ""))
        return version_ok and ours == len(HOOK_EVENTS), [version_line, f"hooks installed: {ours}/{len(HOOK_EVENTS)}",
                                                         f"runtime files: {runtime_files}",
                                                         f"plan usage: {'status line wired' if wrapped else 'not wired'}"]

    def limits(self, now: float) -> list[Limit]:
        # Only /usage has per-model meters; a newer status line has the fresher number for the two it shares.
        line, rows = _read_json(USAGE_FILE), _read_json(USAGE_ROWS_FILE)
        line_ts, rows_ts = line.get("ts", 0), rows.get("ts", 0)
        reported = line.get("rate_limits")
        if not isinstance(reported, dict):
            reported = {}
        out, covered = [], set()
        for r in rows.get("limits") or []:
            lim = _usage_row(r, rows_ts)
            if lim is None:
                continue
            key = STATUS_LINE_KINDS.get(r.get("kind"))
            covered.add(key)
            w = _window(reported.get(key))
            if key and line_ts > rows_ts and w:
                lim.used, lim.resets_at, lim.seen_at = float(w["used_percentage"]), w.get("resets_at"), line_ts
            out.append(lim)
        if line_ts > rows_ts:
            for key, (label, window) in LIMIT_WINDOWS.items():
                w = _window(reported.get(key))
                if key not in covered and w:
                    out.append(Limit(label, float(w["used_percentage"]), w.get("resets_at"), line_ts, window))
        for lim in out:
            if lim.resets_at and lim.resets_at <= now:     # the window rolled over with nothing reported since
                lim.used, lim.resets_at = 0.0, None
        return sorted(out, key=lambda l: l.window_secs or float("inf"))

    def claim_usage_poll(self, now: float) -> bool:
        # Usage only moves when Claude is used, and the status line ticks when it is.
        rows_ts = _read_json(USAGE_ROWS_FILE).get("ts", 0)
        if _read_json(USAGE_FILE).get("ts", 0) <= rows_ts or now - max(rows_ts, self._usage_tried) < USAGE_POLL_SECS:
            return False
        self._usage_tried = now
        return True

    def poll_usage(self, exe: str, env: dict[str, str]) -> None:
        # /usage runs locally, spending nothing; no settings sources means no hooks, so it never lands on the board.
        try:
            out = subprocess.run([*osdep.cli_argv(exe), "-p", "/usage", "--output-format", "stream-json", "--verbose",
                                  "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config"],
                                 capture_output=True, text=True, timeout=USAGE_TIMEOUT, env=env,
                                 stdin=subprocess.DEVNULL, cwd=str(NIZAM_DIR)).stdout
        except (OSError, subprocess.SubprocessError) as e:
            sys.stderr.write(f"usage poll failed: {e}\n")
            return
        rows = _usage_rows(out)
        if rows is None:
            sys.stderr.write("usage poll: no usage rows in the reply\n")
            return
        tmp = USAGE_ROWS_FILE.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"ts": time.time(), "limits": rows}), encoding="utf-8")
        replace(tmp, USAGE_ROWS_FILE)

    def signal(self, event: dict) -> Signal:
        name = event.get("hook_event_name")
        key = (name, event.get("notification_type") or event.get("tool_name") or event.get("matcher"))
        if key in NEEDS_EVENTS:
            return Signal(NEEDS, NEEDS_EVENTS[key], event.get("question") or event.get("message") or "")
        return Signal(EVENT_KINDS.get(name or "", ACTIVITY))

    def start_command(self, session_id: str, prompt: str, permission_mode: str, remote: str | None = None) -> str:
        cmd = f"claude{self._remote(remote)} --session-id {session_id}"
        if permission_mode in self.permission_modes and permission_mode != "default":
            cmd += f" --permission-mode {permission_mode}"
        if prompt.strip():
            cmd += " " + shlex.quote(prompt.strip())
        return cmd

    def resume_command(self, session_id: str, remote: str | None = None) -> str:
        return f"claude{self._remote(remote)} --resume {shlex.quote(session_id)}"

    def _remote(self, name: str | None) -> str:
        # Its name is optional, so the flag goes first: what follows a bare one must be another flag.
        if name is None or not self.remote_ready():
            return ""
        return " --remote-control" + (" " + shlex.quote(name) if name else "")

    def remote_ready(self) -> bool:
        # Remote control needs a claude.ai sign-in, which an API key alone is not.
        try:
            account = json.loads(CLAUDE_JSON.read_text(encoding="utf-8")).get("oauthAccount")
        except (OSError, ValueError, AttributeError):
            return False
        return isinstance(account, dict) and bool(account.get("accountUuid"))

    def desktop_url(self, session_id: str) -> str | None:
        # The app files a session under its own id; the transcript's id is only a field inside.
        for f in DESKTOP_SESSIONS.glob("*/*/local_*.json"):
            try:
                meta = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            own = meta.get("sessionId")
            if meta.get("cliSessionId") == session_id and isinstance(own, str) and _DESKTOP_ID.match(own):
                return f"claude://code/continue?session={own}&source=nizam"
        return None

    def desktop_new_url(self, cwd: str, prompt: str = "") -> str | None:
        q = {"folder": cwd, **({"q": prompt} if prompt else {}), "source": "nizam"}
        return "claude://code/new?" + urlencode(q, quote_via=quote)

    def clean_env(self, env: dict[str, str]) -> dict[str, str]:
        # A child that inherits CLAUDE_CODE_CHILD_SESSION refuses to save transcripts.
        return {k: v for k, v in env.items() if not (k.startswith("CLAUDE") or k in ENV_MARKERS)}

    def session_id(self, env: dict[str, str]) -> str | None:
        return env.get("CLAUDE_CODE_SESSION_ID") or None

    def headless_command(self, exe: str, session_id: str | None, system_prompt: str, prompt: str,
                         meta: dict) -> tuple[list[str], str]:
        from ..routines import split_list
        cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--session-id", session_id,
               "--append-system-prompt", system_prompt]
        if meta.get("model"):
            cmd += ["--model", meta["model"]]
        # Without the flag a routine runs at whatever level was last saved with /effort.
        cmd += ["--effort", meta.get("effort") or DEFAULT_EFFORT]
        if meta.get("permission_mode"):
            cmd += ["--permission-mode", meta["permission_mode"]]
        for key, flag in (("allowed_tools", "--allowedTools"), ("disallowed_tools", "--disallowedTools")):
            tools = split_list(meta.get(key, ""))
            if tools:
                cmd += [flag, ",".join(tools)]
        return cmd, prompt

    def headless_result(self, line: str) -> HeadlessResult | None:
        try:
            ev = json.loads(line)
        except ValueError:
            return None
        if not isinstance(ev, dict) or ev.get("type") != "result":
            return None
        return HeadlessResult(text=str(ev.get("result") or ""), is_error=bool(ev.get("is_error")),
                              cost=ev.get("total_cost_usd"), turns=ev.get("num_turns"))

    @staticmethod
    def _chrome() -> list[str]:
        # remote-control leaves Claude in Chrome off in the sessions it spawns, whatever /chrome says.
        try:
            on = json.loads(CLAUDE_JSON.read_text(encoding="utf-8")).get("claudeInChromeDefaultEnabled")
        except (OSError, ValueError, AttributeError):
            on = False
        return ["--chrome"] if on is True else []

    def remote_command(self, exe: str, name: str, permission_mode: str) -> list[str]:
        cmd = [exe, "remote-control", "--name", name]
        if permission_mode in self.permission_modes and permission_mode != "default":
            cmd += ["--permission-mode", permission_mode]
        return cmd + self._chrome()

    def remote_task_command(self, exe: str, name: str, permission_mode: str, prompt: str) -> list[str] | None:
        # An interactive session needs a terminal; script gives it one and copies the screen to the log.
        if WINDOWS:
            return None
        cmd = ["/usr/bin/script", "-q", "/dev/null", exe, "--remote-control", name]
        if permission_mode in self.permission_modes and permission_mode != "default":
            cmd += ["--permission-mode", permission_mode]
        return cmd + self._chrome() + ["--", prompt]

    def remote_links(self, output: str) -> tuple[str | None, str | None]:
        # The status is redrawn over and over, so the newest mention of each wins.
        sessions, pages = _RC_SESSION.findall(output), _RC_ENVIRONMENT.findall(output)
        return (sessions[-1] if sessions else None), (pages[-1] if pages else None)

    def typed(self, session_id: str) -> list[str]:
        return typed(session_id)

    def conversation_tail(self, session_id: str, chars: int) -> str:
        return conversation_tail(session_id, chars)

    def structured_command(self, exe: str, system_prompt: str, schema: dict) -> list[str]:
        # --bare would be quicker still, but it only signs in with an API key, not a subscription.
        return [exe, "-p", "--model", QUICK_MODEL, "--tools", "", "--no-session-persistence",
                "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
                "--output-format", "json", "--json-schema", json.dumps(schema), "--system-prompt", system_prompt]

    def structured_result(self, stdout: str) -> dict | None:
        try:
            ev = json.loads(stdout)
        except ValueError:
            return None
        out = ev.get("structured_output") if isinstance(ev, dict) and not ev.get("is_error") else None
        return out if isinstance(out, dict) else None
