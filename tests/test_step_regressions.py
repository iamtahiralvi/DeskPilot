"""Bugs found in the issues log of v0.5.1, and steps that failed because they gave up too early."""
import sys

import pytest

win = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
pytestmark = win


def _desk():
    from deskpilot import desktop as dk

    d = dk.Desktop.__new__(dk.Desktop)
    d._check_paused = lambda: None
    return d


@pytest.mark.parametrize("from_file", [False, True])
def test_paste_step_pastes(tmp_path, from_file):
    d = _desk()
    pasted, keys = [], []
    d._settled_focus = lambda: None
    d._guard_keys = lambda: None
    d._require = lambda a: None
    d._clip_paste = lambda text: pasted.append(text) or 0
    d.uia = type("U", (), {"focused": lambda s: None})()
    d.input = type("I", (), {"press": lambda s, k: keys.append(k)})()
    f = tmp_path / "a.txt"
    f.write_text("hello", encoding="utf-8")
    note = d._step({"paste_file": str(f)} if from_file else {"paste": "hello", "clear": True, "enter": True})
    assert pasted == ["hello"] and "pasted 5 chars" in note
    assert keys == ([] if from_file else ["ctrl+a", "enter"])


@pytest.mark.parametrize("op", ["minimize", "maximize", "restore"])
def test_window_state_with_and_without_admin_helper(monkeypatch, op):
    from deskpilot import winutil

    shown, sent = [], []
    monkeypatch.setattr(winutil.win32gui, "ShowWindow", lambda h, c: shown.append(h))
    monkeypatch.setattr(winutil, "remote", None)
    winutil.set_state(7, op)
    assert shown == [7]
    monkeypatch.setattr(winutil, "remote", lambda name, /, **a: sent.append((name, a)))
    winutil.set_state(7, op)
    assert sent == [("set_state", {"hwnd": 7, "op": op})] and shown == [7]


def test_admin_helper_call_accepts_an_op_argument():
    import inspect

    from deskpilot import elevation

    calls = [f for c in vars(elevation).values() if inspect.isclass(c) for n, f in vars(c).items()
             if n in ("call", "_remote") and inspect.isfunction(f)]
    assert calls
    for f in calls:
        assert inspect.signature(f).parameters["op"].kind is inspect.Parameter.POSITIONAL_ONLY


def test_vanished_element_is_not_clicked_at_its_old_spot():
    from deskpilot.desktop import AgentError
    from deskpilot.perceive import RefInfo

    d = _desk()
    info = RefInfo("e1", "button", "Save", (0, 0, 10, 10))
    d.uia = type("U", (), {"relocate": lambda s, *a: ()})()
    with pytest.raises(AgentError, match="no longer on the screen"):
        d._locate_uia("e1", info)
    d.uia = type("U", (), {"relocate": lambda s, *a: None})()
    assert d._locate_uia("e1", info) == (5, 5)


@pytest.mark.parametrize("failing,expected", [(False, ()), (True, None)])
def test_relocate_tells_gone_from_unknown(monkeypatch, failing, expected):
    from deskpilot import perceive

    class Root:
        def FindAll(self, *a):
            if failing:
                raise OSError("window went away")
            return type("F", (), {"Length": 0})()

    u = perceive.UIA.__new__(perceive.UIA)
    u._hits = lambda *a: False
    u.uia = type("C", (), {"ElementFromHandle": lambda s, h: Root(), "CreatePropertyCondition": lambda s, *a: 1,
                           "CreateAndCondition": lambda s, *a: 1})()
    monkeypatch.setattr(perceive, "_root_hwnd_at", lambda x, y: 5)
    assert u.relocate(5, 5, "button", "Save", (0, 0, 10, 10)) == expected


def test_click_by_text_waits_for_a_late_menu(monkeypatch):
    from deskpilot import desktop as dk

    d = _desk()
    looks = []
    d._find = lambda t, r, n: looks.append(t) or (['e1 button "Post"'] if len(looks) >= 3 else [])
    d.refs = type("R", (), {"get": lambda s, r: _ref()})()
    d._locate_uia = lambda ref, info: (5, 5)
    assert d._resolve("Post")[:3] == (5, 5, "Post") and len(looks) == 3
    assert d._resolve({"text": "Post"})[:3] == (5, 5, "Post")
    assert d._resolve({"ref": "e1"})[:3] == (5, 5, "Post")
    monkeypatch.setattr(dk, "TEXT_WAIT", 0.3)
    d._find = lambda *a: []
    with pytest.raises(dk.AgentError, match="no element with text"):
        d._resolve("Nope")


def _ref():
    from deskpilot.perceive import RefInfo

    return RefInfo("e1", "button", "Post", (0, 0, 10, 10))


def test_wait_sees_text_only_ocr_can_read(monkeypatch):
    from deskpilot import desktop as dk

    d = _desk()
    d._present = lambda t: False
    monkeypatch.setattr(dk.winutil, "windows", lambda *a, **k: [])
    d._on_image = lambda t: t == "Add a caption"
    d._wait("Add a caption", 1.0, False)
    with pytest.raises(dk.AgentError, match="timed out"):
        d._wait("Missing", 0.5, False)
