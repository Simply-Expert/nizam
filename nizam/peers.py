"""Other Macs on this board: each runs its own Nizam, reached through an SSH tunnel.

The tunnel forwards a local unix socket to the other Nizam's port, so only this
user's processes can reach it and SSH's key is the pairing. Its board is polled
in the background and merged in with every id, root and folder prefixed
"@<name>:", so the page needs nothing new to act on it: a POST that names a
prefixed value is sent to that Mac with the prefixes taken off. Sessions there
run in tmux, and opening one here attaches to it over SSH.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path

from . import osdep, requests, terminal
from .paths import NIZAM_DIR, STATE_FILE

PEERS_DIR = NIZAM_DIR / "peers"
POLL_SECS = 5
STALE_SECS = 300           # past this the other Mac's cards leave the board
APP_WAIT = 20              # how long a session there gets to connect to the Claude app
APP_POLL = 1
TIMEOUT = 15
KILL_GRACE = 2.0
SEEN = "seen.json"
SEEN_EVERY = 3600
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10",
            "-o", "ServerAliveCountMax=3"]
FORWARDED = {("sessions",), ("start",), ("agents", "set"), ("agents", "wake"), ("agents", "sleep"),
             ("routines",), ("requests",), ("followups",), ("links", "set"), ("links", "remove"), ("links", "restore")}
_peers: dict[str, "Peer"] = {}
_lock = threading.Lock()


def prefix(name: str) -> str:
    return f"@{name}:"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _kill(pid: int, proc: subprocess.Popen | None = None) -> None:
    """SIGTERM, then SIGKILL if it is still there: ssh keeps SIGTERM ignored when its parent ignored it."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + KILL_GRACE
        while time.monotonic() < deadline:
            if (proc.poll() is not None) if proc else not _alive(pid):
                return
            time.sleep(0.1)


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, port: int, timeout: float = TIMEOUT) -> None:
        super().__init__("127.0.0.1", port, timeout=timeout)
        self.sock_path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.sock_path)


