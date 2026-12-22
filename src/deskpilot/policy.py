"""Permission rules: allow / ask / deny, the confirm dialog, and the audit log."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field

import yaml

from .config import AUDIT_FILE, HOME, POLICY_FILE

DEFAULT_POLICY = {
    # Click targets whose name matches any of these words need your OK.
    "ask_click_words": [
        "delete", "remove", "uninstall", "erase", "format", "wipe", "discard", "permanently",
        "pay", "buy", "purchase", "place order", "checkout", "subscribe", "donate", "transfer",
        "send", "post", "publish", "submit", "sign out", "log out", "logout", "reset", "factory",
        "empty recycle bin", "shut down", "restart", "install",
    ],
    # Key combos that need your OK (Delete only when focus is not a text field).
    "ask_keys": ["delete", "shift+delete", "alt+f4", "ctrl+w", "ctrl+shift+w"],
    # Programs that need your OK before launching.
    "ask_launch": ["cmd", "powershell", "pwsh", "regedit", "wt", "terminal", "taskmgr", "diskpart",
                   "mmc", "gpedit", "control"],
    # Accepting terms and conditions, license agreements (EULA), privacy policies and cookie banners: clicking
    # "Accept", "I agree", "Accept all", or ticking "I agree to the Terms". ask = the AI clicks it and you get a
    # popup ("Allow for session" lets it accept every other agreement until that AI session ends); allow = no popup;
    # deny = never. Buttons that may mean something else ("Allow all", "Accept invitation", a bare "Accept") are
    # asked every time: neither "Allow for session" nor allow covers them.
    "accept_terms": "ask",
    "accept_terms_words": ["accept", "accepted", "agree", "i agree", "i accept", "accept all", "allow all",
                           "consent", "acknowledge"],
    "ask_close_window": True,
    "ask_password_typing": True,
    "ask_switch_screen": True,
    # Click targets matching these are always refused.
    "deny_click_words": [],
    "confirm_timeout_seconds": 180,
    # Privacy: windows whose title/app contains any of these are never read, captured or clicked.
    "private_windows": ["1password", "bitwarden", "keepass", "lastpass", "dashlane", "proton pass",
                        "windows security", "credential manager", "authenticator",
                        "allow remote debugging", "user account control"],
    # Off by default: your everyday Chrome/Edge is read through the screen (Windows accessibility), so Chrome never
    # shows "Allow remote debugging?". True = also connect DevTools to it for more precise page reading (needs
    # chrome://inspect/#remote-debugging turned on, and YOU click Allow once per session; the agent never can).
    # The DeskPilot browser ("agent browser <url>") always gets precise control without that prompt.
    "use_my_browser": False,
    # Replace API keys, tokens, card numbers, IBANs and private keys with placeholders before the AI sees them.
    "redact_secrets": True,
    # Website-specific words that always need your OK (e.g. Play Console publishing).
    # Hide the border / agent cursor / panel when the agent has made no call for this long (0 = never).
    # The agent also hides it right away by calling done() when a task is finished.
    "hide_overlay_after_idle_seconds": 30,
    # When you grab the mouse while the agent works, it steps aside and continues once the mouse has been still
    # (and no button held) for user_mouse_idle_seconds. It gives up the current call after this many seconds.
    "wait_for_user_mouse_seconds": 60,
    "user_mouse_idle_seconds": 1.5,
    # Pause the agent once one task (until it calls done()) has received this many tokens of screen text and
    # screenshots from DeskPilot, so a stuck loop can't burn tokens unseen. Resume from the panel to allow
    # another budget's worth. 0 = no limit.
    "token_budget_per_task": 100000,
    # If the agent hasn't looked at the screen (snapshot, find, screenshot) or acted in the last look_fresh_seconds,
    # or you paused / took over since, its next act() does not run: it gets the current screen back and must re-send
    # steps that fit it. Stops it acting on stale assumptions.
    "look_before_acting": True,
    "look_fresh_seconds": 60,
    # Keep a step log with a small picture of the screen after each step (private windows blacked out), viewable
    # from the panel ("What did it do?") or with `deskpilot timeline`. Deleted after timeline_keep_days.
    "timeline": True,
    "timeline_keep_days": 7,
    # Keep the step log, its pictures and the details in audit.jsonl (window titles, field names, task summaries)
    # for timeline_keep_days (default true). false: a session's steps and pictures are deleted when the agent calls
    # done(), leftovers after a day at most, and audit.jsonl keeps only which kinds of actions you allowed or denied.
    # What went wrong is always kept, without screen content, in issues.jsonl (to improve DeskPilot).
    "keep_history": True,
    # One DeskPilot serves every AI session. A session keeps it until done(), or until it has been quiet this long;
    # meanwhile other sessions get BUSY.
    "owner_idle_seconds": 120,
    # Windows blocks clicks and typing from normal programs into programs that run as administrator (installers,
    # Task Manager, regedit, hardware tools). Admin mode starts a small DeskPilot helper with a UAC prompt so the
    # agent can use those windows too. ask = the agent may ask (you confirm, then approve UAC) and it ends at
    # done() (or after admin_idle_minutes of silence); always = UAC once at the first call, on for the whole session; off = never.
    "admin_mode": "ask",
    # In "ask" mode, admin mode also ends when the agent has made no call for this many minutes (0 = only at done()).
    "admin_idle_minutes": 5,
    # Your own extra click words that need your OK (e.g. "rollout" to be asked before app releases).
    "ask_click_words_extra": [],
}


def load_policy() -> dict:
    HOME.mkdir(parents=True, exist_ok=True)
    if not POLICY_FILE.exists():
        POLICY_FILE.write_text(
            "# DeskPilot permission rules. Edit and restart the agent to apply.\n"
            + yaml.safe_dump(DEFAULT_POLICY, sort_keys=False)
        )
        return dict(DEFAULT_POLICY)
    try:
        user = yaml.safe_load(POLICY_FILE.read_text()) or {}
    except Exception:
        user = {}
    return {**DEFAULT_POLICY, **user}


def _word_re(words: list[str]) -> re.Pattern | None:
    words = [w for w in words if w]
    if not words:
        return None
    return re.compile(r"(?<![a-z])(" + "|".join(re.escape(w.lower()) for w in words) + r")(?![a-z])", re.I)


@dataclass
class Decision:
    level: str          # allow | ask | deny
    reason: str = ""
    key: str = ""       # identity used for "allow for session"


@dataclass
class Policy:
    rules: dict = field(default_factory=load_policy)

    def __post_init__(self):
        self._ask_click = _word_re(self.rules["ask_click_words"] + self.rules.get("ask_click_words_extra", []))
        self._deny_click = _word_re(self.rules["deny_click_words"])
        self._ask_keys = {normalize_combo(k) for k in self.rules["ask_keys"]}
        self._ask_launch = {a.lower() for a in self.rules["ask_launch"]}
        self._terms = _word_re(self.rules.get("accept_terms_words", []))
        self._terms_mode = str(self.rules.get("accept_terms", "ask")).strip().lower()

    def check(self, a: dict, strict: bool = False) -> Decision:
        """a = {kind, name?, role?, combo?, password?, editable?, app?, window?}."""
        kind = a.get("kind")
        name = (a.get("name") or "").strip()
        if kind in ("click", "dblclick", "rclick", "drag") and name:
            if self._deny_click and self._deny_click.search(name):
                return Decision("deny", f"'{name}' is on your deny list")
            # Clicking into a text box only focuses it (X's composer is literally named "Post text").
            text_box = a.get("role") in ("edit", "doc", "document", "combo", "textbox", "searchbox")
            # Ticking a box, moving a slider or opening a group/tab never sends or deletes anything by itself
            # ("Who can post" slider, "Actions available for this post" group).
            passive = a.get("role") in _PASSIVE_ROLES
            # A very long link is a content card (a notification "u/x replied to your post in r/y …"), not a
            # Post / Delete / Send button.
            card = a.get("role") == "link" and len(name) > 80
            m = not (text_box or passive or card) and self._ask_click and self._ask_click.search(name)
            if m:
                return Decision("ask", f"click '{name}' ({m.group(1)})", f"click:{name.lower()}")
            # "I agree", "Accept all cookies", the "I agree to the Terms" checkbox: one grant covers every agreement.
            # "Allow all" (app permissions), "Accept invitation": not clearly an agreement, so asked every time.
            if not (text_box or card) and self._terms and self._terms.search(name):
                if self._terms_mode == "deny":
                    return Decision("deny", f"accepting terms is turned off (accept_terms: deny): '{name}'")
                if not _is_agreement(name):
                    return Decision("ask", f"click '{name}' (may grant access or accept a request; asked every time)")
                if self._terms_mode != "allow":
                    return Decision("ask", f"accept terms / an agreement: click '{name}'", "terms")
        if kind == "key":
            combo = normalize_combo(a.get("combo", ""))
            if combo in self._ask_keys:
                if combo == "delete" and a.get("editable"):
                    pass  # Delete inside a text box is just editing
                else:
                    target = f" on '{name}'" if name else ""
                    return Decision("ask", f"press {combo}{target}", f"key:{combo}")
        if kind == "type" and a.get("password") and self.rules["ask_password_typing"]:
            return Decision("ask", "type into a password field", "type:password")
        if kind == "launch":
            app = (a.get("app") or "").lower()
            base = re.split(r"[\\/]", app)[-1].removesuffix(".exe")
            if base in self._ask_launch:
                return Decision("ask", f"launch {app}", f"launch:{base}")
        if kind == "close" and self.rules["ask_close_window"]:
            return Decision("ask", f"close window '{a.get('window', '')}'", f"close:{a.get('window', '')}")
        if kind == "admin":
            return Decision("ask", "turn on admin mode (let the AI use windows that run as administrator)", "admin")
        if kind == "screen" and self.rules["ask_switch_screen"]:
            return Decision("ask", f"switch control to {a.get('name')}", "screen")
        if strict and kind not in ("read",):
            return Decision("ask", a.get("summary") or f"{kind} {name}".strip(), "")
        return Decision("allow")


_AGREEMENT = re.compile(r"\b(terms|conditions|licen[cs]e|eula|agreement|privacy|cookies?|policy|policies|tos)\b", re.I)
_PLAIN_AGREE = re.compile(r"(yes,? )?(i (agree|accept)|agree|accept all)( (and|&) (continue|proceed|close))?[.!]?", re.I)
_NOT_AGREEMENT = re.compile(r"\b(invit\w*|requests?|permissions?|access|calls?|offers?|payments?|transfers?|orders?|"
                            r"quotes?|connections?|devices?|control|sharing)\b", re.I)


def _is_agreement(name: str) -> bool:
    """Is this button clearly about terms, a license, privacy or cookies (and not an invitation, payment or
    permission that also says "accept")?"""
    return not _NOT_AGREEMENT.search(name) and bool(_AGREEMENT.search(name) or _PLAIN_AGREE.fullmatch(name.strip()))


_PASSIVE_ROLES = {"checkbox", "radio", "slider", "group", "tab", "tabs", "heading", "text", "row", "treeitem",
                  "list", "pane", "image", "spinner", "headeritem"}

_ALIASES = {"control": "ctrl", "del": "delete", "escape": "esc", "return": "enter", "windows": "win",
            "cmd": "win", "super": "win", "option": "alt"}
_MODS = ["ctrl", "shift", "alt", "win"]


def normalize_combo(combo: str) -> str:
    parts = [_ALIASES.get(p.strip().lower(), p.strip().lower()) for p in combo.replace(" ", "").split("+") if p]
    mods = [m for m in _MODS if m in parts]
    rest = [p for p in parts if p not in _MODS]
    return "+".join(mods + rest)


class Gate:
    """Applies a Policy, shows the confirm dialog when needed, remembers session grants, logs everything."""

    def __init__(self, policy: Policy | None = None, confirm=None):
        self.policy = policy or Policy()
        self.session_grants: set[str] = set()
        self._confirm = confirm or self._dialog
        self.who = ""  # the AI session asking, shown in the dialog ("claude in niawuexpo")

    def _dialog(self, title: str, detail: str) -> str:
        timeout = int(self.policy.rules.get("confirm_timeout_seconds", 180))
        try:
            out = subprocess.run([sys.executable, "-m", "deskpilot.confirm", title, detail, str(timeout),
                                  self.who],
                                 capture_output=True, text=True, timeout=timeout + 15,
                                 creationflags=0x08000000)
            return out.stdout.strip() or "deny"
        except Exception:
            return "deny"

    def require(self, a: dict, strict: bool = False, detail: str = "") -> tuple[bool, str]:
        d = self.policy.check(a, strict)
        if d.level == "allow":
            return True, ""
        if d.level == "deny":
            audit({"event": "denied_by_rule", **a, "reason": d.reason})
            return False, f"DENIED by rule: {d.reason}"
        if d.key and d.key in self.session_grants:
            return True, ""
        ans = self._confirm(d.reason[:1].upper() + d.reason[1:], detail)
        audit({"event": "asked", **a, "reason": d.reason, "answer": ans})
        if ans == "session" and d.key:
            self.session_grants.add(d.key)
        if ans in ("once", "session"):
            return True, ""
        return False, f"USER DENIED: {d.reason}. Do not retry; ask the user what to do instead."


# Set from keep_history. Off: the audit log keeps only these fields (no titles, names, URLs or summaries).
AUDIT_DETAIL = True
AUDIT_PLAIN = {"event", "kind", "role", "answer", "allowed", "op", "mode", "on", "processes", "combo", "editable",
               "reused", "monitor", "remember"}


def audit(entry: dict) -> None:
    try:
        HOME.mkdir(parents=True, exist_ok=True)
        keep = (lambda k: k != "password") if AUDIT_DETAIL else (lambda k: k in AUDIT_PLAIN)
        entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), **{k: v for k, v in entry.items() if keep(k)}}
        with AUDIT_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass
