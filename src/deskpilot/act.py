"""Real mouse + keyboard input through SendInput, with smooth visible movement."""
from __future__ import annotations

import ctypes
import math
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
MOUSE_FLAGS = {
    "left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040),
}
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


# Set while the admin helper runs (elevation.py): input then goes through it so it also reaches admin windows.
remote_sender = None
remote_cursor = None


class CursorBlocked(Exception):
    """Windows refused to move the pointer: while a window that runs as administrator is in front, a normal
    program can't move the mouse at all (UIPI), not even over other windows."""


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetTickCount.restype = wintypes.DWORD


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


_ours = 0  # GetTickCount() right after the agent's own last input (any input after it is the human's)
OWN_INPUT_MS = 250  # our injected events can reach Windows' "last input" clock a little after we send them


def _tick() -> int:
    return int(kernel32.GetTickCount())


def _note_ours() -> None:
    global _ours
    _ours = _tick()


def last_input_tick() -> int:
    """When Windows last saw keyboard or mouse input (ours or the human's), in GetTickCount() milliseconds."""
    li = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    return int(li.dwTime) if user32.GetLastInputInfo(ctypes.byref(li)) else _tick()


def ms_since_input() -> int:
    return (_tick() - last_input_tick()) & 0xFFFFFFFF


def input_since_ours(margin: int = OWN_INPUT_MS) -> bool:
    """True when Windows saw input (mouse, keys, wheel) after the agent's own last input: that was the human."""
    d = (last_input_tick() - _ours) & 0xFFFFFFFF
    return margin < d < 0x80000000  # 32-bit clock: d >= 2^31 means that input came before ours


def set_cursor(x: int, y: int) -> None:
    rc = remote_cursor
    if rc is not None:
        try:
            rc(x, y)
            _note_ours()
            return
        except Exception:
            pass  # helper gone: try it ourselves
    if not user32.SetCursorPos(x, y):
        raise CursorBlocked(f"Windows refused to move the mouse pointer to ({x},{y})")
    _note_ours()


def _send_local(*inputs: INPUT) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _send(*inputs: INPUT) -> None:
    sender = remote_sender
    if sender is not None:
        items = [(i.type, i.u.mi.dwFlags, i.u.mi.mouseData) if i.type == INPUT_MOUSE
                 else (i.type, i.u.ki.wVk, i.u.ki.wScan, i.u.ki.dwFlags) for i in inputs]
        try:
            sender(items)
            _note_ours()
            return
        except Exception:
            pass  # helper gone: fall back to sending it ourselves (works everywhere except admin windows)
    _send_local(*inputs)
    _note_ours()


def _mouse(flags: int, data: int = 0) -> INPUT:
    i = INPUT(type=INPUT_MOUSE)
    i.u.mi = MOUSEINPUT(0, 0, ctypes.c_ulong(data & 0xFFFFFFFF).value, flags, 0, 0)
    return i


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


class UserInterrupted(Exception):
    """The human moved the mouse while the agent was using it. `retry` = the step had no effect yet."""

    def __init__(self, msg: str = "the user moved the mouse", retry: bool = True):
        super().__init__(msg)
        self.retry = retry


class UserBusy(Exception):
    """The human kept using the mouse for longer than the agent is willing to wait."""


def buttons_down() -> bool:
    return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (0x01, 0x02, 0x04))  # left, right, middle


MODIFIERS = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "rwin": 0x5C}


def modifiers_down(ignore: set[int] = frozenset()) -> list[str]:
    """Modifier keys held down right now (not counting the ones in `ignore`, e.g. held by the agent itself).
    A held Ctrl turns the agent's wheel into zoom and its clicks into ctrl+clicks; Shift and Alt change keys."""
    return [name for name, vk in MODIFIERS.items() if vk not in ignore and user32.GetAsyncKeyState(vk) & 0x8000]


def cursor_pos() -> tuple[int, int]:
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


