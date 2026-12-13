"""One DeskPilot server for every AI session: the first session to call owns it, the others get BUSY."""
import time
from concurrent.futures import Future

import pytest

pytest.importorskip("win32gui")


class FakeDesk:
    def __init__(self):
        self.agents, self.finished, self.logs = [], [], []
        self.paused = False
        self.privacy = type("P", (), {"text": staticmethod(lambda s: s)})()
        self.gate = type("G", (), {"policy": type("Pol", (), {"rules": {"owner_idle_seconds": 120}})()})()

    def call(self, fn, *a, **kw):
        f = Future()
        f.set_result(fn(*a, **kw))
        return f

    def new_agent(self, label):
        self.agents.append(label)

    def finish(self, summary="", reason="done"):
        self.finished.append(reason)
        return "Overlay hidden."

    def snapshot(self, *a):
        return "screen"

    busy = idle = lambda self: None
    ui_state = lambda self, *a: None
    ui_log = lambda self, t: self.logs.append(t)
    add_tokens = lambda self, n: None


def _svc():
    from deskpilot.service import Service

    s = Service(FakeDesk())
    s.connect("a", "claude in niawu")
    s.connect("b", "claude in site")
    return s


def _text(parts):
    return "".join(v for k, v in parts if k == "text")


def test_first_session_owns_and_others_get_busy():
    s = _svc()
    assert "screen" in _text(s.handle("a", "claude in niawu", "snapshot", {}))
    out = _text(s.handle("b", "claude in site", "snapshot", {}))
    assert out.startswith("BUSY") and "claude in niawu" in out and "None of your call ran" in out
    assert s.desk.agents == ["claude in niawu"]
    assert any("waiting: claude in site" in t for t in s.desk.logs)


def test_done_frees_it_for_the_next_session():
    s = _svc()
    s.handle("a", "claude in niawu", "snapshot", {})
    assert "BUSY" not in _text(s.handle("b", "claude in site", "done", {}))  # b's done doesn't end a's task
    assert s.owner.cid == "a"
    s.handle("a", "claude in niawu", "done", {"summary": "ok"})
    assert s.owner is None
    assert "screen" in _text(s.handle("b", "claude in site", "snapshot", {}))
    assert s.desk.agents == ["claude in niawu", "claude in site"]


def test_quiet_owner_is_taken_over():
    s = _svc()
    s.handle("a", "claude in niawu", "snapshot", {})
    s.owner.last = time.time() - 500
    assert "screen" in _text(s.handle("b", "claude in site", "snapshot", {}))
    assert s.owner.cid == "b" and "idle" in s.desk.finished


def test_owner_disconnect_frees_it():
    s = _svc()
    s.handle("a", "claude in niawu", "snapshot", {})
    s.disconnect("a")
    assert s.owner is None and s.desk.finished == ["idle"]
    assert "screen" in _text(s.handle("b", "claude in site", "snapshot", {}))


def test_running_owner_is_never_taken_over_even_when_long():
    s = _svc()
    s.handle("a", "claude in niawu", "snapshot", {})
    s.owner.running, s.owner.last = 1, time.time() - 500  # a long act still running
    assert _text(s.handle("b", "claude in site", "snapshot", {})).startswith("BUSY")


def test_each_session_gets_whats_new_once():
    s = _svc()
    assert "[DeskPilot" in _text(s.handle("a", "claude in niawu", "snapshot", {}))
    assert "[DeskPilot" not in _text(s.handle("a", "claude in niawu", "snapshot", {}))


def test_unknown_tool_and_bad_arguments():
    s = _svc()
    assert "unknown tool" in _text(s.handle("a", "x", "format_disk", {}))
    assert "ERROR" in _text(s.handle("a", "x", "snapshot", {"nope": 1}))
    assert s.owner.running == 0


def test_only_newer_relays_retire_the_server():
    from deskpilot.daemon import newer

    assert newer("0.5.0", "0.4.3") and newer("0.4.10", "0.4.9")
    assert not newer("0.4.3", "0.5.0") and not newer("0.5.0", "0.5.0")
