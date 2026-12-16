"""The real macOS desktop: screen, windows, Accessibility, mouse and keyboard.

Coordinates are pixels of the main display's backing scale (points x scale), the
same kind of pixels the screenshots have, so the model clicks where it looks.
macOS's own APIs work in points; this module converts at the edges.

Needs two permissions (System Settings > Privacy & Security), granted to the
app that runs Updraft (Terminal, iTerm, or the Python binary):
  Accessibility     - to press keys and click, and to read buttons and fields
  Screen Recording  - to see the screen and the names of windows
`updraft doctor` checks both and opens the right settings page.

Every event Updraft posts is tagged (kCGEventSourceUserData = UPDRAFT_TAG), so
the hotkey tap and the orb can tell them from the user's own input.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path

from PIL import Image

from ..actions import Action, parse_chord
from .base import Element, Monitor, WindowInfo

import AppKit  # noqa: E402  (pyobjc-framework-Cocoa)
import Quartz  # noqa: E402  (pyobjc-framework-Quartz)
from ApplicationServices import (  # noqa: E402  (pyobjc-framework-ApplicationServices)
    AXIsProcessTrusted,
    AXIsProcessTrustedWithOptions,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementCreateSystemWide,
    AXUIElementGetPid,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXValueGetValue,
    kAXErrorSuccess,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)

UPDRAFT_TAG = 0x5C1D

# ---------------------------------------------------------------- scale
_scale_cache: float | None = None


def scale() -> float:
    """Pixels per point of the main display (2.0 on Retina)."""
    global _scale_cache
    if _scale_cache is None:
        s = AppKit.NSScreen.mainScreen()
        _scale_cache = float(s.backingScaleFactor()) if s is not None else 1.0
    return _scale_cache


def _px(v: float) -> int:
    return int(round(v * scale()))


def _pt(v: float) -> float:
    return v / scale()


def cursor_px() -> tuple[int, int]:
    p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return _px(p.x), _px(p.y)


# ---------------------------------------------------------------- permissions
def accessibility_ok(prompt: bool = False) -> bool:
    if prompt:
        return bool(AXIsProcessTrustedWithOptions({"AXTrustedCheckOptionPrompt": True}))
    return bool(AXIsProcessTrusted())


def screen_recording_ok(prompt: bool = False) -> bool:
    try:
        if prompt:
            return bool(Quartz.CGRequestScreenCaptureAccess())
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except AttributeError:  # macOS < 10.15 has no such permission
        return True


def open_privacy_pane(which: str) -> None:
    """which: Accessibility | ScreenCapture | Microphone"""
    subprocess.Popen(["open", f"x-apple.systempreferences:com.apple.preference.security?Privacy_{which}"])


# ---------------------------------------------------------------- windows
def _cg_windows() -> list[dict]:
    """On-screen, normal-level windows, front to back."""
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    out = []
    for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        if int(w.get(Quartz.kCGWindowLayer, 0)) != 0:
            continue  # menu bar, Dock, overlays (our orb included)
        b = w.get(Quartz.kCGWindowBounds) or {}
        if float(b.get("Width", 0)) < 40 or float(b.get("Height", 0)) < 40:
            continue
        out.append(w)
    return out


def _info(w: dict) -> WindowInfo:
    b = w.get(Quartz.kCGWindowBounds) or {}
    x, y, ww, hh = (float(b.get(k, 0)) for k in ("X", "Y", "Width", "Height"))
    owner = str(w.get(Quartz.kCGWindowOwnerName) or "")
    title = str(w.get(Quartz.kCGWindowName) or "") or owner  # titles need Screen Recording
    return WindowInfo(id=f"w{int(w[Quartz.kCGWindowNumber]):x}", title=title, process=owner,
                      rect=(_px(x), _px(y), _px(x + ww), _px(y + hh)))


def _pid_of(window_id: str) -> int | None:
    num = int(window_id.lstrip("w"), 16)
    for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID) or []:
        if int(w[Quartz.kCGWindowNumber]) == num:
            return int(w[Quartz.kCGWindowOwnerPID])
    return None


def front_pid() -> int | None:
    """The app in front. Asked through Accessibility: NSWorkspace's frontmostApplication only
    updates in a process whose Cocoa loop is running, and goes stale in a worker thread."""
    app = _ax(AXUIElementCreateSystemWide(), "AXFocusedApplication")
    if app is not None:
        err, pid = AXUIElementGetPid(app, None)
        if err == kAXErrorSuccess and pid:
            return int(pid)
    wins = _cg_windows()
    if wins:
        return int(wins[0][Quartz.kCGWindowOwnerPID])
    a = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    return int(a.processIdentifier()) if a is not None else None


def own_window_at(x: int, y: int) -> bool:
    """Is the point (pixels) on one of Updraft's own windows (the orb, its bubble or menu)?"""
    px, py = _pt(x), _pt(y)
    opts = Quartz.kCGWindowListOptionOnScreenOnly
    for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        b = w.get(Quartz.kCGWindowBounds) or {}
        if b.get("X", 0) <= px <= b.get("X", 0) + b.get("Width", 0) and b.get("Y", 0) <= py <= b.get("Y", 0) + b.get("Height", 0):
            return int(w.get(Quartz.kCGWindowOwnerPID, -1)) == os.getpid()
    return False