class Peer:
    def __init__(self, name: str, ssh: str, port: int = 7331) -> None:
        self.name, self.ssh, self.port = name, ssh, port
        self.sock = PEERS_DIR / f"{name}.sock"
        self.board: dict | None = None
        self.fetched = 0.0
        self.error = ""
        self.tunnel: subprocess.Popen | None = None
        self.stopped = threading.Event()
        self.poke = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, name=f"peer-{self.name}", daemon=True).start()

    def stop(self) -> None:
        self.stopped.set()
        self.poke.set()

    def _end_tunnel(self) -> None:
        if self.tunnel and self.tunnel.poll() is None:
            _kill(self.tunnel.pid, self.tunnel)
        # An ssh left behind by a Nizam that quit still holds the old socket.
        pidfile = self.sock.with_suffix(".pid")
        try:
            pid = int(pidfile.read_text())
            if "ssh" in subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True).stdout:
                _kill(pid)
        except (OSError, ValueError):
            pass
        pidfile.unlink(missing_ok=True)

    def _open_tunnel(self) -> subprocess.Popen:
        PEERS_DIR.mkdir(parents=True, exist_ok=True)
        self._end_tunnel()
        self.sock.unlink(missing_ok=True)
        tunnel = self.tunnel = subprocess.Popen(
            ["ssh", "-N", *SSH_OPTS, "-o", "ExitOnForwardFailure=yes", "-o", "StreamLocalBindMask=0177",
             "-L", f"{self.sock}:127.0.0.1:{self.port}", self.ssh],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            env=terminal.clean_env(), start_new_session=True)
        self.sock.with_suffix(".pid").write_text(str(tunnel.pid))
        for _ in range(100):
            if self.sock.exists() or tunnel.poll() is not None:
                break
            time.sleep(0.1)
        return tunnel

    def _tunnel_up(self) -> bool:
        if self.tunnel and self.tunnel.poll() is None and self.sock.exists():
            return True
        if self.tunnel and self.tunnel.poll() is not None:
            err = (self.tunnel.stderr.read() or b"").decode("utf-8", "replace").strip() if self.tunnel.stderr else ""
            self.error = err.splitlines()[-1] if err else "The SSH connection closed"
        return self._open_tunnel().poll() is None and self.sock.exists()

    def _loop(self) -> None:
        backoff = POLL_SECS
        while not self.stopped.is_set():
            try:
                if not self._tunnel_up():
                    raise OSError(self.error or "Could not reach it over SSH")
                self.board = self.request("GET", "/api/board")
                self.fetched, self.error, backoff = time.time(), "", POLL_SECS
                self._sync()
            except (OSError, ValueError, http.client.HTTPException) as e:
                self.error = str(e) or type(e).__name__
                backoff = min(backoff * 2, 60)
                # An ssh that outlived a network change can keep running with nothing getting through.
                self._end_tunnel()
                self.tunnel = None
            self.poke.wait(backoff)
            self.poke.clear()
        self._end_tunnel()

    def _sync(self) -> None:
        try:
            requests.sync(self.name, self.board.get("handed") or [])
            if told := requests.collect(self.board.get("outbox") or []):
                self.request("POST", "/api/requests/outcomes", {"rows": told})
        except Exception as e:
            # Trouble with this Mac's own log is no reason to drop the other Mac.
            sys.stderr.write(f"peers: requests on {self.name} not synced: {e!r}\n")

    def request(self, method: str, path: str, body: dict | None = None, timeout: float = TIMEOUT) -> dict:
        conn = _UnixConnection(str(self.sock), self.port, timeout)
        try:
            data = json.dumps(body or {}).encode("utf-8") if method == "POST" else None
            # The other Nizam only answers its own host name; X-Nizam-Peer has it start sessions in tmux.
            headers = {"Host": f"127.0.0.1:{self.port}", "X-Nizam-Peer": "1", "X-Nizam-From": my_name()}
            if data is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=data, headers=headers)
            r = conn.getresponse()
            return json.loads(r.read().decode("utf-8") or "{}")
        finally:
            conn.close()

    def status(self, now: float) -> dict:
        return {"name": self.name, "ssh": self.ssh, "ok": bool(self.fetched) and now - self.fetched < 30,
                "error": self.error, "seen": self.fetched or None, "start_mode": (self.board or {}).get("start_mode")}

    def attach_command(self, tmux: str) -> str:
        # Quoted even when plain: zsh there would expand a bare "=name" to a command's path.
        remote = f"tmux -L {terminal.TMUX_SOCKET} attach -t '={tmux}'"
        # SSH there gets a PATH without Homebrew, and tmux refuses a TERM it doesn't know (Ghostty's).
        env = "PATH=/opt/homebrew/bin:/usr/local/bin:$PATH TERM=xterm-256color "
        return f"ssh -t {shlex.quote(self.ssh)} {shlex.quote(env + remote)}"


def configure(prefs: dict) -> None:
    """Start, stop or keep the peers listed in prefs["peers"]: [{"name", "ssh", "port"?}]."""
    want = {p["name"]: p for p in prefs.get("peers") or [] if p.get("name") and p.get("ssh")}
    if osdep.WINDOWS:
        # The tunnel is a Unix socket forwarded over SSH, and sessions there are attached in tmux.
        want = {}
    with _lock:
        for name in list(_peers):
            p = _peers[name]
            w = want.get(name)
            if not w or (w["ssh"], int(w.get("port") or 7331)) != (p.ssh, p.port):
                p.stop()
                del _peers[name]
        for name, w in want.items():
            if name not in _peers:
                _peers[name] = Peer(name, w["ssh"], int(w.get("port") or 7331))
                _peers[name].start()


@lru_cache(maxsize=1)
def my_name() -> str:
    """What agents on other Macs call this one: its name in macOS, as a short word."""
    out = osdep.computer_name()
    out = re.sub(r"['’]", "", out.strip().lower())
    return re.sub(r"[^a-z0-9]+", "-", out).strip("-")[:20].rstrip("-") or "mac"


def listed() -> dict[str, dict]:
    """The Macs under Other Macs in the settings, as the commands can read them."""
    try:
        rows = json.loads(STATE_FILE.read_text(encoding="utf-8"))["prefs"].get("peers") or []
    except (OSError, ValueError, KeyError):
        return {}
    return {p["name"]: p for p in rows if p.get("name") and p.get("ssh")}


