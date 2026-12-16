"""Real Windows backend: mss capture, SendInput (Unicode, so Hebrew types
correctly), Win32 window enumeration/focus, and UI Automation elements.

All coordinates are physical screen pixels: the process is made
per-monitor DPI aware before anything else, so capture, cursor and UIA
rectangles agree on every monitor and scale factor."""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes

from PIL import Image

from ..actions import Action, parse_chord
from .base import Element, Monitor, WindowInfo

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")


def make_dpi_aware() -> None:
    try:
        # PER_MONITOR_AWARE_V2
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except AttributeError:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        user32.SetProcessDPIAware()


make_dpi_aware()

# ---------------------------------------------------------------- SendInput
ULONG_PTR = ctypes.c_size_t
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, KEYEVENTF_EXTENDEDKEY = 0x2, 0x4, 0x1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL = 0x0800
# Marks our own injected events so the hotkey hook can ignore them.
UPDRAFT_TAG = 0x5C1D


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT


def _send(*inputs: INPUT) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    n = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if n != len(inputs):
        raise RuntimeError(
            f"SendInput blocked ({ctypes.get_last_error()}): the target is probably an elevated (admin) window"
        )


def _mouse(flags: int, data: int = 0) -> INPUT:
    i = INPUT(type=INPUT_MOUSE)
    i.mi = MOUSEINPUT(0, 0, ctypes.c_ulong(data & 0xFFFFFFFF).value, flags, 0, UPDRAFT_TAG)
    return i


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    i = INPUT(type=INPUT_KEYBOARD)
    i.ki = KEYBDINPUT(vk, scan, flags, 0, UPDRAFT_TAG)
    return i


VK = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "printscreen": 0x2C, "menu": 0x5D, "apps": 0x5D,
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "meta": 0x5B,
    "cmd": 0x11,  # mac habit: cmd+s -> ctrl+s on Windows
    "plus": 0xBB, "minus": 0xBD,
    "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD,
}
for _i in range(1, 25):
    VK[f"f{_i}"] = 0x6F + _i
EXTENDED = {0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x26, 0x28, 0x25, 0x27, 0x5B, 0x5D}


def _vk_for(name: str) -> int:
    if name in VK:
        return VK[name]
    if len(name) == 1:
        c = name.upper()
        if "A" <= c <= "Z" or "0" <= c <= "9":
            return ord(c)
        r = user32.VkKeyScanW(ord(name))
        if r != -1:
            return r & 0xFF
    raise ValueError(f"unknown key {name!r}")


def _key_flags(vk: int) -> int:
    return KEYEVENTF_EXTENDEDKEY if vk in EXTENDED else 0


# ---------------------------------------------------------------- windows
EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.WindowFromPoint.argtypes = (wintypes.POINT,)
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND
GA_ROOT = 2


def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _process(hwnd) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def _rect(hwnd) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    # extended frame bounds = what you actually see (no invisible resize border)
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _cloaked(hwnd) -> bool:
    v = wintypes.DWORD()
    dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(v), ctypes.sizeof(v))
    return bool(v.value)


def _wid(hwnd) -> str:
    return f"w{int(hwnd or 0):x}"


def _hwnd(wid: str) -> int:
    if not wid.startswith("w"):
        raise ValueError(f"bad window id {wid!r}")
    return int(wid[1:], 16)


def _info(hwnd) -> WindowInfo | None:
    if not hwnd:
        return None
    return WindowInfo(_wid(hwnd), _title(hwnd), _process(hwnd), _rect(hwnd), bool(user32.IsIconic(hwnd)))


