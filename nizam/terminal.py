"""Jump to a session's terminal, resume a dead one, or start a new one."""
from __future__ import annotations

import ctypes
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
import uuid
from pathlib import Path

from . import osdep, providers

_KNOWN_TERMINALS = (("Terminal.app", "Terminal"), ("iTerm", "iTerm"), ("Ghostty", "Ghostty"),
                    ("Alacritty", "Alacritty"), ("WezTerm", "WezTerm"), ("kitty", "kitty"),
                    ("Hyper", "Hyper"), ("Tabby", "Tabby"), ("Warp", "Warp"))
_DETACHED = osdep.DETACHED
# Windows: what a Claude session's parents are called when it runs in a console, not the Claude app.
_WIN_DESKTOP = "claude.exe"


def clean_env() -> dict[str, str]:
    """Environment without the markers of an agent session Nizam itself may
    have been started from."""
    return providers.clean_env()
_SAFE_ID = re.compile(r"^[0-9a-fA-F-]{8,64}$")


def _ps(pid: int, fmt: str) -> str:
    try:
        return subprocess.run(["ps", "-p", str(pid), "-o", fmt], capture_output=True,
                              text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def session_host(pid: int) -> dict:
    """{'kind': 'terminal', 'tty': 'ttys001', 'app': 'Terminal'} or {'kind': 'desktop'}.
    The controlling tty is the reliable signal; a session's own record of
    its entrypoint can say desktop even for terminal launches."""
    if osdep.WINDOWS:
        return _win_session_host(pid)
    tty = _ps(pid, "tty=")
    if tty in ("", "?", "??"):
        return {"kind": "desktop", "pid": pid}
    app = None
    cur = pid
    for _ in range(12):
        line = _ps(cur, "ppid=,command=")   # comm= truncates app paths
        if not line:
            break
        parts = line.split(None, 1)
        ppid = int(parts[0]) if parts and parts[0].isdigit() else 0
        exe = (parts[1].split()[0] if len(parts) > 1 and parts[1] else "")
        for needle, name in _KNOWN_TERMINALS:
            if needle.lower() in exe.lower():
                app = name
                break
        if app or ppid <= 1:
            break
        cur = ppid
    return {"kind": "terminal", "pid": pid, "tty": tty, "app": app}


def _win_session_host(pid: int) -> dict:
    """No ttys on Windows: a session whose parent is the Claude app runs there, anything else in a console."""
    chain = osdep.ancestors(pid, 4)
    if not chain:
        return {"kind": "desktop", "pid": pid}
    if any(name.lower() == _WIN_DESKTOP for _, name in chain[1:]):
        return {"kind": "desktop", "pid": pid}
    return {"kind": "terminal", "pid": pid, "tty": "", "app": None, "chain": [p for p, _ in chain]}


def _osascript(*lines: str) -> str:
    args = ["osascript"]
    for l in lines:
        args += ["-e", l]
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=10,
                              env=clean_env()).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def focus_terminal_tab(tty: str) -> bool:
    dev = tty if tty.startswith("/dev/") else "/dev/" + tty
    script = f'''
tell application "Terminal"
    activate
    repeat with w in windows
        try
            repeat with t in tabs of w
                if (tty of t as string) is "{dev}" then
                    set selected of t to true
                    set frontmost of w to true
                    return "found"
                end if
            end repeat
        end try
    end repeat
end tell
return "missing"'''
    return "found" in _osascript(script)


def focus_iterm_tab(tty: str) -> bool:
    dev = tty if tty.startswith("/dev/") else "/dev/" + tty
    script = f'''
tell application "iTerm"
    activate
    repeat with w in windows
        repeat with t in tabs of w
            repeat with s in sessions of t
                if (tty of s) is "{dev}" then
                    select t
                    tell s to select
                    return "found"
                end if
            end repeat
        end repeat
    end repeat
end tell
return "missing"'''
    return "found" in _osascript(script)


_TTY = re.compile(r"^ttys\d{1,4}$")
_ghostty_ids: dict[tuple[int, str], str] = {}

