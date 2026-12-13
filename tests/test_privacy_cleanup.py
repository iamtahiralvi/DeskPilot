"""keep_history off: a session's steps go at done(); issues are kept without screen content; wipe deletes it all."""
import json

from PIL import Image


def _tl(tmp_path, monkeypatch):
    from deskpilot import timeline

    monkeypatch.setattr(timeline, "DIR", tmp_path)
    monkeypatch.setattr(timeline, "LOG", tmp_path / "timeline.jsonl")
    monkeypatch.setattr(timeline, "PAGE", tmp_path / "timeline.html")
    return timeline


def test_forget_removes_only_this_sessions_steps(tmp_path, monkeypatch):
    tl = _tl(tmp_path, monkeypatch)
    t = tl.Timeline(enabled=True, keep_days=7, session="claude in niawu")
    t.record("type sk-secret into API key", img=Image.new("RGB", (50, 40)))
    t.record("click Save")
    other = tl.Timeline(enabled=True, keep_days=7, session="claude in site")
    other.record("other session", img=Image.new("RGB", (50, 40)))
    for th in t._saving + other._saving:
        th.join()
    tl.build_html()
    assert t.forget() == 2
    rows = tl.entries()
    assert [r["text"] for r in rows] == ["other session"]
    assert [p.name for p in tmp_path.glob("*.jpg")] == [rows[0]["thumb"]]
    assert not (tmp_path / "timeline.html").exists()


def test_issue_text_keeps_no_screen_content():
    from deskpilot.issues import scrub, target_type

    s = scrub('no element with text "Stripe API key sk_live_123" on screen; see https://x.com/a and C:\\Users\\me\\f.txt')
    assert "Stripe" not in s and "sk_live" not in s and "x.com" not in s and "Users" not in s
    assert s.startswith("no element with text")
    assert scrub("the user moved the mouse, and now \"Herdr\" (herdr-app.exe) is in front") == \
        'the user moved the mouse, and now "…" (herdr-app.exe) is in front'
    assert target_type({"click": [1, 2]}) == "xy" and target_type({"click": "e12"}) == "ref"
    assert target_type({"click": "Save"}) == "text" and target_type({"click": {"ocr": "x"}}) == "ocr"


def test_issues_record_writes_scrubbed_line(tmp_path, monkeypatch):
    from deskpilot import issues

    monkeypatch.setattr(issues, "FILE", tmp_path / "issues.jsonl")
    monkeypatch.setattr(issues, "HOME", tmp_path)
    issues.record("click", 'timed out after 10s waiting for "Team Keys"', target="text")
    row = json.loads((tmp_path / "issues.jsonl").read_text(encoding="utf-8"))
    assert row["kind"] == "click" and row["target"] == "text" and "Team" not in row["error"] and row["v"]


def test_plain_audit_drops_titles_and_summaries(tmp_path, monkeypatch):
    from deskpilot import policy

    f = tmp_path / "audit.jsonl"
    monkeypatch.setattr(policy, "AUDIT_FILE", f)
    monkeypatch.setattr(policy, "HOME", tmp_path)
    monkeypatch.setattr(policy, "AUDIT_DETAIL", False)
    policy.audit({"event": "asked", "kind": "click", "name": "Delete invoice 42", "answer": "deny",
                  "reason": "click 'Delete invoice 42'"})
    policy.audit({"event": "finish", "summary": "Sent the bank details to Marina"})
    rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
    assert rows[0] == {"t": rows[0]["t"], "event": "asked", "kind": "click", "answer": "deny"}
    assert "summary" not in rows[1]


def test_wipe_deletes_history_and_keeps_settings(tmp_path, monkeypatch):
    from deskpilot import wipe

    (tmp_path / "timeline").mkdir()
    (tmp_path / "timeline" / "a.jpg").write_bytes(b"x")
    audit = tmp_path / "audit.jsonl"
    audit.write_text("{}\n")
    issues_f = tmp_path / "issues.jsonl"
    issues_f.write_text("{}\n")
    policy_f = tmp_path / "policy.yaml"
    policy_f.write_text("timeline: true\n")
    monkeypatch.setattr(wipe, "_targets", lambda everything: [
        ("timeline", tmp_path / "timeline"), ("audit", audit)] + ([("issues", issues_f)] if everything else []))
    stopped = []
    monkeypatch.setattr(wipe, "stop_all", lambda include_browser=False: stopped.append(include_browser) or 3)
    assert wipe.run(["--yes"]) == 0
    assert stopped == [False] and not (tmp_path / "timeline").exists() and not audit.exists()
    assert issues_f.exists() and policy_f.exists()
    assert wipe.run(["--all", "--yes"]) == 0 and not issues_f.exists() and policy_f.exists()


def test_wipe_needs_confirmation_when_not_interactive(monkeypatch, tmp_path):
    from deskpilot import wipe

    monkeypatch.setattr(wipe, "_targets", lambda everything: [])
    monkeypatch.setattr(wipe, "stop_all", lambda include_browser=False: (_ for _ in ()).throw(AssertionError))
    monkeypatch.setattr("sys.stdin", None)
    assert wipe.run([]) == 2
