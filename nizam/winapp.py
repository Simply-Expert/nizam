"""The Windows app: what the macOS menu bar app does, minus its windows. It serves the board
(opened in the browser), runs the phone bot, triage and the sweep, and raises a Windows
notification when something newly needs you."""
from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from xml.sax.saxutils import escape, quoteattr

from . import osdep, providers, sweep, telegram, timed, triage, update
from .launch import PID_FILE, QUIT_FLAG, Stamped, app_running
from .paths import ensure_dirs
from .runner import login_path
from .server import make_server
from .state import Board, needs_you

REFRESH_SECS = 3.0
# Windows shows a toast only for an app it knows; PowerShell's own id is always registered.
TOAST_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
_TOAST = """
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:NIZAM_TOAST)))
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app}').Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _clean(text: str) -> str:
    return " ".join(_NOT_XML.sub("", text).split())


def toast_xml(title: str, body: str, url: str) -> str:
    return (f'<toast activationType="protocol" launch={quoteattr(_clean(url))}><visual><binding template="ToastGeneric">'
            f"<text>{escape(_clean(title))}</text><text>{escape(_clean(body))}</text></binding></visual></toast>")


def notify(title: str, body: str, url: str) -> None:
    """A Windows toast; clicking it opens url. Best effort: a failure only goes to the log.
    The text comes from sessions, so it reaches PowerShell as data in the environment, never as script."""
    script = _TOAST.replace("{app}", TOAST_APP_ID)
    env = {**os.environ, "NIZAM_TOAST": base64.b64encode(toast_xml(title, body, url).encode()).decode()}
    try:
        subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                          base64.b64encode(script.encode("utf-16-le")).decode()], env=env, **osdep.DETACHED)
    except OSError as e:
        sys.stderr.write(f"notification failed: {e}\n")


class App:
    def __init__(self, board: Board, port: int):
        self.board, self.port = board, port
        self.seen_needs: set[str] = set()
        self.seeded = False

    def url(self, select: str | None = None) -> str:
        return f"http://127.0.0.1:{self.port}/" + (f"?select={select}" if select else "")

    def _notifications_on(self) -> bool:
        return bool(self.board.persist.data["prefs"].get("notifications"))

    def refresh(self) -> None:
        snap = self.board.snapshot()
        needs_now = needs_you(snap)
        new_ids = set(needs_now) - self.seen_needs
        if not self.seeded:
            new_ids = {k for k in new_ids if needs_now[k].get("always")}
        if new_ids and self._notifications_on():
            if len(new_ids) == 1:
                s = needs_now[next(iter(new_ids))]
                notify(f"{s['agent_name']} needs you", f"{s['label']} · {s['title']}", self.url(s["target"]))
            elif all(needs_now[k]["label"] == "Back from sweep" for k in new_ids):
                notify("Nizam", f"{len(new_ids)} parked sessions are back", self.url())
            else:
                notify("Nizam", f"{len(new_ids)} need you", self.url())
        self.seen_needs = set(needs_now)
        self.seeded = True
        self._update_notice()

    def _update_notice(self) -> None:
        info = update.poll()
        latest = info and info.get("latest")
        if not latest or self.board.persist.data["prefs"].get("update_notified") == latest:
            return
        self.board.persist.set_pref("update_notified", latest)
        if self._notifications_on():
            notify("Nizam", f"{latest} is available. Run: nizam update", self.url())

    def poll_usage(self) -> None:
        now = time.time()
        for p in providers.active():
            if not p.claim_usage_poll(now):
                continue
            env = providers.clean_env()
            env["PATH"] = login_path()
            exe = shutil.which(p.cli, path=env["PATH"])
            if exe:
                threading.Thread(target=p.poll_usage, args=(exe, env), daemon=True).start()

    def loop(self) -> int:
        while True:
            if QUIT_FLAG.exists():
                QUIT_FLAG.unlink(missing_ok=True)
                return 0
            try:
                self.refresh()
            except Exception as e:  # keep the loop alive no matter what
                sys.stderr.write(f"refresh failed: {e}\n")
            self.poll_usage()
            time.sleep(REFRESH_SECS)


def run(port: int) -> int:
    sys.stdout = sys.stderr = Stamped(sys.stderr)
    ensure_dirs()
    if app_running():
        sys.stderr.write("Nizam is already running.\n")
        return 0
    PID_FILE.write_text(str(os.getpid()))
    try:
        board = Board()
        httpd = make_server(board, port)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        telegram.start(board)
        triage.start(board)
        sweep.start(board)
        timed.start(board)
        sys.stderr.write(f"Nizam is running: http://127.0.0.1:{port}/\n")
        return App(board, port).loop()
    finally:
        PID_FILE.unlink(missing_ok=True)
