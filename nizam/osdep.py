"""What differs between macOS and Windows: processes, file locks, detaching, idle time, links."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import webbrowser
from pathlib import Path

WINDOWS = sys.platform == "win32"
CREATE_NEW_CONSOLE = 0x00000010
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000

if WINDOWS:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # No console window of its own; console children share its hidden one instead of each popping up.
    BACKGROUND: dict = {"creationflags": CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW}
else:
    import fcntl
    BACKGROUND = {"start_new_session": True}

DETACHED: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                  "close_fds": True, **BACKGROUND}


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if WINDOWS:
        # Never os.kill(pid, 0) here: on Windows signal 0 is CTRL_C_EVENT.
        h = _k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5     # access denied: it exists
        code = wintypes.DWORD()
        ok = _k32.GetExitCodeProcess(h, ctypes.byref(code))
        _k32.CloseHandle(h)
        return bool(ok) and code.value == 259       # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def signal_group(pid: int, force: bool = False) -> None:
    """End the process group a background child leads; ProcessLookupError once it is gone."""
    if WINDOWS:
        if not pid_alive(pid):
            raise ProcessLookupError(pid)
        # Windowless processes refuse a plain taskkill, so there is no gentler first step: only /F ends them.
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, **BACKGROUND)
        return
    os.killpg(pid, signal.SIGKILL if force else signal.SIGTERM)


# Windows locks are mandatory, so lock one byte far past any real end: writers serialise, readers are never blocked.
_LOCK_AT = 0x7FFFFFFF


def terminate(pid: int) -> None:
    """End one session process; ProcessLookupError once it is gone."""
    if WINDOWS:
        if not pid_alive(pid):
            raise ProcessLookupError(pid)
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, **BACKGROUND)
        return
    os.kill(pid, signal.SIGTERM)


def cli_argv(exe: str) -> list[str]:
    """How to start a CLI without a shell in between. npm installs claude on Windows as claude.cmd,
    and a .cmd runs through cmd.exe, which would re-read a prompt's &, %, ^ and quotes as syntax:
    start the node script it wraps instead."""
    p = Path(exe)
    if not (WINDOWS and p.suffix.lower() in (".cmd", ".bat")):
        return [exe]
    import shutil
    script = p.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
    node = p.parent / "node.exe"
    node_exe = str(node) if node.exists() else shutil.which("node")
    return [node_exe, str(script)] if script.exists() and node_exe else [exe]


def _win_locking(fh, mode: int) -> None:
    fd = fh.fileno()
    pos = os.lseek(fd, 0, os.SEEK_CUR)
    os.lseek(fd, _LOCK_AT, os.SEEK_SET)
    try:
        msvcrt.locking(fd, mode, 1)
    finally:
        os.lseek(fd, pos, os.SEEK_SET)


def lock(fh) -> None:
    """Exclusive lock on an open file, waiting for it; raises OSError when it cannot be had."""
    if WINDOWS:
        while True:
            try:
                return _win_locking(fh, msvcrt.LK_LOCK)
            except OSError as e:
                if getattr(e, "errno", None) != 36:   # EDEADLOCK: still held after the CRT's own retries
                    raise
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)


def try_lock(fh) -> bool:
    try:
        if WINDOWS:
            _win_locking(fh, msvcrt.LK_NBLCK)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def unlock(fh) -> None:
    try:
        if WINDOWS:
            _win_locking(fh, msvcrt.LK_UNLCK)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


if WINDOWS:
    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
    _k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))


def _win_processes() -> dict[int, tuple[int, str]]:
    """pid -> (parent pid, exe name) for every process."""
    out: dict[int, tuple[int, str]] = {}
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)   # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return out
    try:
        e = _PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = _k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile)
            ok = _k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _k32.CloseHandle(snap)
    return out


def proc_info(pid: int) -> dict | None:
    """{'ppid', 'command', 'tty'} of a running process, or None. On Windows `command` is only
    the exe's file name and there is no tty."""
    if WINDOWS:
        hit = _win_processes().get(pid) if pid > 0 else None
        return {"ppid": hit[0], "command": hit[1], "tty": ""} if hit else None
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "ppid=,tty=,command="], capture_output=True,
                             text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    parts = out.split(None, 2)
    if len(parts) < 2 or not parts[0].isdigit():
        return None
    return {"ppid": int(parts[0]), "tty": parts[1], "command": parts[2] if len(parts) > 2 else ""}