# ---------------------------------------------------------------- backend
UIA_ROLES = {
    "ButtonControl": "button", "EditControl": "edit", "HyperlinkControl": "link",
    "MenuItemControl": "menuitem", "ListItemControl": "listitem", "TabItemControl": "tab",
    "CheckBoxControl": "checkbox", "RadioButtonControl": "radio", "ComboBoxControl": "combobox",
    "TreeItemControl": "treeitem", "DocumentControl": "document", "SplitButtonControl": "button",
    "DataItemControl": "row", "TextControl": "text", "ImageControl": "image",
    "SliderControl": "slider", "SpinnerControl": "spinner", "MenuBarControl": "menubar",
    "ToolBarControl": "toolbar", "HeaderItemControl": "header",
}
ACTIONABLE = {"button", "edit", "link", "menuitem", "listitem", "tab", "checkbox", "radio",
              "combobox", "treeitem", "slider", "spinner", "row", "header", "document"}


# ---------------------------------------------------------------- clipboard paste
CF_UNICODETEXT = 13
_CLIP_TEXT_FORMATS = {1, 7, 13, 16}  # text, OEM text, unicode text, locale
kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = (ctypes.c_void_p,)
kernel32.GlobalUnlock.argtypes = (ctypes.c_void_p,)
user32.GetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.argtypes = (wintypes.UINT, ctypes.c_void_p)
user32.EnumClipboardFormats.argtypes = (wintypes.UINT,)
user32.RegisterClipboardFormatW.restype = wintypes.UINT


def _open_clipboard() -> bool:
    for _ in range(20):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def _clipboard_snapshot():
    """('text', str) | ('empty', None) | None when it holds something we cannot put back."""
    if not _open_clipboard():
        return None
    try:
        fmts, f = set(), 0
        while True:
            f = user32.EnumClipboardFormats(f)
            if not f:
                break
            fmts.add(f)
        if not fmts:
            return ("empty", None)
        if CF_UNICODETEXT not in fmts:
            return None
        if any(x < 0xC000 and x not in _CLIP_TEXT_FORMATS for x in fmts):
            return None  # an image, files, rich content: don't risk losing it
        h = user32.GetClipboardData(CF_UNICODETEXT)
        p = kernel32.GlobalLock(h) if h else None
        if not p:
            return None
        try:
            return ("text", ctypes.wstring_at(p))
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def _set_clipboard_text(text: str | None, private: bool = False) -> bool:
    if not _open_clipboard():
        return False
    try:
        user32.EmptyClipboard()
        if text is None:
            return True
        data = (text + "\0").encode("utf-16-le")
        h = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        ok = bool(user32.SetClipboardData(CF_UNICODETEXT, h))
        if private:
            # keep what Updraft types out of Win+V clipboard history and cloud clipboard sync
            for name in ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard"):
                fmt = user32.RegisterClipboardFormatW(name)
                z = kernel32.GlobalAlloc(0x0002, 4)
                zp = kernel32.GlobalLock(z)
                ctypes.memmove(zp, b"\0\0\0\0", 4)  # DWORD 0 = not allowed
                kernel32.GlobalUnlock(z)
                user32.SetClipboardData(fmt, z)
        return ok
    finally:
        user32.CloseClipboard()


def _paste_text(text: str) -> bool:
    snap = _clipboard_snapshot()
    if snap is None:
        return False
    if not _set_clipboard_text(text.replace("\n", "\r\n"), private=True):
        return False
    _send(_key(0x11), _key(0x56), _key(0x56, flags=KEYEVENTF_KEYUP), _key(0x11, flags=KEYEVENTF_KEYUP))  # Ctrl+V
    time.sleep(0.35)  # let the app read the clipboard before we put the user's content back
    _set_clipboard_text(snap[1] if snap[0] == "text" else None)
    return True


class WindowsDesktop:
    name = "windows"
    real = True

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
        mons = self._sct().monitors[1:]
        out = []
        for i, m in enumerate(mons, start=1):
            out.append(Monitor(i, m["left"], m["top"], m["width"], m["height"],
                               primary=(m["left"] == 0 and m["top"] == 0)))
        return out

    def capture(self, left: int, top: int, width: int, height: int) -> Image.Image:
        shot = self._sct().grab({"left": left, "top": top, "width": width, "height": height})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    def cursor(self) -> tuple[int, int]:
        p = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        return p.x, p.y

    # -- windows
    def window_at(self, x: int, y: int) -> WindowInfo | None:
        h = user32.WindowFromPoint(wintypes.POINT(x, y))
        return _info(user32.GetAncestor(h, GA_ROOT) if h else None)

    def focus_point(self) -> tuple[int, int] | None:
        """Where keyboard input lands, for the agent cursor: the text caret when the app
        reports one, else the focused element (UI Automation), else the upper middle of the window."""
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        try:
            class GUITHREADINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", wintypes.HWND),
                            ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                            ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT)]
            gi = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
            tid = user32.GetWindowThreadProcessId(hwnd, None)
            if user32.GetGUIThreadInfo(tid, ctypes.byref(gi)) and gi.hwndCaret and gi.rcCaret.bottom > gi.rcCaret.top:
                pt = wintypes.POINT(gi.rcCaret.right, (gi.rcCaret.top + gi.rcCaret.bottom) // 2)
                user32.ClientToScreen(gi.hwndCaret, ctypes.byref(pt))
                return pt.x + 6, pt.y
        except Exception:
            pass
        l, t, r, b = _rect(hwnd)
        if r - l < 40 or b - t < 40:
            return None
        # Modern apps (Calculator, browsers, WhatsApp) have no Win32 caret: ask UI Automation
        # for the focused element inside this window and point at it.
        try:
            import uiautomation as auto

            with auto.UIAutomationInitializerInThread(debug=False):
                c = auto.GetFocusedControl()
                rc = c.BoundingRectangle if c else None
                if rc and rc.right > rc.left and rc.bottom > rc.top:
                    fl, ft, fr, fb = rc.left, rc.top, rc.right, rc.bottom
                    if l <= fl < r and t <= ft < b and (fr - fl) < (r - l) * 0.95:  # a real field, not the whole window
                        if fb - ft <= 60:  # a one-line field: at its left part, where the text goes
                            return min(fl + 24, (fl + fr) // 2), (ft + fb) // 2
                        return (fl + fr) // 2, (ft + fb) // 2
        except Exception:
            pass
        return (l + r) // 2, t + min(160, (b - t) // 3)

    def foreground(self) -> WindowInfo | None:
        return _info(user32.GetForegroundWindow())

    def list_windows(self) -> list[WindowInfo]:
        out: list[WindowInfo] = []

        def cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd) or _cloaked(hwnd):
                return True
            if user32.GetWindow(hwnd, 4):  # GW_OWNER: skip owned popups/tool windows
                return True
            t = _title(hwnd)
            if not t or t in ("Program Manager",):
                return True
            out.append(_info(hwnd))  # type: ignore[arg-type]
            return True

        user32.EnumWindows(EnumWindowsProc(cb), 0)
        return out

    def focus(self, window_id: str) -> WindowInfo:
        hwnd = _hwnd(window_id)
        if not user32.IsWindow(hwnd):
            raise RuntimeError(f"window {window_id} no longer exists")
        self._close_shell_popups()
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        for attempt in range(3):
            if attempt == 0:
                # the foreground lock is released for a process that just sent input
                _send(_key(0x12), _key(0x12, flags=KEYEVENTF_KEYUP))
                user32.SetForegroundWindow(hwnd)
            elif attempt == 1:
                # borrow the current foreground thread's input state
                fg = user32.GetForegroundWindow()
                me = kernel32.GetCurrentThreadId()
                other = user32.GetWindowThreadProcessId(fg, None) if fg else 0
                target = user32.GetWindowThreadProcessId(hwnd, None)
                for t in {other, target} - {0, me}:
                    user32.AttachThreadInput(me, t, True)
                try:
                    user32.BringWindowToTop(hwnd)
                    user32.ShowWindow(hwnd, 5)  # SW_SHOW
                    user32.SetForegroundWindow(hwnd)
                    user32.SetFocus(hwnd)
                finally:
                    for t in {other, target} - {0, me}:
                        user32.AttachThreadInput(me, t, False)
            else:
                user32.SwitchToThisWindow(hwnd, True)
            for _ in range(15):
                if user32.GetForegroundWindow() == hwnd:
                    return _info(hwnd)  # type: ignore[return-value]
                time.sleep(0.03)
        info = _info(hwnd)
        raise RuntimeError(f"Windows refused to bring '{info.title if info else window_id}' to the front")

    SHELL_POPUPS = {"searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe", "searchapp.exe"}

    def _close_shell_popups(self) -> None:
        """An open Start menu / search panel blocks every focus change: close it first."""
        fg = self.foreground()
        if fg and fg.process.lower() in self.SHELL_POPUPS:
            _send(_key(0x1B), _key(0x1B, flags=KEYEVENTF_KEYUP))
            time.sleep(0.25)

    # -- apps and websites
    _apps_cache: list | None = None

    def apps(self) -> list:
        if self._apps_cache is None:
            from ..apps import load_start_apps

            WindowsDesktop._apps_cache = load_start_apps()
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
        """Bring the app to the front if it is open, otherwise start it. Returns its window."""
        self._close_shell_popups()
        words = [x for x in re.split(r"[\s\-()]+", name.lower()) if len(x) >= 3 and x not in ("for", "the", "windows", "microsoft", "classic", "desktop")]
        words = words or [name.lower()]
        existing = self._match_window(words, set())
        if existing:
            return self.focus(existing.id)
        before = {w.id for w in self.list_windows()}
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            time.sleep(0.25)
            w = self._match_window(words, before)
            if w:
                time.sleep(0.4)
                try:
                    return self.focus(w.id)
                except RuntimeError:
                    return w
            fg = self.foreground()
            if fg and fg.id not in before and fg.process.lower() not in ({"explorer.exe"} | self.SHELL_POPUPS):
                return fg
        return self.foreground()

    def open_url(self, url: str) -> WindowInfo | None:
        self._close_shell_popups()
        before_fg = self.foreground()
        os.startfile(url)  # the user's default browser
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            time.sleep(0.25)
            fg = self.foreground()
            if fg and (not before_fg or fg.id != before_fg.id or "chrome" in fg.process.lower() or "msedge" in fg.process.lower()):
                if fg.process.lower() in ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "arc.exe"):
                    return fg
        return self.foreground()

    # -- UI Automation
    def elements(self, window_id: str | None, max_elements: int):
        import uiautomation as auto

        hwnd = _hwnd(window_id) if window_id else user32.GetForegroundWindow()
        info = _info(hwnd)
        found: list[Element] = []
        deadline = time.monotonic() + 6.0
        with auto.UIAutomationInitializerInThread(debug=False):
            root = auto.ControlFromHandle(hwnd)
            if root is None:
                return info, []
            wl, wt, wr, wb = info.rect if info else (0, 0, 10**6, 10**6)
            for ctrl, depth in auto.WalkControl(root, includeTop=False, maxDepth=25):
                if time.monotonic() > deadline or len(found) >= max_elements:
                    break
                try:
                    role = UIA_ROLES.get(ctrl.ControlTypeName)
                    if not role:
                        continue
                    name = (ctrl.Name or "").strip()
                    if role in ("text", "image") and not name:
                        continue
                    if ctrl.IsOffscreen:
                        continue
                    r = ctrl.BoundingRectangle
                    if r.width() <= 2 or r.height() <= 2:
                        continue
                    if r.right < wl or r.left > wr or r.bottom < wt or r.top > wb:
                        continue
                    if role not in ACTIONABLE and role not in ("text", "image"):
                        continue
                    value = ""
                    password = bool(getattr(ctrl, "IsPassword", False))
                    if role in ("edit", "combobox") and not password:
                        try:
                            vp = ctrl.GetValuePattern()
                            value = (vp.Value or "")[:120] if vp else ""
                        except Exception:
                            value = ""
                    found.append(Element(role, name[:100], (r.left, r.top, r.right, r.bottom),
                                         value, bool(ctrl.IsEnabled), password, depth))
                except Exception:
                    continue
        return info, found

    def focused_is_password(self) -> bool:
        try:
            import uiautomation as auto

            with auto.UIAutomationInitializerInThread(debug=False):
                c = auto.GetFocusedControl()
                return bool(c and getattr(c, "IsPassword", False))
        except Exception:
            return False

    # -- input
    def apply(self, a: Action) -> None:
        t = a.type
        if t in ("mouse_move", "click", "double_click", "scroll", "drag"):
            user32.SetCursorPos(a.sx, a.sy)
            time.sleep(0.04)
        if t == "click":
            down, up = {
                "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
                "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
                "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
            }[a.button]
            _send(_mouse(down), _mouse(up))
        elif t == "double_click":
            _send(_mouse(MOUSEEVENTF_LEFTDOWN), _mouse(MOUSEEVENTF_LEFTUP))
            time.sleep(0.05)
            _send(_mouse(MOUSEEVENTF_LEFTDOWN), _mouse(MOUSEEVENTF_LEFTUP))
        elif t == "scroll":
            _send(_mouse(MOUSEEVENTF_WHEEL, 120 * a.dy))
        elif t == "drag":
            _send(_mouse(MOUSEEVENTF_LEFTDOWN))
            steps = 18
            for i in range(1, steps + 1):
                x = a.sx + (a.sx2 - a.sx) * i // steps
                y = a.sy + (a.sy2 - a.sy) * i // steps
                user32.SetCursorPos(x, y)
                time.sleep(0.012)
            _send(_mouse(MOUSEEVENTF_LEFTUP))
        elif t == "type":
            self._type(a.text or "")
        elif t == "key":
            self._chord(a.key or "")
        elif t == "focus_window":
            self.focus(a.window or "")

    def _type(self, text: str) -> None:
        """Type text. Pasting through the clipboard is fast and arrives intact everywhere
        (key-by-key Unicode input gets dropped or reordered by some apps, e.g. Windows 11
        Notepad). The user's clipboard is restored right after. If it holds something that
        is not plain text (an image, files), we type key by key instead, slowly."""
        if len(text) >= 3 and _paste_text(text):
            return
        self._type_keys(text, delay=0.015)

    def _type_keys(self, text: str, delay: float = 0.015) -> None:
        for ch in text:
            if ch == "\n":
                _send(_key(0x0D), _key(0x0D, flags=KEYEVENTF_KEYUP))
            elif ch == "\t":
                _send(_key(0x09), _key(0x09, flags=KEYEVENTF_KEYUP))
            else:
                units = ch.encode("utf-16-le")
                for j in range(0, len(units), 2):
                    code = int.from_bytes(units[j:j + 2], "little")
                    _send(_key(0, code, KEYEVENTF_UNICODE))
                    time.sleep(0.002)
                    _send(_key(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
            time.sleep(delay)

    def _chord(self, chord: str) -> None:
        mods, main = parse_chord(chord)
        mvk = [_vk_for(m) for m in mods]
        kvk = _vk_for(main)
        seq = [_key(v, flags=_key_flags(v)) for v in mvk]
        seq += [_key(kvk, flags=_key_flags(kvk)), _key(kvk, flags=_key_flags(kvk) | KEYEVENTF_KEYUP)]
        seq += [_key(v, flags=_key_flags(v) | KEYEVENTF_KEYUP) for v in reversed(mvk)]
        _send(*seq)


# ---------------------------------------------------------------- hotkeys
class HotkeyHook:
    """Low-level keyboard hook for PHYSICAL keys only (injected events,
    including our own SendInput, are ignored):
      Esc Esc (within 0.8 s)  -> on_stop
      Ctrl+Shift+Enter        -> on_approve
      Ctrl+Space              -> on_mic (live mode; swallowed)
      any other physical key or mouse click -> on_physical(kind, x, y)
    """
    WH_MOUSE_LL, LLMHF_INJECTED = 14, 0x1

    WH_KEYBOARD_LL, WM_KEYDOWN, WM_SYSKEYDOWN = 13, 0x0100, 0x0104
    LLKHF_INJECTED = 0x10

    WM_KEYUP, WM_SYSKEYUP = 0x0101, 0x0105

    def __init__(self, on_stop, on_approve, on_mic=None, on_physical=None,
                 on_mic_down=None, on_mic_up=None, hold=lambda: False) -> None:
        self.on_stop, self.on_approve, self.on_mic = on_stop, on_approve, on_mic
        self.on_physical = on_physical
        self.on_mic_down, self.on_mic_up, self.hold = on_mic_down, on_mic_up, hold
        self._last_esc = 0.0
        self._held = False  # Ctrl+Space is being held in hold-to-talk mode
        self.thread = threading.Thread(target=self._run, daemon=True, name="updraft-hotkeys")

    def start(self) -> None:
        self.thread.start()

    def mic_down(self) -> None:
        """Ctrl+Space went down: toggle the mic, or in hold-to-talk mode start listening
        (key repeat while it is held does nothing)."""
        if self.hold() and self.on_mic_down:
            if not self._held:
                self._held = True
                self.on_mic_down()
        elif self.on_mic:
            self.on_mic()

    def key_up(self, vk: int) -> bool:
        """A key came up. Letting go of Space or Ctrl ends a hold. True = swallow it."""
        if self._held and vk in (0x20, 0x11, 0xA2, 0xA3):
            self._held = False
            if self.on_mic_up:
                self.on_mic_up()
            return vk == 0x20
        return False

    def _run(self) -> None:
        class KBD(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

        HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
        user32.SetWindowsHookExW.restype = wintypes.HHOOK

        def proc(n, wparam, lparam):
            try:
                if n == 0 and wparam in (self.WM_KEYUP, self.WM_SYSKEYUP):
                    k = ctypes.cast(lparam, ctypes.POINTER(KBD)).contents
                    if not (k.flags & self.LLKHF_INJECTED) and self.key_up(k.vkCode):
                        return 1
                if n == 0 and wparam in (self.WM_KEYDOWN, self.WM_SYSKEYDOWN):
                    k = ctypes.cast(lparam, ctypes.POINTER(KBD)).contents
                    if not (k.flags & self.LLKHF_INJECTED):
                        if k.vkCode == 0x1B:
                            now = time.monotonic()
                            if now - self._last_esc < 0.8:
                                self.on_stop()
                                self._last_esc = 0.0
                            else:
                                self._last_esc = now
                        elif k.vkCode == 0x0D:
                            ctrl = user32.GetAsyncKeyState(0x11) & 0x8000
                            shift = user32.GetAsyncKeyState(0x10) & 0x8000
                            if ctrl and shift:
                                self.on_approve()
                        elif k.vkCode == 0x20 and self.on_mic:
                            ctrl = user32.GetAsyncKeyState(0x11) & 0x8000
                            alt = user32.GetAsyncKeyState(0x12) & 0x8000
                            shift = user32.GetAsyncKeyState(0x10) & 0x8000
                            if ctrl and not alt and not shift:
                                self.mic_down()
                                return 1
                        elif self.on_physical and k.vkCode not in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):
                            self.on_physical("key")
            except Exception:
                pass
            return user32.CallNextHookEx(None, n, wparam, lparam)

        class MSLL(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

        def mproc(n, wparam, lparam):
            try:
                if n == 0 and wparam in (0x0201, 0x0204) and self.on_physical:  # L/R button down
                    m = ctypes.cast(lparam, ctypes.POINTER(MSLL)).contents
                    if not (m.flags & self.LLMHF_INJECTED):
                        self.on_physical("click", m.x, m.y)
            except Exception:
                pass
            return user32.CallNextHookEx(None, n, wparam, lparam)

        self._proc = HOOKPROC(proc)  # keep a reference
        hook = user32.SetWindowsHookExW(self.WH_KEYBOARD_LL, self._proc, None, 0)
        if not hook:
            return
        if self.on_physical:
            self._mproc = HOOKPROC(mproc)
            user32.SetWindowsHookExW(self.WH_MOUSE_LL, self._mproc, None, 0)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
