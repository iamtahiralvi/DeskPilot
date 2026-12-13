"""Secret box: the user types or pastes an API key, token or password, and DeskPilot puts it into the field.

`python -m deskpilot.secretbox <what> <where> [timeout] [who]` prints the value (or nothing when cancelled) on stdout,
which only the DeskPilot server reads. The AI never sees the value: it only learns that a secret was entered.
"""
from __future__ import annotations

import sys

from . import theme as T


def ask(what: str, where: str = "", timeout: int = 300, who: str = "") -> str:
    import customtkinter as ctk

    value = ""
    root = T.window(ctk, "DeskPilot - secret")

    def done(v: str):
        nonlocal value
        value = v
        root.destroy()

    pad = ctk.CTkFrame(root, fg_color="transparent")
    pad.pack(padx=28, pady=24)
    ctk.CTkLabel(pad, text=(who.upper() if who else "CLAUDE") + " NEEDS A SECRET FROM YOU", text_color=T.FAINT, font=T.font(9, "bold"),
                 anchor="w").pack(fill="x")
    ctk.CTkLabel(pad, text=what, text_color=T.FG, font=T.font(17, "bold"), anchor="w", justify="left",
                 wraplength=440).pack(fill="x")
    ctk.CTkLabel(pad, text=("Paste it here. DeskPilot puts it into " + (where or "the field") + " for you. "
                            "Claude never sees it, and it is not saved anywhere."),
                 text_color=T.MUTED, font=T.font(11), anchor="w", justify="left", wraplength=440).pack(
        fill="x", pady=(8, 14))

    entry = ctk.CTkEntry(pad, width=440, height=38, show="•", fg_color=T.CARD, border_color=T.BORDER,
                         text_color=T.FG, font=T.font(13, family=T.MONO), corner_radius=10)
    entry.pack(fill="x")
    shown = ctk.BooleanVar(value=False)
    ctk.CTkCheckBox(pad, text="Show", variable=shown, font=T.font(11), text_color=T.MUTED,
                    command=lambda: entry.configure(show="" if shown.get() else "•")).pack(anchor="w", pady=(8, 0))

    left = ctk.CTkLabel(pad, text="", text_color=T.FAINT, font=T.font(10), anchor="w")
    left.pack(fill="x", pady=(14, 0))
    row = ctk.CTkFrame(pad, fg_color="transparent")
    row.pack(fill="x", pady=(10, 0))
    T.button(ctk, row, "Cancel", lambda: done(""), kind="danger", width=96).pack(side="left")
    T.button(ctk, row, "Put it in", lambda: done(entry.get()), width=120).pack(side="right")
    root.bind("<Return>", lambda _e: done(entry.get()))
    root.bind("<Escape>", lambda _e: done(""))
    root.protocol("WM_DELETE_WINDOW", lambda: done(""))

    remaining = [max(1, timeout) + 1]

    def tick():
        remaining[0] -= 1
        if remaining[0] <= 0:
            done("")
            return
        left.configure(text=f"Cancelled automatically in {remaining[0]}s  ·  Enter = put it in  ·  Esc = cancel")
        root.after(1000, tick)

    T.center(root)
    tick()
    entry.focus_set()
    root.bell()
    root.mainloop()
    return value


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "A secret"
    where = sys.argv[2] if len(sys.argv) > 2 else ""
    to = int(sys.argv[3]) if len(sys.argv) > 3 else 300
    who = sys.argv[4] if len(sys.argv) > 4 else ""
    out = ask(what, where, to, who).strip()
    sys.stdout.buffer.write(out.encode("utf-8"))