_GHOSTTY_NAMES = """
tell application "Ghostty"
    set out to ""
    repeat with s in terminals
        set out to out & (id of s) & (character id 9) & (name of s) & linefeed
    end repeat
    return out
end tell"""


def _set_title(tty: str, title: str) -> bool:
    title = "".join(c for c in title if c >= " " and c != "\x7f")
    try:
        fd = os.open(f"/dev/{tty}", os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        os.write(fd, f"\033]2;{title}\007".encode())
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _ghostty_names() -> dict[str, str]:
    return dict(line.split("\t", 1) for line in _osascript(_GHOSTTY_NAMES).splitlines() if "\t" in line)


def _ghostty_terminal(tty: str) -> str | None:
    """Ghostty's scripting knows no tty, so title the tty with a one-off mark and see which terminal shows it."""
    before = _ghostty_names()
    mark = f"nizam-{uuid.uuid4().hex[:12]}"
    found = None
    for _ in range(5):
        if not _set_title(tty, mark):
            return None
        found = next((tid for tid, name in _ghostty_names().items() if name == mark), None)
        if found:
            break
    # An empty title lets the session's own title return when the mark was never seen.
    _set_title(tty, before.get(found or "", ""))
    return found


def focus_ghostty_tty(pid: int, tty: str) -> bool:
    if not _TTY.match(tty):
        return False
    for _ in range(2):
        tid = _ghostty_ids.get((pid, tty)) or _ghostty_terminal(tty)
        if not tid:
            return False
        if "found" in _osascript(f'tell application "Ghostty"\nfocus terminal id {json.dumps(tid)}\n'
                                 'activate\nreturn "found"\nend tell'):
            _ghostty_ids[(pid, tty)] = tid
            return True
        _ghostty_ids.pop((pid, tty), None)
    return False


def focus_ghostty(cwd: str, titles: list[str]) -> bool:
    """Ghostty 1.3+ scripting: terminals expose title and working directory
    but not the tty. Title is the primary key (the agent sets it to the session
    title); the working directory only breaks ties, since tabs launched via
    `-e` report it empty."""
    def q(x: str) -> str:
        return json.dumps(x, ensure_ascii=False)
    wanted = [t.strip() for t in titles if t and t.strip()]
    conds = " or ".join(f"(nm contains {q(t)})" for t in wanted) or "false"
    script = f"""
tell application "Ghostty"
    set titleHits to {{}}
    set titleCwdHit to missing value
    set cwdOnly to missing value
    set cwdHits to 0
    repeat with w in windows
        repeat with tb in tabs of w
            repeat with s in terminals of tb
                set nm to name of s
                set wd to working directory of s
                if {conds} then
                    set end of titleHits to s
                    if wd is {q(cwd)} then set titleCwdHit to s
                end if
                if wd is {q(cwd)} then
                    set cwdHits to cwdHits + 1
                    set cwdOnly to s
                end if
            end repeat
        end repeat
    end repeat
    set target to missing value
    if titleCwdHit is not missing value then
        set target to titleCwdHit
    else if (count of titleHits) is 1 then
        set target to item 1 of titleHits
    else if (count of titleHits) is 0 and cwdHits is 1 then
        set target to cwdOnly
    end if
    if target is missing value then return "missing"
    focus target
    activate
    return "found"
end tell"""
    return "found" in _osascript(script)


def _close_terminal_tab(tty: str) -> bool:
    dev = tty if tty.startswith("/dev/") else "/dev/" + tty
    script = f'''
tell application "Terminal"
    repeat with w in windows
        try
            repeat with t in tabs of w
                if (tty of t as string) is "{dev}" then
                    if (count of tabs of w) is 1 then
                        close w
                    else
                        do script "exit" in t
                    end if
                    return "closed"
                end if
            end repeat
        end try
    end repeat
end tell
return "missing"'''
    return "closed" in _osascript(script)


def _close_iterm_tab(tty: str) -> bool:
    dev = tty if tty.startswith("/dev/") else "/dev/" + tty
    script = f'''
tell application "iTerm"
    repeat with w in windows
        repeat with t in tabs of w
            repeat with s in sessions of t
                if (tty of s) is "{dev}" then
                    tell s to close
                    return "closed"
                end if
            end repeat
        end repeat
    end repeat
end tell
return "missing"'''
    return "closed" in _osascript(script)


def closable(pid: int) -> bool:
    """Whether a live session sits somewhere Nizam can close: a terminal tab, or its own background."""
    from .remote import background
    return background(pid) or session_host(pid)["kind"] == "terminal"


def close_session(pid: int) -> bool:
    """End a live session and close the tab that showed it; True once the session is gone.
    It stays resumable: only the process and its window go."""
    from .remote import background, release
    if background(pid):
        return release(pid)
    host = session_host(pid)
    if host["kind"] != "terminal":
        return False
    tty, app = host["tty"], host.get("app")
    # Looked up first: once the session exits, the tab's title is the shell's again.
    ghostty = None
    if app == "Ghostty" and _TTY.match(tty):
        ghostty = _ghostty_ids.pop((pid, tty), None) or _ghostty_terminal(tty)
    try:
        osdep.terminate(pid)
    except ProcessLookupError:
        pass
    except PermissionError:
        return False
    except OSError:   # Windows: gone between the check and the kill
        pass
    alive = osdep.pid_alive if osdep.WINDOWS else (lambda p: bool(_ps(p, "pid=")))
    deadline = time.time() + 5.0
    while alive(pid) and time.time() < deadline:
        time.sleep(0.2)
    if alive(pid):
        return False
    if app == "Terminal":
        _close_terminal_tab(tty)
    elif app == "iTerm":
        _close_iterm_tab(tty)
    elif ghostty:
        _osascript(f'tell application "Ghostty" to close terminal id {json.dumps(ghostty)}')
    return True


def open_in_desktop(session_id: str, provider: str | None = None) -> bool:
    url = providers.get(provider).desktop_url(session_id) if _SAFE_ID.match(session_id) else None
    if not url:
        return False
    osdep.open_url(url, clean_env())
    return True


def focus(pid: int, cwd: str = "", titles: list[str] | None = None, provider: str | None = None,
          session_id: str = "") -> bool:
    host = session_host(pid)
    if host["kind"] == "desktop":
        if open_in_desktop(session_id, provider):
            return True
        app = providers.get(provider).desktop_app
        if not app or osdep.WINDOWS:
            return False
        subprocess.Popen(["open", "-a", app], env=clean_env(), **_DETACHED)
        return True
    if osdep.WINDOWS:
        return osdep.raise_window(host.get("chain") or [pid], titles or [])
    app = host.get("app")
    if app == "Terminal" and focus_terminal_tab(host["tty"]):
        return True
    if app == "iTerm" and focus_iterm_tab(host["tty"]):
        return True
    if app == "Ghostty" and focus_ghostty_tty(pid, host["tty"]):
        return True
    if app == "Ghostty" and cwd and focus_ghostty(cwd, titles or []):
        return True
    if app:
        subprocess.Popen(["open", "-a", app], env=clean_env(), **_DETACHED)
        return True
    return False


def _ghostty_new_window(shell_cmd: str, run: bool) -> bool:
    """Open a window in the running Ghostty (never a second instance) and
    type the command into its shell, so shell integration and the working
    directory stay intact and the tab is scriptable afterwards."""
    text = json.dumps(shell_cmd, ensure_ascii=False)
    enter = 'send key "enter" to t' if run else ""
    script = f"""
tell application "Ghostty"
    activate
    set w to new window
    delay 0.5
    set t to focused terminal of selected tab of w
    input text {text} to t
    {enter}
    return "ok"
end tell"""
    return "ok" in _osascript(script)


DESKTOP = "Claude"
# On Windows "Terminal" is a new console window: Windows Terminal wherever it is the default terminal.
TERMINALS = ("Terminal",) if osdep.WINDOWS else ("Terminal", "Ghostty")
LAUNCHERS = (*TERMINALS, DESKTOP)
# For another Mac: sessions run detached in tmux and that Mac attaches over SSH.
TMUX = "tmux"
TMUX_SOCKET = "nizam"


def tmux_name(session_id: str) -> str:
    return "nizam-" + session_id[:8]


def tmux_exe() -> str | None:
    from .runner import login_path
    return shutil.which("tmux", path=login_path())


def tmux_has(name: str) -> bool:
    exe = tmux_exe()
    if not exe:
        return False
    return subprocess.run([exe, "-L", TMUX_SOCKET, "has-session", "-t", f"={name}"], env=clean_env(),
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=5).returncode == 0


def tmux_kill(name: str) -> None:
    exe = tmux_exe()
    if exe:
        subprocess.run([exe, "-L", TMUX_SOCKET, "kill-session", "-t", f"={name}"], env=clean_env(),
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=5)


def _tmux_new(name: str, shell_cmd: str, cwd: str | None) -> bool:
    """Its own socket, so the tmux server is always one Nizam started in the logged-in session:
    one started over SSH could not read the login keychain, and claude would be signed out."""
    exe = tmux_exe()
    if not exe or tmux_has(name):
        return False
    r = subprocess.run([exe, "-L", TMUX_SOCKET, "new-session", "-d", "-s", name, "-x", "200", "-y", "50",
                        "-c", cwd or str(Path.home()), "/bin/zsh", "-lic", f"{shell_cmd}; exec /bin/zsh -l",
                        # extkeys: else Option/Shift+Enter reach claude as a bare Enter; hyperlinks: else links lose their target.
                        ";", "set", "-s", "extended-keys", "on",
                        ";", "set", "-s", "extended-keys-format", "csi-u",
                        ";", "set", "-s", "terminal-features[90]", "xterm*:extkeys:hyperlinks"],
                       env=clean_env(), stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    return r.returncode == 0


def has_display() -> bool:
    """Whether a window can be drawn now; with the lid shut and no screen, a new terminal shows only an error."""
    if osdep.WINDOWS:
        return True
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        count = ctypes.c_uint32(0)
        return cg.CGGetActiveDisplayList(0, None, ctypes.byref(count)) == 0 and count.value > 0
    except (OSError, AttributeError):
        return True


def remote_for(prefs: dict, name: str = "") -> str | None:
    """The remote-control name for a session Nizam starts, or None when the phone is not to reach it."""
    return name if prefs.get("remote_control", True) else None


def terminal_for(prefs: dict) -> str:
    """The terminal for what the Claude app cannot take: resuming, worktrees, sessions that must start in plan mode."""
    launcher = prefs.get("launcher", "Terminal")
    return launcher if launcher in TERMINALS else prefs.get("terminal", "Terminal")


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _win_console(argv: list[str], cwd: str, paste_only: bool = False) -> bool:
    """A new console window (Windows Terminal, where it is the default terminal) running argv.
    The CLI is started directly, never through a shell, so a prompt reaches it exactly as written.
    With paste_only a PowerShell opens there instead, the command on the clipboard to review and run."""
    from .runner import login_path
    if paste_only:
        line = "& " + " ".join(_ps_quote(a) for a in argv)
        script = (f"Set-Clipboard -Value {_ps_quote(line)}; "
                  "Write-Host 'The command is on the clipboard: paste it here to run it.'")
        argv = ["powershell.exe", "-NoExit", "-NoLogo", "-Command", script]
    else:
        exe = shutil.which(argv[0], path=login_path())
        if not exe:
            return False
        argv = [*osdep.cli_argv(exe), *argv[1:]]
    try:
        # No new process group: that would make the session ignore Ctrl+C.
        subprocess.Popen(argv, cwd=cwd, env=clean_env(), close_fds=True, creationflags=osdep.CREATE_NEW_CONSOLE)
    except OSError:
        return False
    return True


def run_in_new_terminal(shell_cmd: str, paste_only: bool = False, launcher: str = "Terminal",
                        cwd: str | None = None, session_id: str | None = None) -> bool:
    """Open a new terminal window running shell_cmd. With paste_only the
    command is placed in the zsh line buffer for the user to review."""
    if osdep.WINDOWS:
        # shell_cmd is the provider's sh-quoted command line; it splits back into the exact argv.
        return launcher != TMUX and _win_console(shlex.split(shell_cmd), cwd or str(Path.home()), paste_only)
    if launcher == TMUX:
        return bool(session_id) and _tmux_new(tmux_name(session_id), shell_cmd, cwd)
    if launcher == "Ghostty":
        if _ghostty_new_window(shell_cmd, run=not paste_only):
            return True
        subprocess.Popen(["open", "-a", "Ghostty"], env=clean_env(), **_DETACHED)
        return True
    if paste_only:
        shell_cmd = "print -z -- " + "'" + shell_cmd.replace("'", "'\\''") + "'"
    lit = json.dumps(shell_cmd, ensure_ascii=False)   # AppleScript shares JSON's escapes
    _osascript('tell application "Terminal" to activate',
               f'tell application "Terminal" to do script {lit}')
    return True


def resume(session_id: str, cwd: str, paste_only: bool = False, launcher: str = "Terminal",
           provider: str | None = None, remote: str | None = None) -> bool:
    if not _SAFE_ID.match(session_id):
        return False
    cmd = providers.get(provider).resume_command(session_id, remote)
    if osdep.WINDOWS:
        return run_in_new_terminal(cmd, paste_only, launcher, cwd, session_id)
    return run_in_new_terminal(f"cd {shlex.quote(cwd)} && {cmd}", paste_only, launcher, cwd, session_id)


def open_session(s: dict, launcher: str = "Terminal", paste_only: bool = False, remote: str | None = None) -> bool:
    if s["live"] and s["pid"]:
        from .remote import background, release
        if background(s["pid"]):
            # Between turns it can move to a window; mid-turn, stopping it would cut the turn off.
            idle = s.get("runtime_status") == "idle" and (s["bucket"] in ("inbox", "later", "done") or s.get("remind_due"))
            if idle and release(s["pid"]):
                return resume(s["id"], s["cwd"], paste_only, launcher, s["provider"], remote)
        elif focus(s["pid"], s["cwd"], [s.get("auto_title", ""), s["title"]], s["provider"], s["id"]):
            return True
        if s.get("remote_url"):
            osdep.open_url(s["remote_url"], clean_env())
            return True
        # Resuming a session that still runs would run it twice.
        return False
    if open_in_desktop(s["id"], s["provider"]):
        return True
    return resume(s["id"], s["cwd"], paste_only, launcher, s["provider"], remote)


def start(cwd: str, prompt: str = "", permission_mode: str = "acceptEdits",
          worktree: bool = False, paste_only: bool = False, launcher: str = "Terminal",
          provider: str | None = None, remote: str | None = None) -> str | None:
    """Start a new session in a new terminal window, or in the Claude app, where the
    prompt waits for the user to send it. Where the CLI takes
    one, the session id is minted here, so the caller knows which
    transcript belongs to this launch before it even appears."""
    p = providers.get(provider)
    if launcher == DESKTOP:
        url = p.desktop_new_url(cwd, prompt)
        if url:
            osdep.open_url(url, clean_env())
            return None
        launcher = "Terminal"
    sid = str(uuid.uuid4()) if p.takes_session_id else None
    cmd = p.start_command(sid, prompt, permission_mode, remote)
    if worktree:
        root = git_root(cwd)
        if root:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            wt = Path(root).parent / f"{Path(root).name}-{stamp}"
            if osdep.WINDOWS:
                made = subprocess.run(["git", "-C", root, "worktree", "add", "-b", f"{p.name}/{stamp}", str(wt)],
                                      capture_output=True, **osdep.BACKGROUND).returncode == 0
                return sid if made and run_in_new_terminal(cmd, paste_only, launcher, str(wt), sid) else None
            shell = (f"git -C {shlex.quote(root)} worktree add -b {p.name}/{stamp} {shlex.quote(str(wt))} "
                     f"&& cd {shlex.quote(str(wt))} && {cmd}")
            ok = run_in_new_terminal(shell, paste_only, launcher, str(wt.parent), sid)
            return sid if ok else None
    ok = run_in_new_terminal(cmd if osdep.WINDOWS else f"cd {shlex.quote(cwd)} && {cmd}",
                             paste_only, launcher, cwd, sid)
    return sid if ok else None


def git_root(cwd: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=5)
        return r.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None
