"""sleep ends early once the screen has settled; black boxes follow password and secret fields, never stay behind."""
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def _sleeper(monkeypatch, frames, effect=("click", True), next_step=None):
    """A Desktop whose screen shows frames(seconds since start) (a grey level)."""
    from PIL import Image

    from deskpilot import desktop as dk
    from deskpilot.config import Rect

    d = dk.Desktop.__new__(dk.Desktop)
    monkeypatch.setattr(dk.Desktop, "areas", property(lambda s: [Rect(0, 0, 400, 300)]))
    t0 = time.time()
    monkeypatch.setattr(dk, "grab", lambda a: Image.new("RGB", (400, 300), (frames(time.time() - t0),) * 3))
    d._last_effect, d._next_step = effect, next_step
    return d


def _timed(d, step):
    t = time.time()
    note = d._step(step)
    return time.time() - t, note


def test_sleep_ends_once_the_screen_settled(monkeypatch):
    took, note = _timed(_sleeper(monkeypatch, lambda t: 200), {"sleep": 2})
    assert 0.9 < took < 1.5 and "settled" in note


def test_sleep_restarts_the_quiet_time_when_something_loads(monkeypatch):
    took, _ = _timed(_sleeper(monkeypatch, lambda t: 200 if t < 0.6 else 60), {"sleep": 2.5})
    assert 1.5 < took < 2.1


@pytest.mark.parametrize("step,effect,next_step", [
    ({"sleep": 1.4, "exact": True}, ("click", True), None),
    ({"sleep": 1.4}, ("click", False), None),                    # the click has not done anything yet
    ({"sleep": 1.4}, ("", False), None),                         # no step before it
    ({"sleep": 1.4}, ("navigate", True), None),                  # pages load in stages: longer quiet time
    ({"sleep": 1.4}, ("click", True), {"click": [10, 20]}),      # pixels: nothing checks they are right
    ({"sleep": 1.4}, ("click", True), {"type": "x"}),            # goes to whatever has the focus
])
def test_sleep_keeps_its_full_time(monkeypatch, step, effect, next_step):
    took, note = _timed(_sleeper(monkeypatch, lambda t: 200, effect, next_step), step)
    assert took >= 1.39 and not note


def test_long_sleeps_are_never_cut(monkeypatch):
    from deskpilot import desktop as dk

    slept = []
    d = _sleeper(monkeypatch, lambda t: 200)
    monkeypatch.setattr(dk.time, "sleep", slept.append)
    d._step({"sleep": 8})
    assert slept == [8]


def _masker(monkeypatch, live, wins=None):
    from deskpilot import desktop as dk
    from deskpilot.perceive import RefTable
    from deskpilot.privacy import Privacy
    from deskpilot.winutil import Win

    d = dk.Desktop.__new__(dk.Desktop)
    d.privacy, d.refs, d.web = Privacy({}), RefTable(), {}
    d._secret_fields, d._secret_spots = set(), []
    d.refs.assign("edit", "Password", "", (10, 10, 110, 30), True, True)
    monkeypatch.setattr(dk.winutil, "windows",
                        lambda *a, **k: wins or [Win(1, "App", "x", (0, 0, 800, 600), False, 1)])
    monkeypatch.setattr(Win, "exe", lambda s: "app.exe")
    monkeypatch.setattr(dk, "_root_at", lambda x, y: 1)
    d.uia = type("U", (), {"protected_rects": lambda s, h, names: live(h)})()
    return d


def _area():
    from deskpilot.config import Rect

    return Rect(0, 0, 800, 600)


def test_black_box_follows_the_field_and_goes_away_with_it(monkeypatch):
    now = [(10, 200, 110, 220)]
    d = _masker(monkeypatch, lambda h: list(now))
    assert d._private_rects(_area()) == [(10, 200, 110, 220)]  # moved: not at (10, 10) any more
    now.clear()
    assert d._private_rects(_area()) == []


def test_unreadable_window_keeps_the_last_known_place_hidden(monkeypatch):
    def broken(h):
        raise OSError("no access")

    assert _masker(monkeypatch, broken)._private_rects(_area()) == [(10, 10, 110, 30)]


def test_field_behind_another_window_is_not_drawn_over_it(monkeypatch):
    from deskpilot import desktop as dk

    d = _masker(monkeypatch, lambda h: [(10, 10, 110, 30)])
    monkeypatch.setattr(dk, "_root_at", lambda x, y: 99)
    assert d._private_rects(_area()) == []


def test_secret_typed_into_an_ocr_target_stays_hidden_until_the_page_changes(monkeypatch):
    from deskpilot.winutil import Win

    wins = [Win(1, "Terminal", "x", (0, 0, 800, 600), False, 1)]
    d = _masker(monkeypatch, lambda h: [], wins)
    d._secret_spots = [(1, "Terminal", (0, 0, 800, 600), (50, 50, 90, 70))]
    assert d._private_rects(_area()) == [(50, 50, 90, 70)]
    wins[0].title = "Other page"
    assert d._private_rects(_area()) == []
