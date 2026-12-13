"""Menu-bar app helpers that must not import AppKit (used by the plain CLI)."""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import osdep
from .paths import NIZAM_DIR

PID_FILE = NIZAM_DIR / "app.pid"
QUIT_FLAG = NIZAM_DIR / "app.quit"
LAUNCH_AGENT = os.path.expanduser("~/Library/LaunchAgents/co.nizam.app.plist")
BUNDLE_ID = "co.nizam.app"
APP_BUNDLE = NIZAM_DIR / "Nizam.app"
APP_EXE = APP_BUNDLE / "Contents" / "MacOS" / "Nizam"
VENV_PYTHON = NIZAM_DIR / "venv" / "bin" / "python"
NOTIFICATION_SOUND = "Bottle"   # the lowest-pitched of the system alert sounds
# Windows: the login item is a value under the user's Run key that starts this stub windowless.
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "Nizam"
LOGIN_STUB = NIZAM_DIR / "start-nizam.pyw"
LSREGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/"
              "LaunchServices.framework/Support/lsregister")


def _python_lib(exe: Path) -> str | None:
    out = subprocess.run(["otool", "-L", str(exe)], capture_output=True, text=True).stdout
    return next((line.split(" (")[0].strip() for line in out.splitlines()[1:]
                 if "/Python.framework/" in line), None)


def _stable_lib(path: str) -> str:
    """Homebrew's opt/ path for a library inside a versioned keg, which a patch upgrade keeps valid."""
    prefix, sep, rest = path.partition("/Cellar/")
    if not sep or rest.count("/") < 2:
        return path
    formula, _version, inner = rest.split("/", 2)
    stable = f"{prefix}/opt/{formula}/{inner}"
    return stable if os.path.exists(stable) else path


def app_bundle(venv_python: Path) -> Path | None:
    """~/.nizam/Nizam.app's executable: the venv's interpreter under Nizam's own
    bundle id, so notifications and their clicks are Nizam's. None without a framework Python."""
    src = Path(os.path.realpath(venv_python)).parents[1] / "Resources/Python.app/Contents/MacOS/Python"
    if not src.exists():
        return None
    exe = APP_EXE
    lib = _python_lib(src)
    stable_lib = _stable_lib(lib) if lib else ""
    plist_path = APP_BUNDLE / "Contents" / "Info.plist"
    sound_src = Path(f"/System/Library/Sounds/{NOTIFICATION_SOUND}.aiff")
    # A notification's named sound is reliably found only inside the app's own bundle.
    sound = APP_BUNDLE / "Contents" / "Resources" / sound_src.name
    info = {"CFBundleIdentifier": BUNDLE_ID, "CFBundleName": "Nizam", "CFBundleDisplayName": "Nizam",
            "CFBundleExecutable": "Nizam", "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1",
            "LSUIElement": True, "NizamPython": str(src), "NizamPythonLib": stable_lib, "NizamSound": sound_src.name}
    try:
        with open(plist_path, "rb") as f:
            if plistlib.load(f) == info and exe.exists() and (sound.exists() or not sound_src.exists()):
                return exe
    except (OSError, plistlib.InvalidFileException):
        pass
    # The copy links its Python by absolute path, so a Python upgrade means a fresh copy.
    shutil.rmtree(APP_BUNDLE, ignore_errors=True)
    try:
        exe.parent.mkdir(parents=True)
        shutil.copy2(src, exe)
        if lib and stable_lib != lib:
            # The login item starts this copy directly, so it must outlive the keg it was copied from.
            subprocess.run(["install_name_tool", "-change", lib, stable_lib, str(exe)], capture_output=True)
        if sound_src.exists():
            sound.parent.mkdir()
            shutil.copyfile(sound_src, sound)   # copy2 would carry SIP's restricted flag, which is refused
        with open(plist_path, "wb") as f:
            plistlib.dump(info, f)
        if subprocess.run(["codesign", "-f", "-s", "-", str(APP_BUNDLE)], capture_output=True).returncode:
            raise OSError("codesign failed")
    except OSError:
        shutil.rmtree(APP_BUNDLE, ignore_errors=True)
        return None
    subprocess.run([LSREGISTER, "-f", str(APP_BUNDLE)], capture_output=True)
    return exe


def _win_login_enabled() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_VALUE)
        return True
    except OSError:
        return False