def seen() -> dict[str, float]:
    """The Macs whose Nizam shows this one, and about when each last looked."""
    try:
        d = json.loads((PEERS_DIR / SEEN).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, (int, float))} if isinstance(d, dict) else {}


def saw(name: str, now: float | None = None) -> None:
    now = now or time.time()
    with _lock:
        d = seen()
        if now - d.get(name, 0) < SEEN_EVERY:
            return
        try:
            PEERS_DIR.mkdir(parents=True, exist_ok=True)
            tmp = PEERS_DIR / f"{SEEN}.tmp"
            tmp.write_text(json.dumps({**d, name: now}), encoding="utf-8")
            os.replace(tmp, PEERS_DIR / SEEN)
        except OSError as e:
            sys.stderr.write(f"peers: could not note that {name} shows this Mac: {e}\n")


def set_start_mode(name: str, mode: str) -> None:
    """Change the mode the other Mac starts and wakes sessions in; ValueError says why it could not."""
    r = ask(name, ["api", "settings"], {"start_mode": mode})
    if r.get("error"):
        raise ValueError(str(r["error"]))
    with _lock:
        p = _peers.get(name)
        if p and p.board is not None:
            p.board["start_mode"] = mode
            p.poke.set()


def ask(name: str, parts: list[str], body: dict, timeout: float = TIMEOUT, retry: bool = False) -> dict:
    """Post to another Mac's Nizam through the tunnel the running Nizam keeps open.

    retry is for what is safe to do twice: an answer can be lost after the thing was done.
    """
    p = listed().get(name)
    if not p:
        return {"error": f"no Mac named '{name}' is listed under Other Macs in Nizam's settings"}
    peer, path = Peer(name, p["ssh"], int(p.get("port") or 7331)), "/" + "/".join(parts)
    err: Exception | None = None
    for _ in range(2 if retry else 1):
        try:
            return peer.request("POST", path, body, timeout)
        except (OSError, ValueError, http.client.HTTPException) as e:
            err = e
    return {"error": f"couldn't reach {name} (Nizam must be running on both Macs): {str(err) or type(err).__name__}"}


def stop_all() -> None:
    with _lock:
        for p in _peers.values():
            p.stop()
        _peers.clear()


def _pre(name: str, v):
    return f"{prefix(name)}{v}" if isinstance(v, str) and v else v


def _rows(name: str, rows: list[dict], keys: tuple[str, ...]) -> list[dict]:
    out = []
    for r in rows:
        r = {**r, "machine": name}
        for k in keys:
            r[k] = _pre(name, r.get(k))
        out.append(r)
    return out


def _link_root(name: str, root: str) -> str:
    """Where a link of that Mac leads, as this board names it: often back to an agent here."""
    mine = prefix(my_name())
    return str(Path(root[len(mine):]).expanduser()) if root.startswith(mine) else root if root.startswith("@") else _pre(name, root)


def merge(snap: dict, now: float | None = None) -> dict:
    """The local board with every reachable peer's cards added, and peers' status for the page."""
    now = now or time.time()
    with _lock:
        peers = list(_peers.values())
    if not peers:
        return snap
    snap = {**snap, "peers": [p.status(now) for p in peers]}
    for p in peers:
        b = p.board
        if not b or now - p.fetched > STALE_SECS:
            continue
        n = p.name
        snap["agents"] = snap["agents"] + [
            {**a, "areas": [{**x, "path": _pre(n, x.get("path"))} for x in a.get("areas", [])],
             "base_name": a.get("display_name"), "display_name": f"{a.get('display_name')} · {n}",
             "display": f"{n}:{a.get('display')}"}
            for a in _rows(n, b.get("agents", []), ("root",))]
        snap["sessions"] = snap["sessions"] + [{**s, "agent_name": f"{s.get('agent_name')} · {n}"}
                                               for s in _rows(n, b.get("sessions", []), ("id", "agent", "cwd"))]
        snap["followups"] = snap.get("followups", []) + _rows(n, b.get("followups", []),
                                                              ("id", "agent", "cwd", "session_id"))
        snap["routines"] = snap.get("routines", []) + [
            {**r, **{k: r.get(k) and {**r[k], "session_id": _pre(n, r[k].get("session_id"))}
                     for k in ("last", "attention")}}
            for r in _rows(n, b.get("routines", []), ("id", "agent", "cwd", "file"))]
        snap["requests"] = snap.get("requests", []) + _rows(n, b.get("requests", []),
                                                            ("id", "agent", "cwd", "from_root", "session_id"))
        snap["agent_links"] = snap.get("agent_links", []) + [
            {**r, "machine": n, "id": _pre(n, r["id"]), "from_root": _pre(n, r["from_root"]), "to_root": _link_root(n, r["to_root"])}
            for r in b.get("agent_links", [])]
        snap["links_paused_on"] = snap.get("links_paused_on", []) + ([n] if b.get("links_paused") else [])
        snap["agent_order"] = snap.get("agent_order", []) + [
            _pre(n, r) for r in b.get("agent_order", []) if _pre(n, r) not in snap.get("agent_order", [])]
    return snap


