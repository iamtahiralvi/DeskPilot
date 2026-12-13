"""`deskpilot wipe`: stop every DeskPilot server and delete what DeskPilot kept about your screen.

Default: the step log and its pictures (timeline), and the audit log. Your settings (policy.yaml) always stay.
--all also deletes the issues log, saved routines, the remembered screen choice and the agent browser's profile
(its logins and cookies). Files are deleted directly, not moved to the Recycle Bin.
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

from .config import AUDIT_FILE, HOME, SESSION_FILE


def _targets(everything: bool) -> list[tuple[str, Path]]:
    from . import issues, routines, timeline
    from .browser import PROFILE_DIR

    out = [("step log and screenshots (timeline)", timeline.DIR),
           ("audit log (actions, approvals, window titles)", AUDIT_FILE),
           ("screen lock", HOME / "screen.lock"),
           ("background server log", HOME / "daemon.log")]
    if everything:
        out += [("issues log (errors, no screen content)", issues.FILE),
                ("saved routines", routines.DIR),
                ("remembered screen choice", SESSION_FILE),
                ("background server key (a new one is made on next start)", HOME / "daemon.key"),
                ("agent browser profile (its logins and cookies)", PROFILE_DIR)]
    return out


def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else 0


def stop_all(include_browser: bool = False) -> int:
    """End every DeskPilot server and helper window (and, with include_browser, the agent's own browser)."""
    import psutil

    from .browser import PROFILE_DIR
    from .killswitch import is_deskpilot, release_input

    me = {os.getpid()} | {p.pid for p in psutil.Process().parents()}
    prof = str(PROFILE_DIR).lower()
    found = []
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            cmd = p.info["cmdline"] or []
            ours = is_deskpilot(p.info["name"] or "", cmd)
            browser = include_browser and any(prof in c.lower() for c in cmd)
            if p.pid not in me and (ours or browser):
                found.append(p)
        except psutil.Error:
            pass
    for p in found:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(found, timeout=5)
    release_input()
    return len(found)


def _delete(p: Path) -> bool:
    for _ in range(5):  # files can stay locked for a moment after their process ended
        try:
            if p.is_dir():
                shutil.rmtree(p)
            elif p.exists():
                p.unlink()
            return True
        except OSError:
            time.sleep(0.5)
    return False


def run(argv: list[str]) -> int:
    everything = "--all" in argv
    yes = "--yes" in argv or "-y" in argv
    targets = [(what, p) for what, p in _targets(everything) if p.exists()]
    print("DeskPilot wipe: stops every DeskPilot server (connected AI sessions lose DeskPilot until you reconnect")
    print("it with /mcp) and deletes:")
    for what, p in targets:
        print(f"  - {what}: {p} ({_size(p) / 1e6:.1f} MB)")
    if not targets:
        print("  (nothing stored)")
    print(f"Kept: your settings ({HOME / 'policy.yaml'})"
          + ("" if everything else ", the issues log, routines and agent browser logins (use --all for those)"))
    if not yes:
        if not sys.stdin or not sys.stdin.isatty():
            print("Not run: add --yes to confirm.")
            return 2
        try:
            answer = input("Type y and Enter to go ahead: ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Cancelled. Nothing was stopped or deleted.")
            return 1
    n = stop_all(include_browser=everything)
    print(f"Stopped {n} DeskPilot process(es).")
    failed = [str(p) for _, p in targets if not _delete(p)]
    if failed:
        print("Could not delete (still in use? close it and run again):")
        for f in failed:
            print("  - " + f)
        return 1
    print(f"Deleted {len(targets)} item(s). Done.")
    return 0
