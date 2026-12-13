"""Steps are checked before they run (the user may have changed the screen), and the step log stays complete."""
import json
import sys

import pytest
from PIL import Image, ImageDraw

win = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def _screen(zoomed: bool = False):
    img = Image.new("RGB", (1920, 1080), (250, 250, 250))
    d = ImageDraw.Draw(img)
    s = 2 if zoomed else 1
    d.rectangle((300, 200, 300 + 400 * s, 200 + 60 * s), fill=(30, 30, 30))
    return img


def _desk(monkeypatch, user: list[str], screen_after, fg_before=100, fg_now=100):
    from deskpilot import desktop as dk
    from deskpilot.config import Rect
    from deskpilot.perceive import thumb

    d = dk.Desktop.__new__(dk.Desktop)
    d.areas_ = [Rect(0, 0, 1920, 1080)]
    monkeypatch.setattr(dk.Desktop, "areas", property(lambda self: self.areas_))
    d._moving = None
    d.input = type("I", (), {"user_active": lambda self: list(user)})()
    d._yield_to_user = lambda: 2.0
    d._window_desc = lambda h: f"window {h}"
    monkeypatch.setattr(dk, "grab", lambda area: screen_after)
    monkeypatch.setattr(dk.winutil, "foreground", lambda: fg_now)
    monkeypatch.setattr(dk, "_root_of", lambda h: h)
    return d, thumb(_screen()), fg_before


@win
def test_user_changed_screen_stops_the_batch(monkeypatch):
    from deskpilot.desktop import ScreenChanged

    d, before, fg = _desk(monkeypatch, ["used the mouse or keyboard"], _screen(zoomed=True))
    with pytest.raises(ScreenChanged, match="screen changed"):
        d._verify_unchanged({"click": [10, 10]}, 2, 5, before, fg, [])


@win
def test_user_nudged_mouse_but_screen_same_goes_on(monkeypatch):
    d, before, fg = _desk(monkeypatch, ["moved the mouse"], _screen())
    notes = []
    d._verify_unchanged({"click": [10, 10]}, 2, 5, before, fg, notes)
    assert notes and "went on" in notes[0]


@win
def test_user_switched_window_stops_the_batch(monkeypatch):
    from deskpilot.desktop import ScreenChanged

    d, before, fg = _desk(monkeypatch, ["used the mouse or keyboard"], _screen(), fg_before=100, fg_now=200)
    with pytest.raises(ScreenChanged, match="window 200"):
        d._verify_unchanged({"type": "x"}, 1, 3, before, fg, [])


@win
def test_no_user_input_no_check(monkeypatch):
    d, before, fg = _desk(monkeypatch, [], _screen(zoomed=True))
    notes = []
    d._verify_unchanged({"sleep": 1}, 1, 3, before, fg, notes)  # a wait step never stops the batch
    assert notes == []


@win
def test_input_since_ours_handles_clock_wrap(monkeypatch):
    from deskpilot import act

    monkeypatch.setattr(act, "_ours", 0xFFFFFF00)
    monkeypatch.setattr(act, "last_input_tick", lambda: 0x00000200)  # after ours, across the 32-bit wrap
    assert act.input_since_ours()
    monkeypatch.setattr(act, "last_input_tick", lambda: 0xFFFFFF00 + 100)  # ours, arriving a little late
    assert not act.input_since_ours()
    monkeypatch.setattr(act, "last_input_tick", lambda: 0xFFFFF000)  # before ours
    assert not act.input_since_ours()


@win
def test_held_keys_are_released(monkeypatch):
    from deskpilot import act

    sent = []
    monkeypatch.setattr(act, "_send", lambda *i: sent.append(i))
    inp = act.Input()
    inp.key_down("ctrl")
    assert inp.held == {0x11}
    assert inp.release_held() == ["ctrl"] and not inp.held and len(sent) == 2


def test_private_typed_text_is_not_logged():
    from deskpilot.desktop import _private_input

    assert _private_input("5.223.51.174:22", "Server IP address and port")
    assert _private_input("root", "User name")
    assert _private_input("fastlane@app.iam.gserviceaccount.com", "")
    assert _private_input("123456", "Verification code")
    assert not _private_input("Hire a Flutter App Developer", "Headline 1")
    assert not _private_input("https://tahiralvi.com/projects", "Address and search bar")
    assert not _private_input("Germany", "Enter a location to include or exclude")


