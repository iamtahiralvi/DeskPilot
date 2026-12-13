"""One DeskPilot server for every AI session on this PC.

`python -m deskpilot.daemon` runs in the background and owns the screen, the overlay and the control panel (see
service.py for who gets to use it). Each AI session starts `deskpilot serve`, a thin MCP relay that connects
here over a local named pipe, and starts this process first if it isn't running. The pipe only accepts clients that
prove they know the key in ~/.deskpilot/daemon.key (created on first use, readable by this Windows user).

The server quits a minute after the last session disconnects. If a relay of a newer version connects while no
session is using DeskPilot, the old server steps down so the new code takes over without a manual restart.
"""
from __future__ import annotations

import getpass
import hashlib
import itertools
import os
import re
import subprocess
import sys
import threading
import time

from . import __version__
from .config import HOME

ADDRESS = (r"\\.\pipe\deskpilot-" + (re.sub(r"[^A-Za-z0-9_.-]", "_", getpass.getuser()) or "user")
           # a separate DESKPILOT_HOME (tests, a second profile) gets its own server
           + ("-" + hashlib.sha1(str(HOME).lower().encode()).hexdigest()[:8] if os.environ.get("DESKPILOT_HOME") else ""))
KEY_FILE = HOME / "daemon.key"
LOG_FILE = HOME / "daemon.log"
IDLE_EXIT = 60  # seconds with no session connected before the server quits


def authkey() -> bytes:
    try:
        key = KEY_FILE.read_bytes()
        if len(key) >= 32:
            return key
    except FileNotFoundError:
        pass
    HOME.mkdir(parents=True, exist_ok=True)
    try:
        with open(KEY_FILE, "xb") as f:  # two relays starting at once: one creates it, the other reads it
            key = os.urandom(32)
            f.write(key)
            return key
    except FileExistsError:
        time.sleep(0.1)
        return KEY_FILE.read_bytes()


def newer(a: str, b: str) -> bool:
    """True when version a is newer than version b ("0.5.0" > "0.4.3")."""
    def parts(v):
        return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.+-]", v)[:3])
    return parts(a) > parts(b)


# ------------------------------------------------------------------ server side
def serve_forever() -> int:
    from multiprocessing.connection import Listener

    from .config import set_dpi_awareness

    try:
        listener = Listener(ADDRESS, family="AF_PIPE", authkey=authkey())
    except OSError:
        return 3  # another DeskPilot server already owns the pipe
    set_dpi_awareness()
    from .service import Service

    svc = Service()
    ids = itertools.count(1)
    state = {"clients": 0, "empty_since": time.time(), "retire": False}
    lock = threading.Lock()

    def bye(code: int = 0):
        svc.shutdown()
        os._exit(code)

    def client(conn):
        cid = ""
        try:
            hello = conn.recv()
            label = str(hello.get("label") or "an AI session")[:80]
            cid = f"{hello.get('pid', 0)}-{next(ids)}"
            conn.send({"version": __version__, "cid": cid, "pid": os.getpid()})
            svc.connect(cid, label)
            with lock:
                state["clients"] += 1
            while True:
                msg = conn.recv()
                op = msg.get("op")
                if op == "call":
                    try:
                        parts = svc.handle(cid, label, str(msg.get("tool")), msg.get("kw") or {})
                    except Exception as e:  # never let one bad call end the session's connection
                        parts = [("text", f"ERROR: {e.__class__.__name__}: {e}")]
                    conn.send({"parts": parts})
                elif op == "retire":  # a relay of a newer version wants to start the new code
                    free = svc.owner is None and newer(str(hello.get("version", "")), __version__)
                    conn.send({"ok": free})
                    if free:
                        state["retire"] = True
                        threading.Timer(0.3, bye).start()
                        return
                else:
                    conn.send({"parts": [("text", f"ERROR: unknown request {op!r}")]})
        except (EOFError, OSError):
            pass
        finally:
            if cid:
                svc.disconnect(cid)
                with lock:
                    state["clients"] -= 1
                    if state["clients"] <= 0:
                        state["empty_since"] = time.time()
            try:
                conn.close()
            except OSError:
                pass

    def watchdog():
        while True:
            time.sleep(5)
            with lock:
                idle = state["clients"] <= 0 and time.time() - state["empty_since"] > IDLE_EXIT
            if idle:
                bye(0)

    threading.Thread(target=watchdog, daemon=True).start()
    while True:
        try:
            conn = listener.accept()
        except Exception:  # a client that failed the key check, or a broken pipe instance
            time.sleep(0.05)
            continue
        threading.Thread(target=client, args=(conn,), daemon=True).start()


