"""Status line entrypoint. Records the plan limits the tool reports to
~/.nizam/usage-<provider>.json, then prints what the user's own status line
command prints, if they had one.

`nizam install` wires it in as: statusline.py <provider> [<the user's command>]
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time


def record(provider: str, data: dict) -> None:
    limits = data.get("rate_limits")
    if not isinstance(limits, dict) or not limits:
        return
    path = os.path.join(os.path.expanduser("~"), ".nizam", f"usage-{provider}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"ts": time.time(), "rate_limits": limits}, f)
    for attempt in range(20):
        try:
            return os.replace(tmp, path)
        except PermissionError:   # Windows, while the app has the file open for a moment
            if attempt == 19:
                raise
            time.sleep(0.05)


def _git_bash() -> str | None:
    # Found through git, never on PATH: System32's bash.exe is WSL's, where C:/ paths mean nothing.
    git = shutil.which("git")
    candidates = [os.path.join(os.path.dirname(os.path.dirname(git)), "bin", "bash.exe")] if git else []
    candidates.append(os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "bin", "bash.exe"))
    return next((c for c in candidates if os.path.isfile(c)), None)


def _theirs(command: str) -> list[str] | str:
    # Claude ran their command in Git Bash on Windows, so it is written for bash, not cmd.
    bash = _git_bash() if sys.platform == "win32" else None
    return [bash, "-c", command] if bash else command


def main() -> int:
    raw = sys.stdin.buffer.read()   # UTF-8 JSON, whatever the console's code page
    try:
        record(sys.argv[1], json.loads(raw))
    except Exception:
        pass
    if len(sys.argv) > 2 and sys.argv[2]:
        try:
            cmd = _theirs(sys.argv[2])
            sys.stdout.buffer.write(subprocess.run(cmd, shell=isinstance(cmd, str), input=raw,
                                                   stdout=subprocess.PIPE).stdout)
            sys.stdout.flush()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