@win
def test_zoom_keys_are_tracked(monkeypatch):
    from deskpilot import desktop as dk

    d = dk.Desktop.__new__(dk.Desktop)
    d._zoomed = ""
    d._window_desc = lambda h: '"Chrome"'
    monkeypatch.setattr(dk.winutil, "foreground", lambda: 5)
    assert "stale" in d._zoom_note("ctrl+minus") and d._zoomed == '"Chrome"'
    assert d._zoom_note("ctrl+a") == "" and d._zoomed
    assert "reset" in d._zoom_note("ctrl+0") and d._zoomed == ""


def _tl(tmp_path, monkeypatch):
    from deskpilot import timeline

    monkeypatch.setattr(timeline, "DIR", tmp_path)
    monkeypatch.setattr(timeline, "LOG", tmp_path / "timeline.jsonl")
    monkeypatch.setattr(timeline, "PAGE", tmp_path / "timeline.html")
    return timeline


def test_timeline_page_shows_more_than_400(tmp_path, monkeypatch):
    tl = _tl(tmp_path, monkeypatch)
    for i in range(650):
        tl.append({"kind": "step", "text": f"step-{i}-x", "ok": True})
    page = (tmp_path / "timeline.html").read_text(encoding="utf-8") if tl.build_html() else ""
    assert "step-0-x" in page and "650 steps" in page
    tl.build_html(limit=100)
    page = (tmp_path / "timeline.html").read_text(encoding="utf-8")
    assert "latest 100 of 650" in page and "step-0-x" not in page


def test_timeline_failed_step_keeps_its_picture(tmp_path, monkeypatch):
    tl = _tl(tmp_path, monkeypatch)
    t = tl.Timeline(enabled=True, keep_days=7)
    t.record("click Send  ✗ no element", ok=False, img=Image.new("RGB", (100, 80)))
    t.record("✓ done", kind="mark")
    rows = tl.entries()
    assert rows[0]["thumb"].endswith(".jpg") and "thumb" not in rows[1]


def test_timeline_prune_leaves_log_alone_when_nothing_expires(tmp_path, monkeypatch):
    import time

    tl = _tl(tmp_path, monkeypatch)
    tl.append({"kind": "step", "text": "fresh", "ok": True})
    stamp = (tmp_path / "timeline.jsonl").stat().st_mtime_ns
    time.sleep(0.02)
    tl.prune(7)
    assert (tmp_path / "timeline.jsonl").stat().st_mtime_ns == stamp
    assert json.loads((tmp_path / "timeline.jsonl").read_text(encoding="utf-8"))["text"] == "fresh"


# ---- the user used the PC between two act() calls (while the AI was thinking)

def _between(monkeypatch, user_input: bool, screen_now, fg_then=100, fg_now=100, fg_on_screen=True):
    from deskpilot import desktop as dk
    from deskpilot.config import Rect
    from deskpilot.perceive import thumb

    d = dk.Desktop.__new__(dk.Desktop)
    d.areas_ = [Rect(0, 0, 1920, 1080)]
    monkeypatch.setattr(dk.Desktop, "areas", property(lambda self: self.areas_))
    d._moving = None
    d.last_look = 1.0
    d._seen = (thumb(_screen()), fg_then)
    d._window_desc = lambda h: f"window {h}"
    d._yield_to_user = lambda: 0.0
    monkeypatch.setattr(dk.act_mod, "input_since_ours", lambda margin=250: user_input)
    monkeypatch.setattr(dk.act_mod, "buttons_down", lambda: False)
    monkeypatch.setattr(dk.act_mod, "ms_since_input", lambda: 5000)
    monkeypatch.setattr(dk, "grab", lambda area: screen_now)
    monkeypatch.setattr(dk.winutil, "foreground", lambda: fg_now)
    monkeypatch.setattr(dk, "_root_of", lambda h: h)
    monkeypatch.setattr(dk, "_related", lambda a, b: False)
    monkeypatch.setattr(dk, "_on_areas", lambda h, areas: fg_on_screen)
    return d


@win
def test_between_calls_no_input_goes_on(monkeypatch):
    d = _between(monkeypatch, False, _screen(zoomed=True))
    assert d._user_changed_screen([{"click": "e1"}]) == ""


@win
def test_between_calls_user_changed_screen_stops(monkeypatch):
    d = _between(monkeypatch, True, _screen(zoomed=True))
    assert "screen changed" in d._user_changed_screen([{"click": "e1"}])


@win
def test_between_calls_user_input_same_screen_goes_on(monkeypatch):
    d = _between(monkeypatch, True, _screen())
    assert d._user_changed_screen([{"click": "e1"}]) == ""