def main() -> None:
    sys.exit(serve_forever())


# ------------------------------------------------------------------ relay side
def spawn() -> None:
    """Start the background server, detached from this session (it outlives the session that started it)."""
    HOME.mkdir(parents=True, exist_ok=True)
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1_000_000:
            LOG_FILE.unlink()
    except OSError:
        pass
    log = open(LOG_FILE, "ab")
    # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP: a hidden console that the real interpreter inherits (a venv's
    # python.exe is a launcher; with DETACHED_PROCESS the interpreter it starts would open a visible console).
    base = 0x08000000 | 0x00000200
    for flags in (base | 0x01000000, base):  # also break away from the session's job object when allowed
        try:
            subprocess.Popen([sys.executable, "-m", "deskpilot.daemon"], stdin=subprocess.DEVNULL, stdout=log,
                             stderr=subprocess.STDOUT, creationflags=flags, close_fds=True)
            return
        except OSError:
            continue
    raise RuntimeError("could not start the DeskPilot background server")


class Relay:
    """One AI session's connection to the shared server. Calls are sent one at a time."""

    def __init__(self, label: str):
        self.label = label
        self.conn = None
        self.lock = threading.Lock()

    def _connect(self, wait: float = 20.0):
        from multiprocessing.connection import Client

        deadline = time.time() + wait
        started = retired = False
        while True:
            try:
                conn = Client(ADDRESS, family="AF_PIPE", authkey=authkey())
                conn.send({"op": "hello", "version": __version__, "label": self.label, "pid": os.getpid()})
                info = conn.recv()
                if newer(__version__, str(info.get("version", ""))) and not retired:
                    conn.send({"op": "retire"})
                    ok = conn.recv().get("ok")
                    if ok:  # it is stepping down: start this version
                        conn.close()
                        retired = True
                        time.sleep(0.8)
                        continue
                return conn
            except (FileNotFoundError, ConnectionError, EOFError, OSError):
                if time.time() > deadline:
                    raise RuntimeError("DeskPilot's background server did not start; details in "
                                       f"{LOG_FILE}")
                if not started:
                    spawn()
                    started = True
                time.sleep(0.25)

    def call(self, tool: str, kw: dict) -> list[tuple[str, object]]:
        with self.lock:
            if self.conn is None:
                try:
                    self.conn = self._connect()
                except Exception as e:
                    return [("text", f"ERROR: {e}")]
            try:
                self.conn.send({"op": "call", "tool": tool, "kw": kw})
            except (OSError, EOFError):  # the server went away between calls: start or reach it again, once
                self.conn = None
                try:
                    self.conn = self._connect()
                    self.conn.send({"op": "call", "tool": tool, "kw": kw})
                except Exception as e:
                    self.conn = None
                    return [("text", f"ERROR: {e}")]
            try:
                return self.conn.recv()["parts"]
            except (OSError, EOFError):
                self.conn = None
                return [("text", "ERROR: DeskPilot's background server stopped during this call (the user may "
                                 "have used the kill switch). It was not finished: check the screen before you go "
                                 "on, and stop if the user ended DeskPilot.")]

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
            self.conn = None


if __name__ == "__main__":
    main()