class Input:
    def __init__(self, on_move=None, on_event=None, speed: float = 1.0):
        self.on_move = on_move or (lambda x, y: None)
        self.on_event = on_event or (lambda kind, **kw: None)
        self.speed = speed
        self.grace_until = 0.0  # ignore human mouse motion until then (e.g. just after they answered a dialog)
        self.expect: tuple[int, int] | None = None  # where the agent last left the cursor (None = not tracking)
        self.held: set[int] = set()  # keys the agent pressed with key_down and has not released yet

    def mark(self) -> None:
        """Start watching for the human's input from now on (input before this moment doesn't count)."""
        _note_ours()

    def user_active(self) -> list[str]:
        """What the human did since the agent's last input: [] when nothing. Mouse moved away, any key or click or
        wheel (Windows' last-input clock moved after ours), or a modifier key still held down."""
        if time.time() < self.grace_until:
            self.mark()
            return []
        out = []
        if self.user_moved():
            out.append("moved the mouse")
        elif input_since_ours():
            out.append("used the mouse or keyboard")
        mods = modifiers_down(self.held)
        if mods:
            out.append("is holding " + "+".join(mods))
        return out

    def release_held(self) -> list[str]:
        """Let go of keys the agent left held down (a stuck Ctrl turns every later scroll into a zoom)."""
        names = [next((k for k, v in VK.items() if v == vk), f"0x{vk:02X}") for vk in sorted(self.held)]
        for vk in list(self.held):
            _send(_key(vk, 0, _ext(vk) | KEYEVENTF_KEYUP))
        self.held.clear()
        return names

    def grace(self, seconds: float = 1.2) -> None:
        self.grace_until = time.time() + seconds

    # ---------- the human's mouse ----------
    def user_moved(self) -> bool:
        """True when the human moved the cursor away from where the agent left it."""
        if self.expect is None or time.time() < self.grace_until:
            return False
        cx, cy = cursor_pos()
        return math.hypot(cx - self.expect[0], cy - self.expect[1]) > 30

    def wait_for_user(self, idle: float = 1.5, timeout: float = 60.0, check=None) -> float:
        """Wait until the human lets go of the mouse: no movement and no button held for `idle` seconds.
        `check()` runs every tick (raise from it to abort, e.g. when the user pauses). Returns seconds waited;
        raises UserBusy after `timeout`."""
        start = time.time()
        while True:
            time.sleep(0.1)
            if check:
                check()
            now = time.time()
            # Busy while Windows saw any input lately (mouse, keys, wheel), or a button or modifier is held.
            if ms_since_input() >= idle * 1000 and not buttons_down() and not modifiers_down(self.held):
                self.expect = None
                self.mark()
                return now - start
            if now - start > timeout:
                raise UserBusy(f"the user has been using the mouse for {int(timeout)}s")

    # ---------- mouse ----------
    def move(self, x: int, y: int) -> None:
        if self.user_moved():
            raise UserInterrupted("the user moved the mouse")
        sx, sy = cursor_pos()
        dist = math.hypot(x - sx, y - sy)
        steps = max(1, min(40, int(dist / 25)))
        duration = min(0.45, 0.08 + dist / 4000) / max(self.speed, 0.1)
        last = (sx, sy)
        for i in range(1, steps + 1):
            cx, cy = cursor_pos()
            if math.hypot(cx - last[0], cy - last[1]) > 30 and time.time() > self.grace_until:
                raise UserInterrupted("the user moved the mouse")
            t = i / steps
            e = 1 - (1 - t) ** 3  # ease-out
            nx, ny = round(sx + (x - sx) * e), round(sy + (y - sy) * e)
            set_cursor(nx, ny)
            self.on_move(nx, ny)
            last = (nx, ny)
            time.sleep(duration / steps)
        self.expect = last

    def click(self, x: int, y: int, button: str = "left", count: int = 1) -> None:
        self.move(x, y)
        down, up = MOUSE_FLAGS[button]
        self.on_event("click", x=x, y=y, button=button)
        for _ in range(count):
            _send(_mouse(down), _mouse(up))
            time.sleep(0.05)

    def mouse_down(self, x: int, y: int, button: str = "left") -> None:
        self.move(x, y)
        _send(_mouse(MOUSE_FLAGS[button][0]))

    def mouse_up(self, x: int, y: int, button: str = "left") -> None:
        self.move(x, y)
        _send(_mouse(MOUSE_FLAGS[button][1]))

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str = "left") -> None:
        self.move(x1, y1)
        _send(_mouse(MOUSE_FLAGS[button][0]))
        time.sleep(0.12)
        # small nudge so apps register a drag start
        set_cursor(x1 + 6, y1 + 6)
        self.expect = (x1 + 6, y1 + 6)
        time.sleep(0.08)
        try:
            self.move(x2, y2)
            time.sleep(0.12)
        except UserInterrupted:
            raise UserInterrupted("the user moved the mouse in the middle of a drag, so it was dropped early",
                                  retry=False)
        finally:
            _send(_mouse(MOUSE_FLAGS[button][1]))
        self.on_event("click", x=x2, y=y2, button=button)

    def scroll(self, x: int, y: int, dy: int = 0, dx: int = 0) -> None:
        """dy>0 scrolls down (in 'notches'), dx>0 scrolls right."""
        self.move(x, y)
        for _ in range(abs(dy)):
            _send(_mouse(MOUSEEVENTF_WHEEL, -120 if dy > 0 else 120))
            time.sleep(0.03)
        for _ in range(abs(dx)):
            _send(_mouse(MOUSEEVENTF_HWHEEL, 120 if dx > 0 else -120))
            time.sleep(0.03)

    # ---------- keyboard ----------
    def type_text(self, text: str, delay: float = 0.012) -> None:
        """Types like a fast human. Key down and key up go as separate events with a short gap: sending them
        together at 4 ms/char made apps such as the Win11 Notepad drop characters."""
        self.on_event("label", text=f"typing: {text[:30]}{'...' if len(text) > 30 else ''}")
        time.sleep(0.06)  # let focus settle after a click / launch before the first key
        for ch in text:
            if ch == "\n":
                self.tap("enter")
                continue
            if ch == "\t":
                self.tap("tab")
                continue
            data = ch.encode("utf-16-le")
            units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
            downs = [_key(0, u, KEYEVENTF_UNICODE) for u in units]
            ups = [_key(0, u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP) for u in units]
            _send(*downs)
            time.sleep(0.002)
            _send(*ups)
            time.sleep(delay)

    def press(self, combo: str) -> None:
        """'ctrl+shift+s', 'enter', 'win+e', 'f5'."""
        keys = [vk_for(k) for k in combo.replace(" ", "").split("+") if k]
        self.on_event("label", text=combo)
        _send(*[_key(vk, 0, _ext(vk)) for vk in keys])
        time.sleep(0.02)
        _send(*[_key(vk, 0, _ext(vk) | KEYEVENTF_KEYUP) for vk in reversed(keys)])
        time.sleep(0.03)

    def tap(self, key: str) -> None:
        self.press(key)

    def key_down(self, key: str) -> None:
        vk = vk_for(key)
        _send(_key(vk, 0, _ext(vk)))
        self.held.add(vk)

    def key_up(self, key: str) -> None:
        vk = vk_for(key)
        _send(_key(vk, 0, _ext(vk) | KEYEVENTF_KEYUP))
        self.held.discard(vk)


_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x6F, 0xA3, 0xA5}


def _ext(vk: int) -> int:
    return KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0


VK = {
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "windows": 0x5B, "cmd": 0x5B,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "capslock": 0x14, "printscreen": 0x2C, "apps": 0x5D, "menu": 0x5D,
    "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD, "playpause": 0xB3,
    "plus": 0xBB, "minus": 0xBD, "comma": 0xBC, "period": 0xBE,
    # US layout names for the punctuation keys (other layouts: use the character itself, e.g. "ctrl+\\")
    "slash": 0xBF, "backslash": 0xDC, "semicolon": 0xBA, "quote": 0xDE, "backquote": 0xC0, "grave": 0xC0,
    "bracketleft": 0xDB, "bracketright": 0xDD, "equals": 0xBB,
}
for _i in range(1, 25):
    VK[f"f{_i}"] = 0x6F + _i


def vk_for(key: str) -> int:
    k = key.lower()
    if k in VK:
        return VK[k]
    if len(k) == 1:
        r = user32.VkKeyScanW(ord(k))
        if r != -1:
            return r & 0xFF
    raise ValueError(f"unknown key '{key}'. Use a key name (enter, tab, escape, backspace, delete, up, f5, plus, slash, backslash...) or the single character")