@win
def test_between_calls_terminal_on_other_screen(monkeypatch):
    # The user typed to the AI in a terminal on another screen: a click puts focus back, so go on...
    d = _between(monkeypatch, True, _screen(), fg_now=200, fg_on_screen=False)
    assert d._user_changed_screen([{"click": "e1"}]) == ""
    # ...but keys sent first would land in the terminal.
    assert "window 200" in d._user_changed_screen([{"key": "enter"}])
    assert "window 200" in d._user_changed_screen([{"type": "hi"}])
    assert d._user_changed_screen([{"type": "hi", "into": "e3"}]) == ""


@win
def test_stale_screenshot_coordinates_are_refused(monkeypatch):
    from deskpilot import desktop as dk

    d = dk.Desktop.__new__(dk.Desktop)
    d._shot_stale = "the user used the PC since you last looked and the screen changed"
    with pytest.raises(dk.AgentError, match="new screenshot"):
        d._resolve([100, 200])


def test_secret_value_is_scrubbed_from_text():
    from deskpilot.privacy import Privacy

    p = Privacy({"redact_secrets": False})
    key = "zq_live_51HxAbCdEfGhIjKlMnOp"
    p.add_secret(key)
    assert key not in p.text(f"value: {key} end") and "[secret]" in p.text(f"value: {key}")
    assert "zq_live_51" not in p.text('edit "API key" = "zq_live_51HxAbC…"')  # shown shortened
    p.add_secret("short123")
    assert p.text("pin short123.") == "pin [secret]."


def _secret_desk(monkeypatch, box_output: bytes):
    from deskpilot import desktop as dk
    from deskpilot.privacy import Privacy

    d = dk.Desktop.__new__(dk.Desktop)
    d.privacy = Privacy({})
    d._secret_fields = set()
    d._typed_secret = False
    d._resolve = lambda t: (10, 20, "API key", {"role": "edit"})
    d._guard_point = lambda x, y: None
    d._guard_keys = lambda: None
    d._settled_focus = lambda: None
    d.ui_state = d.ui_log = lambda *a: None
    pasted = []
    d._clip_paste = lambda text: pasted.append(text) or 0
    d.input = type("I", (), {"expect": None, "grace": lambda s: None, "mark": lambda s: None,
                             "click": lambda s, x, y: None, "press": lambda s, k: None})()
    monkeypatch.setattr(dk, "audit", lambda e: None)
    monkeypatch.setattr(dk.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": box_output})())
    return d, pasted


@win
def test_ask_secret_pastes_without_telling_the_ai(monkeypatch):
    d, pasted = _secret_desk(monkeypatch, b"sk-abcdefghijklmnop1234")
    note = d._ask_secret({"ask_secret": "OpenAI key", "into": "e5"})
    assert pasted == ["sk-abcdefghijklmnop1234"]
    assert "sk-abc" not in note and "never see" in note
    assert d._typed_secret and ("edit", "API key") in d._secret_fields
    assert "sk-abc" not in d.privacy.text("field: sk-abcdefghijklmnop1234")


@win
def test_ask_secret_cancelled(monkeypatch):
    from deskpilot.desktop import AgentError

    d, pasted = _secret_desk(monkeypatch, b"")
    with pytest.raises(AgentError, match="cancelled"):
        d._ask_secret({"ask_secret": "OpenAI key", "into": "e5"})
    assert pasted == []


@win
def test_ask_secret_needs_a_field(monkeypatch):
    from deskpilot.desktop import AgentError

    d, _ = _secret_desk(monkeypatch, b"x")
    with pytest.raises(AgentError, match="into"):
        d._ask_secret({"ask_secret": "OpenAI key"})


@win
def test_empty_screen_points_to_windows_elsewhere(monkeypatch):
    from deskpilot import desktop as dk
    from deskpilot.config import Rect
    from deskpilot.privacy import Privacy
    from deskpilot.winutil import Win

    d = dk.Desktop.__new__(dk.Desktop)
    d.areas_ = [Rect(0, 0, 1920, 1200)]
    monkeypatch.setattr(dk.Desktop, "areas", property(lambda self: self.areas_))
    d.privacy = Privacy({})
    d.win_refs, d.win_by_ref = {}, {}
    wins = [Win(1, "YouTube - Google Chrome", "Chrome_WidgetWin_1", (-32000, -32000, -31840, -31972), True, 10),
            Win(2, "Herdr", "x", (1920, 0, 3840, 1200), False, 11)]
    monkeypatch.setattr(dk.winutil, "windows", lambda include_minimized=False: wins)
    monkeypatch.setattr(Win, "exe", lambda self: "chrome.exe", raising=False)
    out = d._nothing_here()
    assert '"YouTube - Google Chrome" (minimized)' in out and '"Herdr" (on another screen)' in out
    assert "move_here" in out
    monkeypatch.setattr(dk.winutil, "windows", lambda include_minimized=False: [])
    assert "anywhere else" in d._nothing_here()