# ---------------------------------------------------------------- Accessibility
def _ax(el, attr):
    err, val = AXUIElementCopyAttributeValue(el, attr, None)
    return val if err == kAXErrorSuccess else None


def _ax_rect(el) -> tuple[int, int, int, int] | None:
    pos, size = _ax(el, "AXPosition"), _ax(el, "AXSize")
    if pos is None or size is None:
        return None
    ok1, p = AXValueGetValue(pos, kAXValueCGPointType, None)
    ok2, s = AXValueGetValue(size, kAXValueCGSizeType, None)
    if not (ok1 and ok2):
        return None
    return _px(p.x), _px(p.y), _px(p.x + s.width), _px(p.y + s.height)


AX_ROLES = {
    "AXButton": "button", "AXPopUpButton": "combobox", "AXMenuButton": "button", "AXCheckBox": "checkbox",
    "AXRadioButton": "radio", "AXTextField": "edit", "AXTextArea": "edit", "AXSearchField": "edit",
    "AXComboBox": "combobox", "AXLink": "link", "AXMenuItem": "menuitem", "AXMenuBarItem": "menuitem",
    "AXTab": "tab", "AXRadioGroup": "tab", "AXRow": "listitem", "AXCell": "listitem", "AXOutlineRow": "treeitem",
    "AXSlider": "slider", "AXIncrementor": "spinner", "AXStaticText": "text", "AXImage": "image",
    "AXDisclosureTriangle": "button", "AXColorWell": "button", "AXDockItem": "button",
}
ACTIONABLE = {"button", "combobox", "checkbox", "radio", "edit", "link", "menuitem", "tab", "listitem",
              "treeitem", "slider", "spinner"}


def _ax_window_for(pid: int, rect: tuple[int, int, int, int] | None):
    app = AXUIElementCreateApplication(pid)
    wins = _ax(app, "AXWindows") or []
    if rect is None:
        return (_ax(app, "AXFocusedWindow") or (wins[0] if wins else None)), app
    best, dist = None, 10**9
    for w in wins:
        r = _ax_rect(w)
        if r is None:
            continue
        d = sum(abs(a - b) for a, b in zip(r, rect))
        if d < dist:
            best, dist = w, d
    return best, app


# ---------------------------------------------------------------- keyboard
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "escape": 53, "esc": 53,
    "delete": 117, "del": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126, "plus": 24, "minus": 27, "capslock": 57,
    "volumeup": 72, "volumedown": 73, "volumemute": 74,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f11": 103, "f12": 111,
}
MOD_FLAGS = {
    "cmd": Quartz.kCGEventFlagMaskCommand, "command": Quartz.kCGEventFlagMaskCommand,
    "win": Quartz.kCGEventFlagMaskCommand, "meta": Quartz.kCGEventFlagMaskCommand,
    "super": Quartz.kCGEventFlagMaskCommand,
    "ctrl": Quartz.kCGEventFlagMaskCommand,  # Windows habit: ctrl+s, ctrl+c ... are cmd on a Mac
    "control": Quartz.kCGEventFlagMaskControl, "macctrl": Quartz.kCGEventFlagMaskControl,
    "alt": Quartz.kCGEventFlagMaskAlternate, "option": Quartz.kCGEventFlagMaskAlternate,
    "opt": Quartz.kCGEventFlagMaskAlternate,
    "shift": Quartz.kCGEventFlagMaskShift,
}
# Windows chords the model or the instant router may send, and what they mean on a Mac.
CHORD_MAP = {
    "alt+f4": "cmd+w", "ctrl+tab": "control+tab", "ctrl+shift+tab": "control+shift+tab",
    "alt+left": "cmd+[", "alt+right": "cmd+]", "win+d": "f11", "ctrl+y": "cmd+shift+z",
    "alt+tab": "cmd+tab", "ctrl+home": "cmd+up", "ctrl+end": "cmd+down",
}


def mac_chord(chord: str) -> tuple[int, int]:
    """'ctrl+s' -> (keycode of s, command flag). Raises KeyError for an unknown key."""
    c = chord.strip().lower().replace(" ", "")
    c = CHORD_MAP.get(c, c)
    mods, main = parse_chord(c)
    flags = 0
    for m in mods:
        flags |= MOD_FLAGS[m]
    return KEYCODES[main], flags


def _post(ev) -> None:
    Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGEventSourceUserData, UPDRAFT_TAG)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def _key_event(code: int, down: bool, flags: int = 0):
    ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
    if flags:
        Quartz.CGEventSetFlags(ev, flags)
    return ev


def _mouse(kind, x_pt: float, y_pt: float, button=Quartz.kCGMouseButtonLeft, clicks: int = 1):
    ev = Quartz.CGEventCreateMouseEvent(None, kind, (x_pt, y_pt), button)
    if clicks > 1:
        Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, clicks)
    _post(ev)


# ---------------------------------------------------------------- clipboard
def _paste_text(text: str) -> bool:
    """Type by pasting: fast, exact for Hebrew, and the user's clipboard comes back after."""
    pb = AppKit.NSPasteboard.generalPasteboard()
    types = pb.types() or []
    if types and AppKit.NSPasteboardTypeString not in types:
        return False  # an image or files: don't lose them; type key by key instead
    saved = pb.stringForType_(AppKit.NSPasteboardTypeString)
    pb.clearContents()
    pb.setString_forType_(text, AppKit.NSPasteboardTypeString)
    code, flags = mac_chord("cmd+v")
    _post(_key_event(code, True, flags))
    _post(_key_event(code, False, flags))
    time.sleep(0.25)
    pb.clearContents()
    if saved is not None:
        pb.setString_forType_(saved, AppKit.NSPasteboardTypeString)
    return True