def ancestors(pid: int, depth: int = 12) -> list[tuple[int, str]]:
    """(pid, exe name) from this process up through its parents (Windows)."""
    procs = _win_processes() if WINDOWS else {}
    chain: list[tuple[int, str]] = []
    cur = pid
    for _ in range(depth):
        hit = procs.get(cur)
        if not hit:
            break
        chain.append((cur, hit[1]))
        if hit[0] in (0, cur):
            break
        cur = hit[0]
    return chain


def raise_window(pids: list[int], titles: list[str] = ()) -> bool:
    """Bring forward a visible top-level window owned by one of these processes, else one whose
    title shows one of these titles (Windows Terminal owns its windows, not the shells in them)."""
    if not WINDOWS:
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for name, args in (("GetWindowTextLengthW", (wintypes.HWND,)), ("IsWindowVisible", (wintypes.HWND,)),
                       ("GetWindowTextW", (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)),
                       ("GetWindowThreadProcessId", (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))),
                       ("IsIconic", (wintypes.HWND,)), ("ShowWindow", (wintypes.HWND, ctypes.c_int)),
                       ("SetForegroundWindow", (wintypes.HWND,))):
        getattr(user32, name).argtypes = args
    wanted, found = set(pids), []
    titles = [t for t in titles if len(t) >= 4]
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if not (n and user32.IsWindowVisible(hwnd)):
            return True
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        # A title match first: Windows Terminal's one process owns every window it has.
        if any(t in buf.value for t in titles):
            found.append((-1, hwnd or 0))
        elif owner.value in wanted:
            found.append((pids.index(owner.value), hwnd or 0))
        return True

    user32.EnumWindows(proc(each), 0)
    if not found:
        return False
    hwnd = min(found)[1]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)   # SW_RESTORE
    # Windows hands the foreground only to the process that had the last input; a tapped Alt counts.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    return bool(user32.SetForegroundWindow(hwnd))


def idle_secs() -> float | None:
    """Seconds since the last keyboard or mouse input; None when the system won't say."""
    if WINDOWS:
        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
        info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        if not ctypes.WinDLL("user32").GetLastInputInfo(ctypes.byref(info)):
            return None
        return ((_k32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000
    import re
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem", "-d", "4", "-k", "HIDIdleTime"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'"HIDIdleTime" = (\d+)', out)
    return int(m.group(1)) / 1e9 if m else None


def keep_awake(on: bool) -> None:
    """Hold off system sleep from this thread while unattended work runs (Windows; caffeinate does it on macOS)."""
    if WINDOWS:
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        _k32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


def replace(src, dst) -> None:
    """os.replace, waiting out the moment another process has dst open: Windows refuses it then."""
    import time
    for attempt in range(20):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if not WINDOWS or attempt == 19:
                raise
            time.sleep(0.05)


def open_url(url: str, env: dict | None = None) -> None:
    if WINDOWS:
        os.startfile(url)   # also reaches custom schemes such as claude://
        return
    subprocess.Popen(["open", url], env=env, **DETACHED)


def computer_name() -> str:
    if WINDOWS:
        return os.environ.get("COMPUTERNAME", "")
    try:
        return subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True,
                              timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def python_exe(windowless: bool = False) -> str:
    """This interpreter; on Windows its console (python.exe) or windowless (pythonw.exe) twin."""
    exe = Path(sys.executable or "python3")
    if WINDOWS:
        twin = exe.with_name("pythonw.exe" if windowless else "python.exe")
        if twin.exists():
            return str(twin)
    return str(exe)


def path_list(path: str) -> list[str]:
    return [p for p in path.split(os.pathsep) if p]


def shell_argv(command: str) -> list[str]:
    """How a routine's `command:` line runs: sh on macOS; on Windows Git for Windows' bash
    (which Claude Code needs there anyway), else cmd."""
    if not WINDOWS:
        return ["/bin/sh", "-c", command]
    import shutil
    git = shutil.which("git")
    candidates = [Path(git).parents[1] / "bin" / "bash.exe"] if git else []
    candidates.append(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe")
    bash = next((c for c in candidates if c.exists()), None)
    return [str(bash), "-c", command] if bash else ["cmd.exe", "/d", "/s", "/c", command]
