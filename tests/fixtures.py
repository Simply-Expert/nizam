"""A fake ~/.claude and ~/.nizam on disk, in the formats Claude Code really writes."""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nizam import cli, settings, state
from nizam.providers import claude


def point_at(home: Path) -> list:
    dot = home / ".claude"
    (home / ".nizam").mkdir(exist_ok=True)
    return [mock.patch.object(claude, "CLAUDE_PROJECTS", dot / "projects"),
            mock.patch.object(claude, "CLAUDE_SESSIONS", dot / "sessions"),
            mock.patch.object(claude, "CLAUDE_SETTINGS", dot / "settings.json"),
            mock.patch.object(claude, "SKILL_DST", dot / "skills" / "nizam" / "SKILL.md"),
            mock.patch.object(claude, "DESKTOP_SESSIONS", home / "desktop-sessions"),
            mock.patch.object(claude, "USAGE_FILE", home / ".nizam" / "usage-claude.json"),
            mock.patch.object(claude, "USAGE_ROWS_FILE", home / ".nizam" / "usage-claude-rows.json"),
            mock.patch.object(state, "EVENTS_FILE", home / ".nizam" / "events.jsonl"),
            mock.patch.object(state, "STATE_FILE", home / ".nizam" / "state.json"),
            mock.patch.object(settings, "STATE_FILE", home / ".nizam" / "state.json"),
            mock.patch.object(state.requests_mod, "board_rows", lambda now: []),
            mock.patch.object(state.routines_mod, "hidden_sessions", lambda: {}),
            mock.patch.object(state.routines_mod, "board_rows", lambda agent, acks: []),
            mock.patch.object(state.followups_mod, "for_agent", lambda agent, hour, now: []),
            mock.patch.object(state.remote_mod, "awake", lambda: {}),
            mock.patch.object(state.remote_mod, "tasks", lambda: set())]


def fake_cli(case, folder: Path, name: str, source: str) -> str:
    """An executable `name` in folder running the Python `source`. Windows runs no shebang script, so
    there it is a .cmd that the CLI launcher resolves to the script, as it resolves npm's claude.cmd."""
    from nizam import osdep
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        exe = folder / name
        exe.write_text(f"#!{sys.executable}\n{source}")
        exe.chmod(0o755)
        return str(exe)
    script, exe = folder / f"{name}.py", folder / f"{name}.cmd"
    script.write_text(source)
    exe.write_text("@exit /b 1\r\n")
    real = osdep.cli_argv
    patch = mock.patch.object(osdep, "cli_argv",
                              lambda e: [sys.executable, str(script)] if Path(e) == exe else real(e))
    patch.start()
    case.addCleanup(patch.stop)
    return str(exe)


def home_env(home: Path) -> dict:
    """The environment of a child process whose home is `home`; Windows reads USERPROFILE, not HOME."""
    return {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}


def uninstall_hooks() -> None:
    from nizam import launch, routines
    with mock.patch.object(launch, "login_enabled", lambda: False), \
         mock.patch.object(routines, "remove_all", lambda: 0):
        cli.uninstall_hooks()


def read_transcript(path: Path):
    return claude.read_transcript(path)


def read_runtimes() -> dict:
    return claude.read_runtimes()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def user(text, ts: float, cwd: str, **extra) -> dict:
    return {"type": "user", "cwd": cwd, "timestamp": iso(ts), "message": {"role": "user", "content": text}, **extra}


def assistant(text: str, ts: float, cwd: str, tools: tuple = (), **extra) -> dict:
    content = ([{"type": "text", "text": text}] if text else []) + \
              [{"type": "tool_use", "name": t, "input": {}} for t in tools]
    return {"type": "assistant", "cwd": cwd, "timestamp": iso(ts),
            "message": {"role": "assistant", "content": content}, **extra}


def launched(result: dict, ts: float, cwd: str) -> dict:
    return user([{"type": "tool_result", "content": "started"}], ts, cwd, toolUseResult=result)


def notification(task_id: str, ts: float, cwd: str, status: str | None = "completed", queued: bool = False,
                 event: str = "tick") -> dict:
    body = f"<task-notification>\n<task-id>{task_id}</task-id>\n" + \
           (f"<status>{status}</status>\n" if status else f"<event>{event}</event>\n") + "</task-notification>"
    if queued:
        return {"type": "attachment", "timestamp": iso(ts), "attachment": {"type": "queued_command", "prompt": body}}
    return user(body, ts, cwd)


def write_transcript(home: Path, sid: str, cwd: str, entries: list, mtime: float | None = None) -> Path:
    d = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{sid}.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def write_runtime(home: Path, sid: str, cwd: str, pid: int, status: str = "idle", updated: float | None = None,
                  started: float = 0, bridge: str | None = None) -> None:
    d = home / ".claude" / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{pid}.json").write_text(json.dumps({
        "pid": pid, "sessionId": sid, "cwd": cwd, "status": status, "startedAt": int(started * 1000),
        "statusUpdatedAt": int((updated or time.time()) * 1000),
        **({"bridgeSessionId": bridge} if bridge else {})}), encoding="utf-8")


def append_event(home: Path, sid: str, name: str, ts: float, **fields) -> None:
    f = home / ".nizam" / "events.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "a", encoding="utf-8") as out:
        out.write(json.dumps({"session_id": sid, "hook_event_name": name, "ts": ts, **fields}) + "\n")


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid
