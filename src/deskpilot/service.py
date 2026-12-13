"""The shared server's side of every tool: run the call on the desktop for the AI session that owns DeskPilot.

One background process (daemon.py) owns the screen, the overlay and the control panel; each AI session's
`deskpilot serve` is a thin relay to it (server.py). The first session to make a call owns DeskPilot until it calls
done(), has been quiet for owner_idle_seconds, or disconnects. Any other session gets BUSY (who is working, since
when) and nothing of its call runs, so two agents never fight over the mouse.

A result is a list of parts: ("text", str) or ("image", jpeg bytes).
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from . import __version__, issues
from .desktop import AgentError, Desktop

# Clients can keep a tool list from an older DeskPilot after it is updated, so each session's first result
# names the newer act steps.
WHATS_NEW = (f"[DeskPilot {__version__}] act steps you may not see in an older tool list: "
             '{"paste":"long text","into":T?,"clear":true?} {"paste_file":"C:\\\\path\\\\file.txt"} (both give the '
             'user\'s clipboard back) {"navigate":"https://..."} {"type":"200","verify":true,"delay_ms":60} '
             '{"click":{"ocr":"Save"}} {"wait_ocr":"Save","timeout":60} {"wait_stable":"window","timeout":60} '
             '{"read":[x,y,w,h]}; act(observe="screenshot") returns an image too; clipboard(op="restore"); '
             'screen_info(op="admin") asks the user for admin mode when an admin window blocks your input; '
             '"WINDOWS SECURE DESKTOP" means a UAC prompt waits for the user; '
             '{"ask_secret":"Stripe secret key","into":T} lets the user paste an API key/token/password into a '
             'DeskPilot box that fills the field without you seeing it. DeskPilot is shared by every AI session on '
             'this PC: "BUSY" means another session is using it.')

TOOLS = ("screen_info", "snapshot", "find", "act", "launch", "window", "clipboard", "routine", "screenshot", "done")


@dataclass
class Owner:
    cid: str
    label: str
    since: float
    last: float
    running: int = 0


def _ago(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 60} min" if s >= 120 else f"{s}s"


class Service:
    def __init__(self, desk=None):
        self.desk = desk if desk is not None else Desktop()
        self.lock = threading.Lock()
        self.owner: Owner | None = None
        self.connected: dict[str, str] = {}  # cid -> label of every session that is connected now
        self.told: set[str] = set()          # sessions that have had WHATS_NEW
        self._busy_noted: dict[str, float] = {}
        try:
            self.owner_idle = float(self.desk.gate.policy.rules.get("owner_idle_seconds", 120))
        except (TypeError, ValueError, AttributeError):
            self.owner_idle = 120.0

    # ------------------------------------------------------------ sessions and ownership
    def connect(self, cid: str, label: str) -> None:
        with self.lock:
            self.connected[cid] = label

    def disconnect(self, cid: str) -> None:
        with self.lock:
            self.connected.pop(cid, None)
            self.told.discard(cid)
            self._busy_noted.pop(cid, None)
            if self.owner and self.owner.cid == cid:
                self._release("ended its session")

    def _release(self, why: str) -> None:
        """Hand DeskPilot back: hide the overlay and give the user their clipboard back (call with self.lock)."""
        o, self.owner = self.owner, None
        try:
            self.desk.call(self.desk.finish, "", "idle").result(timeout=30)
        except Exception:
            pass
        if o:
            self.desk.ui_log(f"↩ {o.label} {why}")

    def busy_text(self, o: Owner, now: float) -> str:
        doing = "is running a step right now" if o.running else f"last call {_ago(now - o.last)} ago"
        return (f"BUSY: another AI session ({o.label}) is using DeskPilot on this computer (for {_ago(now - o.since)}, "
                f"{doing}). None of your call ran. DeskPilot is free again when that session calls done() or has "
                f"been quiet for {int(self.owner_idle)}s. Don't retry in a loop: tell the user, or wait a minute and "
                "try once more.")

    def _enter(self, cid: str, label: str, tool: str) -> str | None:
        """Make `cid` the owner if DeskPilot is free. Returns the reply to give instead of running the call."""
        with self.lock:
            now = time.time()
            o = self.owner
            if o and o.cid != cid:
                if o.cid in self.connected and (o.running or now - o.last < self.owner_idle):
                    if tool == "done":
                        return "Nothing to finish: another AI session is using DeskPilot, not you."
                    if now - self._busy_noted.get(cid, 0) > 60:  # tell the user, without flooding the panel
                        self._busy_noted[cid] = now
                        self.desk.ui_log(f"⏳ waiting: {label}")
                    return self.busy_text(o, now)
                self._release("went quiet" if o.cid in self.connected else "ended its session")
            if not self.owner:
                if tool == "done":
                    return "Overlay hidden. Tell the user what you did."
                self.owner = Owner(cid, label, now, now)
                self.desk.call(self.desk.new_agent, label).result()
            self.owner.running += 1
            self.owner.last = now
            return None

    def _leave(self, cid: str, tool: str) -> None:
        with self.lock:
            o = self.owner
            if o and o.cid == cid:
                o.running = max(0, o.running - 1)
                o.last = time.time()
                if tool == "done":
                    self.owner = None

    # ------------------------------------------------------------ calls
    def handle(self, cid: str, label: str, tool: str, kw: dict) -> list[tuple[str, object]]:
        if tool not in TOOLS:
            return [("text", f"ERROR: unknown tool {tool}")]
        refused = self._enter(cid, label, tool)
        if refused:
            return [("text", refused)]
        try:
            parts = getattr(self, "t_" + tool)(**(kw or {}))
        except TypeError as e:  # bad arguments from a client with an older tool list
            parts = [("text", f"ERROR: {e}")]
        finally:
            self._leave(cid, tool)
        if cid not in self.told:
            self.told.add(cid)
            for i, (kind, value) in enumerate(parts):
                if kind == "text":
                    parts[i] = ("text", WHATS_NEW + "\n" + value)
                    break
        return parts

    def _run(self, fn, *a, **kw) -> str:
        d = self.desk
        d.busy()
        d.ui_state("working")
        try:
            out = d.call(fn, *a, **kw).result()
        except AgentError as e:
            out = f"ERROR: {e}"
            issues.record(getattr(fn, "__name__", "tool"), d.privacy.text(str(e)))
        except Exception as e:  # never take the server down on a desktop hiccup
            out = f"ERROR: {e.__class__.__name__}: {e}"
            issues.record(getattr(fn, "__name__", "tool"), d.privacy.text(f"{e.__class__.__name__}: {e}"))
        finally:
            d.ui_state("paused" if d.paused else "idle")
            d.idle()
        if isinstance(out, tuple):  # act(observe="screenshot"): (text, jpeg)
            text, img = out
            d.add_tokens(len(img) // 50)
            out = (d.privacy.text(text), img)
            d.add_tokens(len(out[0]) // 4)
            return out
        out = d.privacy.text(out)
        d.add_tokens(len(out) // 4)
        return out

    def _text(self, fn, *a, **kw) -> list:
        out = self._run(fn, *a, **kw)
        if isinstance(out, tuple):
            return [("text", out[0]), ("image", out[1])]
        return [("text", out)]

    # ------------------------------------------------------------ tools (arguments as server.py defines them)
    def t_screen_info(self, op="info", screen=None):
        d = self.desk
        if op == "pick":
            return self._text(d.pick)
        if op == "admin":
            return self._text(lambda: (d.ensure_ready(), d.admin_on())[1])
        if op == "admin_off":
            return self._text(d.admin_off)
        if op == "switch":
            return self._text(d.switch_screen, screen or "1")
        return self._text(lambda: (d.ensure_ready(), d.info())[1])

    def t_snapshot(self, scope="window", filter=None, max_nodes=250, region=None):
        return self._text(self.desk.snapshot, scope, filter, max_nodes, region)

    def t_find(self, text=None, role=None, limit=15):
        return self._text(self.desk.find, text, role, limit)

    def t_act(self, steps, observe="diff"):
        return self._text(self.desk.act, steps, observe)

    def t_launch(self, target, new_window=False):
        return self._text(self.desk.launch, target, True, new_window)

    def t_window(self, op="list", target=None):
        return self._text(self.desk.window, op, target)

    def t_clipboard(self, op="get", text=None, file=None):
        return self._text(self.desk.clipboard, op, text, file)

    def t_routine(self, op="list", name=None, params=None, steps=None, description=""):
        return self._text(self.desk.routine, op, name, steps, params, description)

    def t_screenshot(self, ref=None, region=None, marks=False, max_side=1280, screen=None):
        d = self.desk
        d.busy()
        d.ui_state("working")
        try:
            data, note = d.call(d.screenshot, ref, region, marks, max_side, screen).result()
        except Exception as e:
            return [("text", d.privacy.text(f"ERROR: {e}"))]
        finally:
            d.ui_state("paused" if d.paused else "idle")
            d.idle()
        d.add_tokens(len(data) // 50)
        return [("image", data), ("text", d.privacy.text(note))]

    def t_done(self, summary=""):
        d = self.desk
        d.busy()
        return [("text", d.privacy.text(d.call(d.finish, summary).result()))]

    def shutdown(self) -> None:
        d = self.desk
        try:
            d.call_admin_off()
            d.screen_lock.release()
            d.overlay.stop()
        except Exception:
            pass