def recents(now: float | None = None) -> list[dict]:
    """Each reachable peer's Home "Recent", its routine ids and agents prefixed like its cards."""
    now = now or time.time()
    with _lock:
        peers = list(_peers.values())
    out = []
    for p in peers:
        r = ((p.board or {}).get("home") or {}).get("recent")
        if not r or now - p.fetched > STALE_SECS:
            continue
        out.append({**r, **{k: _rows(p.name, r.get(k) or [], ("id", "agent")) for k in ("notable", "clean")}})
    return out


def _strip(v, pre: str):
    if isinstance(v, str):
        return v[len(pre):] if v.startswith(pre) else v
    if isinstance(v, list):
        return [_strip(x, pre) for x in v]
    if isinstance(v, dict):
        return {k: _strip(x, pre) for k, x in v.items()}
    return v


def route(parts: list[str], body: dict) -> tuple[Peer, list, dict] | None:
    """The peer a board action belongs to, with the action's path and body as that Mac knows them."""
    if parts[:1] != ["api"] or not ({tuple(parts[1:2]), tuple(parts[1:3])} & FORWARDED):
        return None
    with _lock:
        peers = list(_peers.values())
    for p in peers:
        pre = prefix(p.name)
        named = any(isinstance(x, str) and x.startswith(pre) for x in [*parts, *body.values()])
        if named:
            return p, [_strip(x, pre) for x in parts], _strip(body, pre)
    return None


def _app_url(link) -> str | None:
    m = re.fullmatch(r"https://claude\.ai/code/(session_[A-Za-z0-9]+)", link) if isinstance(link, str) else None
    return f"claude://code/{m[1]}" if m else None


def _open_in_app(peer: Peer, tmux: str, attach) -> None:
    """Open the session in the Claude app once its remote control connects, or attach in a terminal if it never does."""
    deadline = time.monotonic() + APP_WAIT
    while time.monotonic() < deadline:
        try:
            links = peer.request("GET", "/api/board").get("links") or {}
        except (OSError, ValueError, http.client.HTTPException):
            links = {}
        if url := next((_app_url(link) for sid, link in links.items() if terminal.tmux_name(sid) == tmux), None):
            osdep.open_url(url, terminal.clean_env())
            return
        time.sleep(APP_POLL)
    attach()


def forward(peer: Peer, parts: list[str], body: dict, launcher: str = "Terminal", in_app: bool = False) -> dict:
    """Do the action on the other Mac; a session it opens there is attached to here, or opened by its link."""
    try:
        r = peer.request("POST", "/" + "/".join(parts), body)
    except (OSError, ValueError, http.client.HTTPException) as e:
        return {"ok": False, "error": f"Couldn't reach {peer.name}: {e}"}
    if isinstance(r.get("tmux"), str) and re.fullmatch(r"nizam-[0-9a-f-]{1,36}", r["tmux"]):
        def attach():
            terminal.run_in_new_terminal(peer.attach_command(r["tmux"]), launcher=launcher)
        linked = ((peer.board or {}).get("prefs") or {}).get("remote_control", True)
        if in_app and linked and not body.get("paste"):
            threading.Thread(target=_open_in_app, args=(peer, r["tmux"], attach), daemon=True).start()
        else:
            attach()
    elif r.get("url"):
        osdep.open_url((in_app and _app_url(r["url"])) or r["url"], terminal.clean_env())
    if isinstance(r.get("session_id"), str):
        r["session_id"] = _pre(peer.name, r["session_id"])
    peer.poke.set()
    return r
