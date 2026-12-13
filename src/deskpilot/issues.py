"""Issues log: what went wrong, without what was on the screen. Kept to improve DeskPilot.

~/.deskpilot/issues.jsonl gets one line per failed step or tool error: time, DeskPilot version, step kind, how the
target was given (ref, text, [x,y], ocr) and the error with every quoted text, number, URL, email and path removed.
No window titles, typed text, page text or pictures. `deskpilot wipe --all` deletes it.
"""
from __future__ import annotations

import json
import re
import time

from .config import HOME

FILE = HOME / "issues.jsonl"
MAX_LINES = 5000

_SCRUB = (
    (re.compile(r"https?://\S+|www\.\S+", re.I), "<url>"),
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "<email>"),
    (re.compile(r"[A-Za-z]:\\[^\s\"']*|\\\\[^\s\"']+"), "<path>"),
    (re.compile(r"\"[^\"\n]*\"|“[^”\n]*”|'[^'\n]*'"), '"…"'),
    (re.compile(r"\b[ebw]\d+\b"), "<ref>"),
    (re.compile(r"\d+"), "N"),
)


def scrub(text: str) -> str:
    """Keep the shape of an error message, drop anything that came from the user's screen or typing."""
    for pattern, repl in _SCRUB:
        text = pattern.sub(repl, text)
    return " ".join(text.split())[:200]


def target_type(step) -> str:
    if not isinstance(step, dict):
        return ""
    for k in ("click", "dblclick", "rclick", "hover", "into", "drag", "at"):
        v = step.get(k)
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            return "xy"
        if isinstance(v, dict):
            return "ocr" if "ocr" in v else "dict"
        return "ref" if re.fullmatch(r"[ebw]\d+", str(v).strip()) else "text"
    return ""


def record(kind: str, error: str, **extra) -> None:
    """kind: the step kind (click, type...) or tool name. `error` is scrubbed here; pass already-redacted text."""
    try:
        from . import __version__

        HOME.mkdir(parents=True, exist_ok=True)
        entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "v": __version__, "kind": kind, "error": scrub(error),
                 **{k: v for k, v in extra.items() if v not in (None, "")}}
        with FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def trim() -> None:
    """Keep the newest MAX_LINES lines."""
    try:
        lines = FILE.read_text(encoding="utf-8").splitlines()
        if len(lines) > MAX_LINES:
            FILE.write_text("\n".join(lines[-MAX_LINES:]) + "\n", encoding="utf-8")
    except OSError:
        pass