def _win_set_login(on: bool) -> None:
    import winreg
    # Created when missing: a fresh profile has no Run key yet.
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if not on:
            try:
                winreg.DeleteValue(k, RUN_VALUE)
            except FileNotFoundError:
                pass
            return
        root = Path(__file__).resolve().parents[1]
        NIZAM_DIR.mkdir(exist_ok=True)
        LOGIN_STUB.write_text(f"import sys\nsys.path.insert(0, {str(root)!r})\nfrom nizam.cli import main\n"
                              "sys.exit(main(['app', '--detach']))\n", encoding="utf-8")
        winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ,
                          subprocess.list2cmdline([osdep.python_exe(windowless=True), "-X", "utf8", str(LOGIN_STUB)]))


def login_enabled() -> bool:
    if osdep.WINDOWS:
        return _win_login_enabled()
    return os.path.exists(LAUNCH_AGENT)


def set_login(on: bool) -> None:
    if osdep.WINDOWS:
        return _win_set_login(on)
    if not on:
        # Not unloaded: when the running app is the login item's own job, that would quit it.
        try:
            os.remove(LAUNCH_AGENT)
        except FileNotFoundError:
            pass
        return
    root = Path(__file__).resolve().parents[1]
    # Started through the venv's python, macOS would credit python with the permissions given to Nizam.
    program = APP_EXE if APP_EXE.exists() else VENV_PYTHON
    plist = {
        "Label": BUNDLE_ID,
        "ProgramArguments": [str(program), "-m", "nizam", "app"],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        # Brought back after a crash, not after Quit (which exits 0).
        "KeepAlive": {"SuccessfulExit": False},
        "StandardOutPath": str(NIZAM_DIR / "app.log"),
        "StandardErrorPath": str(NIZAM_DIR / "app.log"),
    }
    if program == APP_EXE:
        # How a venv's own launcher points the interpreter at the venv.
        plist["EnvironmentVariables"] = {"__PYVENV_LAUNCHER__": str(VENV_PYTHON)}
    os.makedirs(os.path.dirname(LAUNCH_AGENT), exist_ok=True)
    with open(LAUNCH_AGENT, "wb") as f:
        plistlib.dump(plist, f)


def start_with_launchd() -> bool:
    """Start the app as the login item's job, so launchd restarts it if it crashes.
    False when there is no login item or launchd would not take it; the caller starts it itself."""
    import time
    if osdep.WINDOWS or not login_enabled() or app_running():   # a bootout would quit an app that is the job
        return False
    set_login(True)   # a login item written by an older Nizam lacks KeepAlive
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{BUNDLE_ID}"], capture_output=True)
    for _ in range(5):
        # Right after a bootout, bootstrap can briefly fail with an I/O error.
        if subprocess.run(["launchctl", "bootstrap", domain, LAUNCH_AGENT], capture_output=True).returncode == 0:
            return True
        time.sleep(0.5)
    return False


def pid_alive(pid: int) -> bool:
    return osdep.pid_alive(pid)


def app_running() -> bool:
    if not PID_FILE.exists():
        return False
    pid = int(PID_FILE.read_text() or 0)
    if not pid_alive(pid):
        return False
    # after a reboot the stale pid can belong to an unrelated process
    if osdep.WINDOWS:
        # Windows names only the exe, and Nizam runs there as plain python.
        return (osdep.proc_info(pid) or {}).get("command", "").lower().startswith("python")
    out = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
    return "nizam" in out.lower()


def request_quit() -> int:
    if app_running():
        QUIT_FLAG.touch()
        print("asked the menu-bar app to quit")
        return 0
    print("no menu-bar app running")
    return 0


def wait_for_quit(timeout: float = 15.0) -> bool:
    """Ask the running app to quit and wait for it to exit; True once none is running."""
    import time
    if not app_running():
        return True
    pid = int(PID_FILE.read_text())
    QUIT_FLAG.touch()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.2)
    return False


class Stamped:
    """app.log is plain stderr from many threads; stamp each line with when it was written."""

    def __init__(self, out):
        self.out, self.lock, self.fresh = out, threading.Lock(), True

    def write(self, s: str) -> int:
        with self.lock:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S ")
            parts = []
            for line in s.splitlines(keepends=True):
                parts.append(stamp + line if self.fresh else line)
                self.fresh = line.endswith("\n")
            self.out.write("".join(parts))
            self.out.flush()
        return len(s)

    def flush(self):
        self.out.flush()

    def __getattr__(self, name):
        return getattr(self.out, name)