# ---------------------------------------------------------------- desktop
class MacDesktop:
    name = "macos"
    real = True

    BROWSERS = ("safari", "google chrome", "microsoft edge", "firefox", "arc", "brave browser", "opera")

    def __init__(self) -> None:
        import mss  # noqa: F401  (fail early if missing)

        self._local = threading.local()

    def _sct(self):
        import mss

        if not hasattr(self._local, "sct"):
            self._local.sct = mss.mss()
        return self._local.sct

    # -- screen
    def monitors(self) -> list[Monitor]:
        err, ids, n = Quartz.CGGetActiveDisplayList(16, None, None)
        main = Quartz.CGMainDisplayID()
        out = []
        for i, d in enumerate(sorted(ids[:n], key=lambda d: d != main), start=1):
            b = Quartz.CGDisplayBounds(d)
            out.append(Monitor(i, _px(b.origin.x), _px(b.origin.y), _px(b.size.width), _px(b.size.height),
                               primary=(d == main)))
        return out

    def capture(self, left: int, top: int, width: int, height: int) -> Image.Image:
        region = {"left": int(_pt(left)), "top": int(_pt(top)), "width": max(1, int(round(_pt(width)))),
                  "height": max(1, int(round(_pt(height))))}
        shot = self._sct().grab(region)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        if img.size != (width, height):  # a display with another scale than the main one
            img = img.resize((width, height), Image.LANCZOS)
        return img

    def cursor(self) -> tuple[int, int]:
        return cursor_px()

    # -- windows
    def list_windows(self) -> list[WindowInfo]:
        return [_info(w) for w in _cg_windows()]

    def foreground(self) -> WindowInfo | None:
        pid = front_pid()
        if pid is None:
            return None
        for w in _cg_windows():
            if int(w[Quartz.kCGWindowOwnerPID]) == pid:
                return _info(w)
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        name = str(app.localizedName() or "") if app is not None else ""
        return WindowInfo(id=f"p{pid}", title=name, process=name)

    def window_at(self, x: int, y: int) -> WindowInfo | None:
        for w in _cg_windows():
            i = _info(w)
            l, t, r, b = i.rect
            if l <= x < r and t <= y < b:
                return i
        return None

    def focus(self, window_id: str) -> WindowInfo:
        if window_id.startswith("p"):
            pid, rect = int(window_id[1:]), None
        else:
            pid = _pid_of(window_id)
            if pid is None:
                raise RuntimeError(f"window {window_id} is gone")
            rect = next((i.rect for i in self.list_windows() if i.id == window_id), None)
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is None:
            raise RuntimeError(f"window {window_id} is gone")
        app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
        win, _ = _ax_window_for(pid, rect)
        if win is not None:
            AXUIElementPerformAction(win, "AXRaise")
            AXUIElementSetAttributeValue(win, "AXMain", True)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            fg = self.foreground()
            if fg and (fg.id == window_id or (window_id.startswith("p") and fg.process == str(app.localizedName()))):
                return fg
            time.sleep(0.05)
        fg = self.foreground()
        if fg is None:
            raise RuntimeError("could not bring the window to the front")
        return fg

    def focus_point(self) -> tuple[int, int] | None:
        """Where typing lands, for the agent cursor: the focused field, else the window's upper middle."""
        el = _ax(AXUIElementCreateSystemWide(), "AXFocusedUIElement")
        r = _ax_rect(el) if el is not None else None
        fg = self.foreground()
        if r and fg:
            l, t, rr, b = r
            wl, wt, wr, wb = fg.rect
            if (rr - l) < 0.95 * (wr - wl) and wl <= l <= wr and wt <= t <= wb:
                mid = (t + b) // 2
                return (min(l + 24, (l + rr) // 2), mid) if b - t < 60 else ((l + rr) // 2, mid)
        if fg:
            l, t, rr, b = fg.rect
            return (l + rr) // 2, t + (b - t) // 4
        return None

    # -- apps and websites
    _apps_cache: list | None = None

    def apps(self) -> list:
        if self._apps_cache is None:
            from ..apps import App

            found: dict[str, App] = {}
            roots = [Path("/Applications"), Path("/System/Applications"), Path("/System/Applications/Utilities"),
                     Path("/Applications/Utilities"), Path.home() / "Applications"]
            for root in roots:
                try:
                    for p in sorted(root.glob("*.app")):
                        found.setdefault(p.stem.lower(), App(p.stem, str(p)))
                except OSError:
                    continue
            MacDesktop._apps_cache = list(found.values())
        return self._apps_cache or []

    def _match_window(self, words: list[str], exclude: set[str]) -> WindowInfo | None:
        for w in self.list_windows():
            if w.id in exclude:
                continue
            hay = (w.title + " " + w.process).lower()
            if any(x in hay for x in words):
                return w
        return None

    def launch(self, name: str, app_id: str) -> WindowInfo | None:
        """Bring the app to the front if it is open, otherwise start it (`open -a`). Returns its window."""
        words = [x for x in re.split(r"[\s\-()]+", name.lower()) if len(x) >= 3] or [name.lower()]
        before = {w.id for w in self.list_windows()}
        subprocess.Popen(["open", "-a", app_id or name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            time.sleep(0.25)
            fg = self.foreground()
            if fg and any(x in (fg.process + " " + fg.title).lower() for x in words):
                return fg
            w = self._match_window(words, before)
            if w:
                try:
                    return self.focus(w.id)
                except RuntimeError:
                    return w
        return self.foreground()

    def open_url(self, url: str) -> WindowInfo | None:
        subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # the default browser
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            time.sleep(0.25)
            fg = self.foreground()
            if fg and fg.process.lower() in self.BROWSERS:
                return fg
        return self.foreground()

    # -- Accessibility
    def elements(self, window_id: str | None, max_elements: int):
        if window_id:
            pid = _pid_of(window_id) if not window_id.startswith("p") else int(window_id[1:])
            info = next((i for i in self.list_windows() if i.id == window_id), None)
        else:
            info = self.foreground()
            pid = front_pid()
        if pid is None:
            return info, []
        root, _ = _ax_window_for(pid, info.rect if info and not info.id.startswith("p") else None)
        if root is None:
            return info, []
        found: list[Element] = []
        deadline = time.monotonic() + 6.0
        wl, wt, wr, wb = info.rect if info else (0, 0, 10**7, 10**7)
        stack = [(root, 0)]
        while stack and len(found) < max_elements and time.monotonic() < deadline:
            el, depth = stack.pop()
            kids = _ax(el, "AXChildren") or []
            if depth < 25:
                stack.extend((k, depth + 1) for k in reversed(list(kids)))
            if depth == 0:
                continue
            role = AX_ROLES.get(str(_ax(el, "AXRole") or ""))
            if not role:
                continue
            sub = str(_ax(el, "AXSubrole") or "")
            name = str(_ax(el, "AXTitle") or _ax(el, "AXDescription") or "").strip()
            if role in ("text", "image"):
                name = name or str(_ax(el, "AXValue") or "").strip()
                if not name:
                    continue
            r = _ax_rect(el)
            if r is None or r[2] - r[0] <= 2 or r[3] - r[1] <= 2:
                continue
            if r[2] < wl or r[0] > wr or r[3] < wt or r[1] > wb:
                continue
            password = sub == "AXSecureTextField"
            value = ""
            if role in ("edit", "combobox") and not password:
                v = _ax(el, "AXValue")
                value = str(v)[:120] if v is not None else ""
                name = name or str(_ax(el, "AXPlaceholderValue") or "")
            enabled = _ax(el, "AXEnabled")
            found.append(Element(role, name[:100], r, value, enabled is not False, password, depth))
        return info, found

    def focused_is_password(self) -> bool:
        el = _ax(AXUIElementCreateSystemWide(), "AXFocusedUIElement")
        return el is not None and str(_ax(el, "AXSubrole") or "") == "AXSecureTextField"

    # -- input
    def apply(self, a: Action) -> None:
        t = a.type
        if t in ("mouse_move", "click", "double_click", "scroll", "drag"):
            x, y = _pt(a.sx), _pt(a.sy)
            _mouse(Quartz.kCGEventMouseMoved, x, y)
            time.sleep(0.04)
        if t == "click":
            kinds = {
                "left": (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft),
                "right": (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight),
                "middle": (Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp, Quartz.kCGMouseButtonCenter),
            }[a.button]
            _mouse(kinds[0], x, y, kinds[2])
            _mouse(kinds[1], x, y, kinds[2])
        elif t == "double_click":
            for n in (1, 2):
                _mouse(Quartz.kCGEventLeftMouseDown, x, y, clicks=n)
                _mouse(Quartz.kCGEventLeftMouseUp, x, y, clicks=n)
                time.sleep(0.05)
        elif t == "scroll":
            ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1, int(a.dy) * 3)
            _post(ev)
        elif t == "drag":
            _mouse(Quartz.kCGEventLeftMouseDown, x, y)
            steps = 18
            for i in range(1, steps + 1):
                _mouse(Quartz.kCGEventLeftMouseDragged, x + (_pt(a.sx2) - x) * i / steps, y + (_pt(a.sy2) - y) * i / steps)
                time.sleep(0.012)
            _mouse(Quartz.kCGEventLeftMouseUp, _pt(a.sx2), _pt(a.sy2))
        elif t == "type":
            self._type(a.text or "")
        elif t == "key":
            code, flags = mac_chord(a.key or "")
            _post(_key_event(code, True, flags))
            _post(_key_event(code, False, flags))
        elif t == "focus_window":
            self.focus(a.window or "")

    def _type(self, text: str) -> None:
        if len(text) >= 3 and _paste_text(text):
            return
        for ch in text:
            if ch in "\n\t":
                code = KEYCODES["enter" if ch == "\n" else "tab"]
                _post(_key_event(code, True))
                _post(_key_event(code, False))
            else:
                for down in (True, False):
                    ev = _key_event(0, down)
                    Quartz.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
                    _post(ev)
            time.sleep(0.015)


# ---------------------------------------------------------------- hotkeys
MIC_KEY_LABEL = "Option+Space"  # Ctrl+Space switches the keyboard language on a Mac


class HotkeyHook:
    """A session event tap for PHYSICAL input only (events Updraft posted carry its tag):
      Esc Esc (within 0.8 s)      -> on_stop
      Ctrl+Shift+Return           -> on_approve
      Option+Space                -> on_mic (live mode; swallowed)
      any other key or mouse click -> on_physical(kind, x, y)
    Needs Accessibility. Without it the tap cannot be created and `start` returns False."""

    def __init__(self, on_stop, on_approve, on_mic=None, on_physical=None,
                 on_mic_down=None, on_mic_up=None, hold=lambda: False) -> None:
        self.on_stop, self.on_approve, self.on_mic = on_stop, on_approve, on_mic
        self.on_physical = on_physical
        self.on_mic_down, self.on_mic_up, self.hold = on_mic_down, on_mic_up, hold
        self._last_esc = 0.0
        self._held = False
        self._tap = None
        self.ok = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="updraft-hotkeys")

    def start(self) -> bool:
        self.thread.start()
        self.ok.wait(2.0)
        return self._tap is not None

    def mic_down(self) -> None:
        if self.hold() and self.on_mic_down:
            if not self._held:
                self._held = True
                self.on_mic_down()
        elif self.on_mic:
            self.on_mic()

    def _callback(self, proxy, etype, ev, refcon):
        try:
            if etype in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                Quartz.CGEventTapEnable(self._tap, True)
                return ev
            if Quartz.CGEventGetIntegerValueField(ev, Quartz.kCGEventSourceUserData) == UPDRAFT_TAG:
                return ev  # ours
            flags = Quartz.CGEventGetFlags(ev)
            if etype in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown):
                if self.on_physical:
                    p = Quartz.CGEventGetLocation(ev)
                    self.on_physical("click", _px(p.x), _px(p.y))
                return ev
            code = Quartz.CGEventGetIntegerValueField(ev, Quartz.kCGKeyboardEventKeycode)
            if etype == Quartz.kCGEventKeyUp:
                if self._held and code == 49:
                    self._held = False
                    if self.on_mic_up:
                        self.on_mic_up()
                    return None
                return ev
            if etype == Quartz.kCGEventFlagsChanged:
                if self._held and not (flags & Quartz.kCGEventFlagMaskAlternate):
                    self._held = False
                    if self.on_mic_up:
                        self.on_mic_up()
                return ev
            if etype != Quartz.kCGEventKeyDown:
                return ev
            opt = flags & Quartz.kCGEventFlagMaskAlternate
            ctrl = flags & Quartz.kCGEventFlagMaskControl
            shift = flags & Quartz.kCGEventFlagMaskShift
            cmd = flags & Quartz.kCGEventFlagMaskCommand
            if code == 53:  # esc
                now = time.monotonic()
                if now - self._last_esc < 0.8:
                    self.on_stop()
                    self._last_esc = 0.0
                else:
                    self._last_esc = now
            elif code in (36, 76) and ctrl and shift:
                self.on_approve()
            elif code == 49 and opt and not (ctrl or shift or cmd) and self.on_mic:
                if not Quartz.CGEventGetIntegerValueField(ev, Quartz.kCGKeyboardEventAutorepeat):
                    self.mic_down()
                return None  # swallowed
            elif self.on_physical:
                self.on_physical("key")
        except Exception:
            pass
        return ev

    def _run(self) -> None:
        mask = 0
        for t in (Quartz.kCGEventKeyDown, Quartz.kCGEventKeyUp, Quartz.kCGEventFlagsChanged,
                  Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown):
            mask |= Quartz.CGEventMaskBit(t)
        self._tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                            Quartz.kCGEventTapOptionDefault, mask, self._callback, None)
        self.ok.set()
        if self._tap is None:
            return
        src = Quartz.CFMachPortCreateRunLoopSource(None, self._tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), src, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(self._tap, True)
        Quartz.CFRunLoopRun()


def work_area() -> tuple[int, int, int, int]:
    """The main screen minus the menu bar and the Dock, in pixels, top-left origin."""
    s = AppKit.NSScreen.mainScreen()
    full, vis = s.frame(), s.visibleFrame()
    top = full.size.height - (vis.origin.y + vis.size.height)
    return (_px(vis.origin.x), _px(top), _px(vis.origin.x + vis.size.width), _px(top + vis.size.height))
