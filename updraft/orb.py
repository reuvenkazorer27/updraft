"""The floating orb: Updraft's only on-screen presence in live mode.

A small native, per-pixel-alpha window (no frame, no rectangle) that sits at
the edge of the screen. It breathes when idle, shows your voice level as a
ring while it listens, spins while Claude works, glows magenta when it needs
your OK, and opens a small bubble next to itself only when there is
something to say. Click = talk, hold = approve, drag = move, right-click =
menu. Both windows are excluded from screen capture and refuse input that
Updraft itself injected, so the agent can never press its own button.
"""
from __future__ import annotations

import ctypes
import json
import math
import os
import re
import sys
import threading
import time
import webbrowser
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from .gate import Gate, GateError
from .hub import HOME, Hub

try:
    from bidi import get_display
except Exception:  # pragma: no cover
    def get_display(s, **_):
        return s

IS_MAC = sys.platform == "darwin"
MIC_KEY = "Option+Space" if IS_MAC else "Ctrl+Space"  # on a Mac Ctrl+Space switches the keyboard language
UPDRAFT_TAG = 0x5C1D  # marks input Updraft injected (Windows extra info, macOS event user data)

if sys.platform == "win32":
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]


    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                    ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                    ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


    user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.DefWindowProcW.restype = LRESULT
    user32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID)
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.RegisterClassExW.argtypes = (ctypes.POINTER(WNDCLASSEXW),)
    user32.UpdateLayeredWindow.argtypes = (wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                           ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                           wintypes.COLORREF, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD)
    user32.GetMessageExtraInfo.restype = LRESULT
    user32.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID)
    user32.TrackPopupMenu.argtypes = (wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      wintypes.HWND, wintypes.LPVOID)
    user32.AppendMenuW.argtypes = (wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR)
    user32.LoadCursorW.argtypes = (wintypes.HINSTANCE, wintypes.LPVOID)
    user32.LoadCursorW.restype = wintypes.HANDLE
    gdi32.CreateDIBSection.argtypes = (wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                       wintypes.HANDLE, wintypes.DWORD)
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = (wintypes.HDC,)

    WS_POPUP = 0x80000000
    WS_EX_LAYERED, WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80000, 0x8, 0x80, 0x08000000
    WM_DESTROY, WM_TIMER, WM_MOUSEMOVE = 0x0002, 0x0113, 0x0200
    WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONUP, WM_SETCURSOR, WM_MOUSEACTIVATE = 0x0201, 0x0202, 0x0205, 0x0020, 0x0021
    MA_NOACTIVATE = 3
    HWND_TOPMOST = wintypes.HWND(-1)
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
    ULW_ALPHA = 2


# palette (matches the control room)
INK = (11, 9, 32)
INK2 = (23, 18, 63)
UV, BLUE, CYAN, VIO, HOT = (90, 43, 255), (47, 107, 255), (20, 196, 255), (122, 31, 224), (221, 15, 107)

TEXT = {
    "he": {"listening": "מקשיב…", "speak": "דברו, אני מקשיב", "pause": "שולח כשתסיימו לדבר · לחיצה שולחת עכשיו", "thinking": "עובד",
           "need": "צריך את האישור שלך", "hold": "החזיקו את הכדור לאישור · קליק ימני לביטול",
           "stopped": "נעצר", "m_talk": "דברו", "m_stoplisten": "הפסיקו להקשיב", "m_auto": "טייס אוטומטי", "m_voice": "תשובות בקול", "m_hold": "דיבור בהחזקה", "m_male": "קול גברי", "m_female": "קול נשי", "a_signin": "התחברות", "a_install": "התקנה", "m_model": "מודל", "a_head": "חשבונות · כמה נשאר",
           "a_out": "לא מחובר", "a_default": "ברירת מחדל", "a_first": "מחובר · המכסה אחרי בקשה",
           "a_checking": "בודק…", "a_ok": "מחובר", "w_5h": "5 שעות", "w_week": "שבוע", "w_month": "חודש", "w_day": "יום", "m_holdtalk": "החזיקו ודברו",
           "hello_hold": "היי! החזיקו Ctrl+Space ודברו",
           "m_lang": "English", "m_room": "חדר בקרה וכתיבת משימה", "m_stop": "עצור הכל (Esc Esc)", "m_cancel": "ביטול הבקשה",
           "m_quit": "יציאה מ-Updraft", "hello": "היי! לחצו עליי או Ctrl+Space ודברו"},
    "en": {"listening": "Listening…", "speak": "Go ahead, I'm listening", "pause": "Sends when you finish · click to send now", "thinking": "Working",
           "need": "Needs your OK", "hold": "Hold the orb to approve · right-click to cancel",
           "stopped": "Stopped", "m_talk": "Talk", "m_stoplisten": "Stop listening", "m_auto": "Autopilot", "m_voice": "Spoken replies", "m_hold": "Hold to talk", "m_male": "Male voice", "m_female": "Female voice", "a_signin": "Sign in", "a_install": "Install", "m_model": "Model", "a_head": "ACCOUNTS · USAGE LEFT",
           "a_out": "Signed out", "a_default": "Default", "a_first": "Signed in · usage after a request",
           "a_checking": "Checking…", "a_ok": "Signed in", "w_5h": "5h", "w_week": "week", "w_month": "month", "w_day": "day", "m_holdtalk": "Hold and talk",
           "hello_hold": "Hi! Hold Ctrl+Space and talk",
           "m_lang": "עברית", "m_room": "Control room & typing", "m_stop": "Stop everything (Esc Esc)", "m_cancel": "Cancel request",
           "m_quit": "Quit Updraft", "hello": "Hi! Click me or press Ctrl+Space and talk"},
}
_HEB = re.compile(r"[\u0590-\u05FF]")


_FONT_CACHE: dict = {}


def _font_paths(bold: bool) -> list[Path]:
    if IS_MAC:  # Arial ships with macOS and has Hebrew
        sup = Path("/System/Library/Fonts/Supplemental")
        return [sup / ("Arial Bold.ttf" if bold else "Arial.ttf"), Path("/Library/Fonts") / ("Arial Bold.ttf" if bold else "Arial.ttf"),
                Path("/System/Library/Fonts/Helvetica.ttc")]
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    return [fonts / n for n in (("segoeuib.ttf", "seguisb.ttf") if bold else ("segoeui.ttf",))]


def _font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    key = (bold, size)
    if key not in _FONT_CACHE:
        f = None
        for p in _font_paths(bold):
            if p.is_file():
                f = ImageFont.truetype(str(p), size)
                break
        _FONT_CACHE[key] = f or ImageFont.load_default()
    return _FONT_CACHE[key]


def _premul_bgra(img: Image.Image) -> bytes:
    r, g, b, a = img.split()
    r, g, b = (ImageChops.multiply(c, a) for c in (r, g, b))
    return Image.merge("RGBA", (b, g, r, a)).tobytes()


class Layer:
    """One per-pixel-alpha top-level window."""

    def __init__(self, cls: str, title: str, click_through: bool = False) -> None:
        ex = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | (0x20 if click_through else 0)
        self.hwnd = user32.CreateWindowExW(ex, cls, title, WS_POPUP, 0, 0, 1, 1, None, None,
                                           kernel32.GetModuleHandleW(None), None)
        if not os.environ.get("UPDRAFT_SHOW_IN_CAPTURE"):
            user32.SetWindowDisplayAffinity(self.hwnd, 0x11)  # never in the screenshots Claude sees
        self.pos = (0, 0)
        self.size = (1, 1)
        self.visible = False

    def show(self, img: Image.Image, x: int, y: int) -> None:
        w, h = img.size
        hdc = gdi32.CreateCompatibleDC(None)
        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbmp:
            gdi32.DeleteDC(hdc)
            return
        data = _premul_bgra(img)
        ctypes.memmove(bits, data, len(data))
        old = gdi32.SelectObject(hdc, hbmp)
        blend = BLENDFUNCTION(0, 0, 255, 1)
        user32.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(wintypes.POINT(x, y)), ctypes.byref(wintypes.SIZE(w, h)),
                                   hdc, ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(blend), ULW_ALPHA)
        gdi32.SelectObject(hdc, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc)
        self.pos, self.size = (x, y), (w, h)
        if not self.visible:
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
            self.visible = True

    def hide(self) -> None:
        if self.visible:
            user32.ShowWindow(self.hwnd, 0)
            self.visible = False


# Menu controls are solid colours. Drawing a see-through colour onto the panel replaces its
# pixels instead of blending, which punched see-through holes that looked white on light windows.
PANEL = (16, 13, 44)


def _short_model(m: str) -> str:
    """claude-opus-5-5 -> Opus 5.5; gemini-4-hydrogen-low -> Hydrogen low; others as they are."""
    import re as _re
    k = _re.match(r"claude-(opus|sonnet|haiku|fable)-(\d+)-(\d+)", m)
    if k:
        return f"{k.group(1).title()} {k.group(2)}.{k.group(3)}"
    k = _re.match(r"gemini-\d+-(\w+)-(\w+)", m)
    if k:
        return f"{k.group(1).title()} {k.group(2)}"
    return m
SEG_OFF = (37, 34, 70, 255)
SEG_EDGE = (70, 66, 104, 255)
TOGGLE_OFF = (64, 61, 96, 255)
LINE = (44, 41, 72, 255)


class Orb:
    BOX = 104      # css px of the orb window (orb + glow)
    D = 52         # css px orb diameter

    def __init__(self, hub: Hub, gate: Gate, room_url: str, work_area: tuple[int, int, int, int], scale: float) -> None:
        self.hub, self.gate, self.room_url = hub, gate, room_url
        self.wa = work_area
        self.k = scale
        self.ss = 2  # supersampling
        self.thread = threading.Thread(target=self._run, daemon=True, name="updraft-orb")
        self.t0 = time.monotonic()
        self.levels = [0.0] * 40
        self.press = None          # (t, cursor, window pos)
        self.dragging = False
        self.hold_from = None
        self.pop_until = 0.0
        self.last_brain = None
        self.dismissed_t = 0.0
        self.answer_until = 0.0
        self.hello_until = time.monotonic() + 6
        self._bubble_sig = None
        self._cache: dict = {}
        self._prefs = HOME / "orb.json"
        try:  # hold-to-talk and the brain are remembered between runs
            prefs = json.loads(self._prefs.read_text(encoding="utf-8"))
            self.hub.hold_to_talk = bool(prefs.get("hold", False))
            if isinstance(prefs.get("models"), dict):
                self.hub.brain_models.update({k: v for k, v in prefs["models"].items() if isinstance(v, str)})
            if prefs.get("voice_gender") in ("male", "female"):
                self.hub.voice_gender = prefs["voice_gender"]
        except Exception:
            pass
        # the agent cursor: where Updraft is about to act (set from the session thread)
        self.cur_target: tuple | None = None   # (x, y, label, danger, t_set, glide_s)
        self.cur_trail: list = []
        self.cur_dur = 0.3
        self.cur_pos: tuple[float, float] | None = None
        self.cur_from: tuple[float, float] | None = None
        self.cur_t0 = 0.0
        self.cur_seen = 0.0
        self.menu_open = False
        self.model_open = False  # the model list under the Model row
        self.menu_hover = None
        self.menu_rects: list = []

    # ------------------------------------------------------------------ setup
    def start(self) -> None:
        if IS_MAC:
            return  # AppKit needs the main thread: `updraft live` calls run_main() there
        self.thread.start()

    def run_main(self, until) -> None:
        """macOS: create the windows and run the app loop on this (the main) thread until until() is true."""
        from .orb_mac import run

        run(self, until)

    # platform bits the shared input code needs
    def _cursor_pos(self) -> tuple[int, int]:
        if IS_MAC:
            from .desktop.mac import cursor_px
            return cursor_px()
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

    def _release_capture(self) -> None:
        if not IS_MAC:
            user32.ReleaseCapture()

    def _buttons_down(self) -> bool:
        if IS_MAC:
            import AppKit
            return AppKit.NSEvent.pressedMouseButtons() != 0
        return any(user32.GetAsyncKeyState(v) & 0x8000 for v in (0x01, 0x02))

    def _esc_down(self) -> bool:
        if IS_MAC:
            import Quartz
            return bool(Quartz.CGEventSourceKeyState(Quartz.kCGEventSourceStateCombinedSessionState, 53))
        return bool(user32.GetAsyncKeyState(0x1B) & 0x8000)

    def _run(self) -> None:
        self._proc = WNDPROC(self._wndproc)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = kernel32.GetModuleHandleW(None)
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32649))  # hand
        wc.lpszClassName = "UpdraftOrb"
        user32.RegisterClassExW(ctypes.byref(wc))
        self.orb = Layer("UpdraftOrb", "updraft · orb")
        self.bubble = Layer("UpdraftOrb", "updraft · bubble")
        self.menu = Layer("UpdraftOrb", "updraft · menu")
        self.cursor = Layer("UpdraftOrb", "updraft · cursor", click_through=True)
        self.px = round(self.BOX * self.k)
        self.x, self.y = self._initial_pos()
        user32.SetTimer(self.orb.hwnd, 1, 33, None)
        self._frame()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _initial_pos(self) -> tuple[int, int]:
        l, t, r, b = self.wa
        try:
            p = json.loads(self._prefs.read_text(encoding="utf-8"))
            x, y = int(p["x"]), int(p["y"])
            if l - self.px // 2 <= x <= r - self.px // 2 and t <= y <= b - self.px // 2:
                return x, y
        except Exception:
            pass
        m = round(10 * self.k)
        return r - self.px - m, b - self.px - m

    def _save_pos(self) -> None:
        try:
            self._prefs.write_text(json.dumps({"x": self.x, "y": self.y, "hold": bool(self.hub.hold_to_talk),
                                               "brain": self.hub.brain_kind, "voice_gender": self.hub.voice_gender,
                                               "models": {k: v for k, v in self.hub.brain_models.items() if v}}), encoding="utf-8")
        except OSError:
            pass

    def T(self, key: str) -> str:
        t = TEXT.get(self.hub.lang, TEXT["en"])[key]
        return t.replace("Ctrl+Space", MIC_KEY) if IS_MAC else t

    # ------------------------------------------------------------------ input
    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TIMER:
                self._frame()
                return 0
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if msg in (WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONUP) and (user32.GetMessageExtraInfo() & 0xFFFF) == UPDRAFT_TAG:
                return 0  # our own injected input: the agent never presses its own button
            layer = next((l for l in (self.orb, self.bubble, self.menu) if l.hwnd == hwnd), None)
            lx, ly = ctypes.c_short(lparam & 0xFFFF).value, ctypes.c_short((lparam >> 16) & 0xFFFF).value
            if msg == WM_MOUSEMOVE:
                self.on_move(layer, lx, ly)
                return 0
            if msg == WM_LBUTTONDOWN:
                if self.on_press(layer, lx, ly):
                    user32.SetCapture(hwnd)
                return 0
            if msg == WM_LBUTTONUP:
                self.on_release(layer, lx, ly)
                return 0
            if msg == WM_RBUTTONUP:
                self.on_right(layer)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # Input, the same on every platform. Coordinates lx, ly are pixels inside the layer.
    def on_move(self, layer, lx: int, ly: int) -> None:
        if layer is self.menu:
            hv = self._menu_hit(lx, ly)
            if hv != self.menu_hover:
                self.menu_hover = hv.split(":")[0] if hv and not hv.startswith(("lang", "brain", "vgender", "acct", "mopt")) else hv
                self._render_menu()
            return
        if self.press:
            gx, gy = self._cursor_pos()
            dx, dy = gx - self.press[1][0], gy - self.press[1][1]
            if self.dragging or abs(dx) + abs(dy) > 6 * self.k:
                self.dragging = True
                self.hold_from = None
                self.x, self.y = self.press[2][0] + dx, self.press[2][1] + dy

    def on_press(self, layer, lx: int, ly: int) -> bool:
        """True = the orb was pressed (the window should capture the mouse)."""
        if layer is self.menu:
            return False
        if self.menu_open:
            self._close_menu()
        if layer is self.bubble:
            self.dismissed_t = time.time()
            self.answer_until = 0
            self.hello_until = 0
            return False
        self.press = (time.monotonic(), self._cursor_pos(), (self.x, self.y))
        self.dragging = False
        if self.hub.pending is not None:
            self.hold_from = time.monotonic()
        return True

    def on_release(self, layer, lx: int, ly: int) -> None:
        if layer is self.menu:
            self._menu_click(self._menu_hit(lx, ly))
            return
        if not self.press:
            return
        self._release_capture()
        was_drag, held = self.dragging, self.hold_from
        self.press, self.dragging, self.hold_from = None, False, None
        if was_drag:
            self._save_pos()
        elif held is None:
            self._toggle_listen()

    def on_right(self, layer) -> None:
        if layer is self.orb:
            self._menu()

    def _toggle_listen(self) -> None:
        self.hello_until = 0
        self.hub.listening = not self.hub.listening
        if self.hub.listening:
            self.gate.resume()
        self.hub.bump()

    # ------------------------------------------------------------------ menu
    def _menu(self) -> None:
        if self.menu_open:
            self._close_menu()
            return
        self.menu_open = True
        self.menu_hover = None
        if self.hub.on_brain_switch is not None:
            from .accounts import refresh
            refresh(self.hub)  # sign-in and usage, in the background; the menu redraws when they arrive
        self._render_menu()

    def _close_menu(self) -> None:
        self.menu_open = False
        self.menu_hover = None
        self.model_open = False
        self.menu.hide()

    def _menu_items(self) -> list[tuple]:
        h = self.hub
        talk = self.T("m_stoplisten") if h.listening else self.T("m_holdtalk" if h.hold_to_talk else "m_talk")
        items = [("talk", talk, MIC_KEY.replace("+", " "), "mic")]
        if h.pending is not None:
            items.append(("cancel", self.T("m_cancel"), "", "x"))
        items.append(("stop", self.T("m_stop").split(" (")[0], "Esc Esc", "stop"))
        items.append(("-",))
        items.append(("auto", self.T("m_auto"), "", "bolt"))
        items.append(("voice", self.T("m_voice"), "", "speaker"))
        if h.voice:
            items.append(("vgender", "", "", "person"))
        items.append(("hold", self.T("m_hold"), "", "mic"))
        items.append(("lang", "", "", "globe"))
        if h.on_brain_switch is not None:
            items.append(("brain", "", "", "spark"))
            items.append(("model", self.T("m_model"), "", "chip"))
            if self.model_open:  # the list to choose from, like a dropdown, right under the row
                for m in self._model_options():
                    items.append((f"mopt:{m['id'] or ''}", m["name"], "", ""))
            items.append(("acct_head", "", "", ""))
            for kind in ("claude", "chatgpt", "gemini"):
                items.append((f"acct:{kind}", "", "", "dot"))
        items.append(("room", self.T("m_room"), "", "window"))
        items.append(("-",))
        items.append(("quit", self.T("m_quit"), "", "power"))
        return items

    def _icon(self, d: ImageDraw.ImageDraw, kind: str, cx: float, cy: float, r: float, col, lw: int) -> None:
        if kind == "mic":
            d.rounded_rectangle((cx - r * 0.35, cy - r * 0.9, cx + r * 0.35, cy + r * 0.15), radius=r * 0.35, outline=col, width=lw)
            d.arc((cx - r * 0.7, cy - r * 0.6, cx + r * 0.7, cy + r * 0.55), 15, 165, fill=col, width=lw)
            d.line((cx, cy + r * 0.55, cx, cy + r * 0.9), fill=col, width=lw)
        elif kind == "stop":
            d.rounded_rectangle((cx - r * 0.55, cy - r * 0.55, cx + r * 0.55, cy + r * 0.55), radius=r * 0.18, fill=col)
        elif kind == "x":
            d.line((cx - r * 0.55, cy - r * 0.55, cx + r * 0.55, cy + r * 0.55), fill=col, width=lw)
            d.line((cx - r * 0.55, cy + r * 0.55, cx + r * 0.55, cy - r * 0.55), fill=col, width=lw)
        elif kind == "bolt":
            d.polygon([(cx + r * 0.15, cy - r * 0.95), (cx - r * 0.6, cy + r * 0.12), (cx - r * 0.02, cy + r * 0.12),
                       (cx - r * 0.18, cy + r * 0.95), (cx + r * 0.6, cy - r * 0.15), (cx + r * 0.02, cy - r * 0.15)], fill=col)
        elif kind == "chip":
            d.rounded_rectangle((cx - r * 0.6, cy - r * 0.6, cx + r * 0.6, cy + r * 0.6), radius=r * 0.15, outline=col, width=lw)
            for o in (-0.25, 0.25):
                d.line((cx + r * o, cy - r * 0.95, cx + r * o, cy - r * 0.6), fill=col, width=lw)
                d.line((cx + r * o, cy + r * 0.6, cx + r * o, cy + r * 0.95), fill=col, width=lw)
        elif kind == "person":
            d.ellipse((cx - r * 0.32, cy - r * 0.85, cx + r * 0.32, cy - r * 0.2), outline=col, width=lw)
            d.arc((cx - r * 0.7, cy - r * 0.05, cx + r * 0.7, cy + r * 1.35), 200, 340, fill=col, width=lw)
        elif kind == "spark":
            pts = []
            for i in range(8):
                rr = r * (0.95 if i % 2 == 0 else 0.3)
                a = math.pi / 4 * i - math.pi / 2
                pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
            d.polygon(pts, fill=col)
        elif kind == "globe":
            d.ellipse((cx - r * 0.85, cy - r * 0.85, cx + r * 0.85, cy + r * 0.85), outline=col, width=lw)
            d.ellipse((cx - r * 0.38, cy - r * 0.85, cx + r * 0.38, cy + r * 0.85), outline=col, width=lw)
            d.line((cx - r * 0.85, cy, cx + r * 0.85, cy), fill=col, width=lw)
        elif kind == "window":
            d.rounded_rectangle((cx - r * 0.85, cy - r * 0.7, cx + r * 0.85, cy + r * 0.7), radius=r * 0.2, outline=col, width=lw)
            d.line((cx - r * 0.85, cy - r * 0.25, cx + r * 0.85, cy - r * 0.25), fill=col, width=lw)
        elif kind == "speaker":
            d.polygon([(cx - r * 0.85, cy - r * 0.3), (cx - r * 0.45, cy - r * 0.3), (cx + r * 0.05, cy - r * 0.8),
                       (cx + r * 0.05, cy + r * 0.8), (cx - r * 0.45, cy + r * 0.3), (cx - r * 0.85, cy + r * 0.3)], fill=col)
            d.arc((cx - r * 0.3, cy - r * 0.6, cx + r * 0.7, cy + r * 0.6), -50, 50, fill=col, width=lw)
            d.arc((cx - r * 0.3, cy - r * 0.95, cx + r * 1.05, cy + r * 0.95), -50, 50, fill=col, width=lw)
        elif kind == "power":
            d.arc((cx - r * 0.8, cy - r * 0.7, cx + r * 0.8, cy + r * 0.9), -60, 240, fill=col, width=lw)
            d.line((cx, cy - r * 0.95, cx, cy + r * 0.1), fill=col, width=lw)

    def _render_menu(self) -> None:
        k, S = self.k, 2
        u = lambda v: round(v * k * S)  # noqa: E731  css px -> supersampled px
        rtl = self.hub.lang == "he"
        items = self._menu_items()
        W = u(300)
        pad, row, sep = u(8), u(42), u(13)
        head = u(46)
        arow = u(32)  # account rows are compact
        hrow = u(24)
        orow = u(30)  # model choices

        def rh(key):
            if key == "-":
                return sep
            if key.startswith("acct:"):
                return arow
            if key.startswith("mopt:"):
                return orow
            return hrow if key == "acct_head" else row
        H = head + sum(rh(it[0]) for it in items) + pad
        # Drawn on a solid surface with blending (RGB + "RGBA" draw), so the hover row, text edges
        # and the frame mix into the panel colour. On a transparent image PIL replaces pixels
        # instead, which let the windows behind the menu show through. Only the corners are cut.
        img = Image.new("RGB", (W, H), PANEL)
        d = ImageDraw.Draw(img, "RGBA")
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=u(18), fill=PANEL, outline=(255, 255, 255, 36), width=S)
        f_head, f_item, f_hint = _font(True, u(14)), _font(False, u(14.5)), _font(False, u(11.5))
        mx = (lambda x: W - x) if rtl else (lambda x: x)

        def text(x_start, y, t, f, col, anchor_end=False):
            vis = get_display(t, base_dir="R") if _HEB.search(t) else t
            tw = d.textlength(vis, font=f)
            if rtl != anchor_end:
                d.text((x_start - tw, y), vis, font=f, fill=col)
            else:
                d.text((x_start, y), vis, font=f, fill=col)

        # header: brand + live state
        state = self._state()
        dot = {"idle": (120, 118, 160), "listening": CYAN, "thinking": BLUE, "pending": HOT, "alert": HOT}[state]
        cy = head // 2 + u(2)
        d.ellipse((mx(u(20)) - u(4), cy - u(4), mx(u(20)) + u(4), cy + u(4)), fill=dot + (255,))
        text(mx(u(32)), cy - u(9), "Updraft", f_head, (244, 243, 255, 255))
        sub = {"idle": ("מוכן", "Ready"), "listening": ("מקשיב", "Listening"), "thinking": ("עובד", "Working"),
               "pending": ("ממתין לאישור", "Needs your OK"), "alert": ("נעצר", "Stopped")}[state][0 if rtl else 1]
        text(mx(W - u(16)), cy - u(7), sub, f_hint, (150, 148, 200, 255), anchor_end=True)
        d.line((u(12), head - S, W - u(12), head - S), fill=LINE, width=S)

        self.menu_rects = []
        y = head
        for it in items:
            if it[0] == "-":
                d.line((u(14), y + sep // 2, W - u(14), y + sep // 2), fill=LINE, width=S)
                y += sep
                continue
            key, label, hint, icon = it
            if key.startswith("acct:"):
                self._account_row(d, key, y, arow, W, u, rtl, mx, text, f_hint)
                y += arow
                continue
            if key.startswith("mopt:"):
                mid = key.split(":", 1)[1] or None
                r0 = (u(40), y + u(1), W - u(12), y + orow - u(1)) if not rtl else (u(12), y + u(1), W - u(40), y + orow - u(1))
                if self.menu_hover == key:
                    d.rounded_rectangle(r0, radius=u(9), fill=(90, 43, 255, 70))
                cyy = y + orow // 2
                chosen = self.hub.brain_models.get(self.hub.brain_kind) == mid
                text(mx(u(56)), cyy - u(9), label, _font(chosen, u(12.5)), (244, 243, 255, 255) if chosen else (190, 188, 225, 255))
                if chosen:  # check mark at the far side
                    cx_ = mx(W - u(26))
                    d.line([(cx_ - u(6), cyy), (cx_ - u(2), cyy + u(4)), (cx_ + u(6), cyy - u(5))],
                           fill=(140, 170, 255, 255), width=max(2, u(1.8)), joint="curve")
                self.menu_rects.append((key, r0))
                y += orow
                continue
            if key == "acct_head":
                text(mx(u(20)), y + u(6), self.T("a_head"), _font(True, u(10.5)), (130, 128, 180, 255))
                y += hrow
                continue
            r0 = (u(6), y + u(2), W - u(6), y + row - u(2))
            hover = self.menu_hover == key
            danger = key in ("stop", "quit", "cancel")
            if hover:
                d.rounded_rectangle(r0, radius=u(11), fill=((221, 15, 107, 60) if danger else (90, 43, 255, 70)))
            col = (255, 150, 190, 255) if danger and key != "stop" else (236, 234, 255, 255)
            icol = HOT + (255,) if key == "stop" else (col if danger else (170, 190, 255, 255))
            cyy = y + row // 2
            self._icon(d, icon, mx(u(26)), cyy, u(8), icol, max(2, u(1.7)))
            if key == "brain":
                # segmented control: Claude | ChatGPT | Gemini (product names stay in English)
                seg_w, seg_h, gap = u(64), u(28), u(5)
                for j, (code, name) in enumerate((("claude", "Claude"), ("chatgpt", "ChatGPT"), ("gemini", "Gemini"))):
                    sx = (u(46) + j * (seg_w + gap)) if not rtl else (W - u(46) - (j + 1) * seg_w - j * gap)
                    on = self.hub.brain_kind == code
                    d.rounded_rectangle((sx, cyy - seg_h // 2, sx + seg_w, cyy + seg_h // 2), radius=seg_h // 2,
                                        fill=((90, 43, 255, 255) if on else SEG_OFF),
                                        outline=(SEG_EDGE if not on else (90, 43, 255, 255)), width=S)
                    tw = d.textlength(name, font=f_hint)
                    d.text((sx + (seg_w - tw) / 2, cyy - u(8)), name, font=f_hint, fill=(255, 255, 255, 255 if on else 170))
                    self.menu_rects.append((f"brain:{code}", (sx, cyy - seg_h // 2, sx + seg_w, cyy + seg_h // 2)))
                y += row
                continue
            if key == "vgender":
                # segmented control: male | female voice
                seg_w, seg_h = u(96), u(28)
                for j, code in enumerate(("male", "female")):
                    name = self.T("m_" + code)
                    sx = (u(46) + j * (seg_w + u(6))) if not rtl else (W - u(46) - (j + 1) * seg_w - j * u(6))
                    on = self.hub.voice_gender == code
                    d.rounded_rectangle((sx, cyy - seg_h // 2, sx + seg_w, cyy + seg_h // 2), radius=seg_h // 2,
                                        fill=((90, 43, 255, 255) if on else SEG_OFF),
                                        outline=(SEG_EDGE if not on else (90, 43, 255, 255)), width=S)
                    vis = get_display(name, base_dir="R") if _HEB.search(name) else name
                    tw = d.textlength(vis, font=f_hint)
                    d.text((sx + (seg_w - tw) / 2, cyy - u(8)), vis, font=f_hint, fill=(255, 255, 255, 255 if on else 170))
                    self.menu_rects.append((f"vgender:{code}", (sx, cyy - seg_h // 2, sx + seg_w, cyy + seg_h // 2)))
                y += row
                continue
            if key == "lang":
                # segmented control: עברית | English
                seg_w, seg_h = u(96), u(28)
                x_he = mx(u(46)) - (seg_w if rtl else 0)
                for j, (code, name) in enumerate((("he", "עברית" if rtl else "Hebrew"), ("en", "אנגלית" if rtl else "English"))):
                    jj = j if not rtl else j
                    sx = (u(46) + jj * (seg_w + u(6))) if not rtl else (W - u(46) - (jj + 1) * seg_w - jj * u(6))
                    on = self.hub.lang == code
                    d.rounded_rectangle((sx, cyy - seg_h // 2, sx + seg_w, cyy + seg_h // 2), radius=seg_h // 2,
                                        fill=((90, 43, 255, 255) if on else SEG_OFF),
                                        outline=(SEG_EDGE if not on else (90, 43, 255, 255)), width=S)
                    vis = get_display(name, base_dir="R") if _HEB.search(name) else name
                    tw = d.textlength(vis, font=f_hint)
                    d.text((sx + (seg_w - tw) / 2, cyy - u(8)), vis, font=f_hint, fill=(255, 255, 255, 255 if on else 170))
                    self.menu_rects.append((f"lang:{code}", (sx, cyy - seg_h // 2, sx + seg_w, cyy + seg_h // 2)))
                y += row
                continue
            text(mx(u(46)), cyy - u(10), label, f_item, col)
            if key == "model":
                label_m = self._model_label()
                vis = get_display(label_m, base_dir="R") if _HEB.search(label_m) else label_m
                tw = d.textlength(vis, font=f_hint)
                bw, bh = tw + u(36), u(24)
                bx = mx(W - u(16)) - (0 if rtl else bw)
                d.rounded_rectangle((bx, cyy - bh // 2, bx + bw, cyy + bh // 2), radius=bh // 2, fill=SEG_OFF, outline=SEG_EDGE, width=S)
                ax = bx + u(13) if rtl else bx + bw - u(13)
                d.text((bx + (u(22) if rtl else u(10)), cyy - u(8)), vis, font=f_hint, fill=(236, 234, 255, 255))
                if self.model_open:  # open: points up
                    d.polygon([(ax - u(4), cyy + u(2)), (ax, cyy - u(3)), (ax + u(4), cyy + u(2))], fill=(170, 168, 210, 255))
                else:  # closed: points down, like a dropdown
                    d.polygon([(ax - u(4), cyy - u(2)), (ax, cyy + u(3)), (ax + u(4), cyy - u(2))], fill=(170, 168, 210, 255))
            elif key in ("auto", "voice", "hold"):
                on = {"auto": self.gate.autopilot, "voice": self.hub.voice, "hold": self.hub.hold_to_talk}[key]
                tw_, th_ = u(36), u(20)
                tx = mx(W - u(16)) - (0 if rtl else tw_)
                d.rounded_rectangle((tx, cyy - th_ // 2, tx + tw_, cyy + th_ // 2), radius=th_ // 2,
                                    fill=(CYAN + (255,)) if on else TOGGLE_OFF)
                kx = tx + (tw_ - th_ // 2 - u(2) if on else th_ // 2 + u(2))
                d.ellipse((kx - u(7), cyy - u(7), kx + u(7), cyy + u(7)), fill=(255, 255, 255, 255))
            elif hint:
                hf = _font(False, u(10.5))
                tw = d.textlength(hint, font=hf)
                hx = mx(W - u(16)) - (0 if rtl else tw)
                d.rounded_rectangle((hx - u(6), cyy - u(10), hx + tw + u(6), cyy + u(10)), radius=u(6),
                                    outline=(255, 255, 255, 40), width=S)
                d.text((hx, cyy - u(7)), hint, font=hf, fill=(170, 168, 210, 255))
            self.menu_rects.append((key, r0))
            y += row
        shape = Image.new("L", (W, H), 0)
        ImageDraw.Draw(shape).rounded_rectangle((0, 0, W - 1, H - 1), radius=u(18), fill=255)
        img = img.convert("RGBA")
        img.putalpha(shape)
        out = img.resize((W // S, H // S), Image.LANCZOS)
        self.menu_rects = [(key, tuple(v / S for v in r)) for key, r in self.menu_rects]
        # place it beside the orb, on the side with room
        l, t, r, b = self.wa
        mw, mh = out.size
        x = self.x - mw + round(18 * self.k) if self.x + self.px // 2 > (l + r) / 2 else self.x + self.px - round(18 * self.k)
        y = self.y + self.px // 2 - mh + round(20 * self.k)
        x, y = max(l + 4, min(r - mw - 4, x)), max(t + 4, min(b - mh - 4, y))
        self.menu.show(out, x, y)

    # ------------------------------------------------------------------ agent cursor
    # An original take on a "signature" agent cursor: it travels along a soft arc
    # (not a straight line), settles with a little spring, squishes and ripples on
    # the click, leaves a short fading trail and carries an "Updraft" name tag plus
    # the step it is about to do. Click-through, and never in Claude's screenshots.
    IDLE_HIDE_S = 6.0

    def glide_seconds(self, x: float, y: float) -> float:
        fx, fy = self.cur_pos or (x - 120 * self.k, y + 90 * self.k)
        dist = math.hypot(x - fx, y - fy)
        return max(0.24, min(0.55, 0.2 + dist / 2600))

    def point(self, x: int, y: int, label: str = "", danger: bool = False) -> float:
        """Thread-safe: glide the agent cursor to (x, y). Returns how long the glide takes."""
        dur = self.glide_seconds(x, y)
        self.cur_target = (float(x), float(y), label, danger, time.monotonic(), dur)
        return dur

    def _cursor_path(self, p: float):
        (fx, fy), (tx, ty), (cx1, cy1), (cx2, cy2) = self.cur_from, self.cur_to, self.cur_c1, self.cur_c2
        q = 1 - p
        x = q ** 3 * fx + 3 * q * q * p * cx1 + 3 * q * p * p * cx2 + p ** 3 * tx
        y = q ** 3 * fy + 3 * q * q * p * cy1 + 3 * q * p * p * cy2 + p ** 3 * ty
        return x, y

    def _cursor_tick(self, now: float) -> None:
        tgt = self.cur_target
        if not tgt:
            return
        x, y, label, danger, t_set, dur = tgt
        if t_set != self.cur_seen:  # a new target: plan an arc from where we are
            self.cur_seen = t_set
            fx, fy = self.cur_pos or (x - 120 * self.k, y + 90 * self.k)
            dx, dy = x - fx, y - fy
            dist = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / dist, dx / dist  # perpendicular: bow the path to one side
            bow = min(160 * self.k, dist * 0.25) * (1 if dx >= 0 else -1)
            self.cur_from, self.cur_to = (fx, fy), (x, y)
            self.cur_c1 = (fx + dx * 0.3 + nx * bow, fy + dy * 0.3 + ny * bow)
            self.cur_c2 = (fx + dx * 0.7 + nx * bow * 0.6, fy + dy * 0.7 + ny * bow * 0.6)
            self.cur_t0, self.cur_dur = now, dur
            self.cur_trail = []
        t = (now - self.cur_t0) / max(0.05, self.cur_dur)
        if t < 1:
            # ease-out with a small spring overshoot at the end
            e = 1 - (1 - t) ** 3
            e = e + math.sin(t * math.pi) * 0.04 * t
            cx, cy = self._cursor_path(min(1.0, e))
        else:
            cx, cy = self.cur_to
        self.cur_pos = (cx, cy)
        self.cur_trail = (self.cur_trail + [(cx, cy, now)])[-10:]
        since = now - self.cur_t0 - self.cur_dur  # time since arrival (= the click)
        alpha = 1.0
        if since > self.IDLE_HIDE_S:
            alpha = max(0.0, 1 - (since - self.IDLE_HIDE_S) / 0.6)
            if alpha <= 0:
                self.cursor.hide()
                self.cur_target = None
                self.cur_pos = None
                return
        moving = t < 1
        img, ox, oy = self._draw_cursor(label, danger, since, alpha, moving, cx, cy)
        self.cursor.show(img, round(ox), round(oy))

    def _cursor_sprite(self, danger: bool, squish: float):
        """The arrow with its glow, cached (squish quantized)."""
        key = (danger, round(squish, 2), self.k)
        cache = self.__dict__.setdefault("_sprites", {})
        if key in cache:
            return cache[key]
        k, S = self.k, 3
        u = lambda v: v * k * S  # noqa: E731
        col = HOT if danger else BLUE
        size = int(u(56))
        hx = hy = int(u(14))  # hotspot inside the sprite
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        ImageDraw.Draw(glow).polygon([(hx + u(2), hy + u(2)), (hx + u(4), hy + u(30)), (hx + u(24), hy + u(20))], fill=col + (150,))
        img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(u(6))))
        d = ImageDraw.Draw(img)
        sy = 1 - squish * 0.22  # squish: flatten a little, widen a little
        sx = 1 + squish * 0.12
        pts = [(0, 0), (0, 23.5), (6.3, 18), (10.4, 27), (14.2, 25.4), (10.2, 16.6), (17.8, 16.6)]
        outer = [(hx + u(px * sx), hy + u(py * sy)) for px, py in pts]
        d.polygon(outer, fill=(255, 255, 255, 255))
        # inner gradient body: violet -> signal (or hot)
        body = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        mask = Image.new("L", (size, size), 0)
        inner = [(hx + u((px * 0.8 + 1.7) * sx), hy + u((py * 0.8 + 2.9) * sy)) for px, py in pts]
        ImageDraw.Draw(mask).polygon(inner, fill=255)
        top, bot = ((221, 15, 107), (255, 90, 150)) if danger else ((90, 43, 255), (20, 196, 255))
        grad = Image.new("RGBA", (1, size))
        for yy in range(size):
            f = min(1.0, max(0.0, (yy - hy) / u(26)))
            grad.putpixel((0, yy), tuple(int(top[i] + (bot[i] - top[i]) * f) for i in range(3)) + (255,))
        body.paste(grad.resize((size, size)), (0, 0), mask)
        img = Image.alpha_composite(img, body)
        cache[key] = (img, hx, hy)
        return cache[key]

    def _draw_cursor(self, label: str, danger: bool, since: float, alpha: float, moving: bool, cx: float, cy: float):
        k, S = self.k, 3
        u = lambda v: v * k * S  # noqa: E731
        col = HOT if danger else BLUE
        squish = 0.0
        if 0 <= since < 0.18:
            squish = math.sin(since / 0.18 * math.pi)
        sprite, shx, shy = self._cursor_sprite(danger, squish)
        f_tag = _font(True, round(u(11)))
        f_lab = _font(False, round(u(11.5)))
        scratch = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
        vis = get_display(label, base_dir="R") if label and _HEB.search(label) else (label or "")
        tag = "Updraft"
        tw = scratch.textlength(tag, font=f_tag)
        lw = scratch.textlength(vis, font=f_lab) if vis else 0
        pad = u(60)  # room for ripple and trail around the hotspot
        W = int(pad * 2 + u(26) + tw + u(16) + (lw + u(22) if vis else 0) + u(10))
        H = int(pad * 2 + u(20))
        hx, hy = pad, pad
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        # fading trail while it travels
        if moving and len(self.cur_trail) > 1:
            n = len(self.cur_trail)
            for i, (tx, ty, _) in enumerate(self.cur_trail[:-1]):
                rx, ry = hx + (tx - cx) * S, hy + (ty - cy) * S
                if abs(rx - hx) > pad or abs(ry - hy) > pad:
                    continue
                r = u(1.2 + 2.6 * (i + 1) / n)
                d.ellipse((rx - r, ry - r, rx + r, ry + r), fill=col + (int(110 * (i + 1) / n),))
        # double ripple on the click
        for lag in (0.0, 0.12):
            q = (since - lag) / 0.55
            if 0 <= q < 1:
                r = u(6) + u(30) * (1 - (1 - q) ** 2)
                d.ellipse((hx - r, hy - r, hx + r, hy + r), outline=col + (int(200 * (1 - q)),), width=max(2, int(u(2 - q))))
        img.paste(sprite, (int(hx - shx), int(hy - shy)), sprite)
        d = ImageDraw.Draw(img)
        # name tag + what it is about to do
        x0, y0 = hx + u(22), hy + u(26)
        th = u(22)
        tag_w = tw + u(16)
        d.rounded_rectangle((x0, y0, x0 + tag_w, y0 + th), radius=th / 2, fill=col + (255,))
        d.text((x0 + u(8), y0 + u(4)), tag, font=f_tag, fill=(255, 255, 255, 255))
        if vis:
            lx = x0 + tag_w + u(6)
            d.rounded_rectangle((lx, y0, lx + lw + u(20), y0 + th), radius=th / 2, fill=(16, 13, 44, 235),
                                outline=(255, 255, 255, 40), width=max(1, int(u(1))))
            d.text((lx + u(10), y0 + u(4)), vis, font=f_lab, fill=(236, 234, 255, 255))
        img = img.resize((max(1, W // S), max(1, H // S)), Image.LANCZOS)
        if alpha < 1:
            img.putalpha(img.getchannel("A").point(lambda v: int(v * alpha)))
        return img, cx - hx / S, cy - hy / S

    def _model_options(self) -> list[dict]:
        """What the active brain's CLI offers this account, after a "default" entry (the CLI's own choice)."""
        h = self.hub
        kind = h.brain_kind
        used = h.model_in_use.get(kind)
        default = self.T("a_default") + (f" · {_short_model(used)}" if used and not h.brain_models.get(kind) else "")
        return [{"id": None, "name": default}] + list((h.accounts.get(kind) or {}).get("models") or [])

    def _model_label(self) -> str:
        """The model the active brain uses: the one picked, else the CLI's default (named when known)."""
        h = self.hub
        kind = h.brain_kind
        chosen = h.brain_models.get(kind)
        names = {m["id"]: m["name"] for m in (h.accounts.get(kind) or {}).get("models") or []}
        if chosen:
            return names.get(chosen, chosen)
        used = h.model_in_use.get(kind)
        if used:
            return f"{self.T('a_default')} · {_short_model(used)}"
        return self.T("a_default")

    def _account_row(self, d, key, y, arow, W, u, rtl, mx, text, f_hint) -> None:
        """One compact row per subscription: status dot, name, then usage left or a sign-in button."""
        kind = key.split(":", 1)[1]
        info = self.hub.accounts.get(kind) or {}
        signed = info.get("signed_in")
        r0 = (u(6), y + u(1), W - u(6), y + arow - u(1))
        if self.menu_hover == key:
            d.rounded_rectangle(r0, radius=u(10), fill=(90, 43, 255, 70))
        cyy = y + arow // 2
        dot = (52, 211, 153) if signed else ((221, 15, 107) if signed is False else (120, 118, 160))
        d.ellipse((mx(u(26)) - u(4), cyy - u(4), mx(u(26)) + u(4), cyy + u(4)), fill=dot + (255,))
        name = {"claude": "Claude", "chatgpt": "ChatGPT", "gemini": "Gemini"}[kind]
        active = self.hub.brain_kind == kind
        f_name = _font(active, u(12.5))
        text(mx(u(46)), cyy - u(8), name, f_name, (236, 234, 255, 255) if active else (190, 188, 225, 255))
        # the plan, right after the name ("Pro", "Free"), or "signed out" in pink
        nw = d.textlength(name, font=f_name)
        sub = self.T("a_out") if signed is False else (str(info.get("plan") or "").title())
        if sub:
            text(mx(u(46) + nw + u(6)), cyy - u(6), sub, _font(False, u(10)),
                 (255, 120, 160, 255) if signed is False else (130, 128, 180, 255))
        right = mx(W - u(16))
        if signed is False:
            label = self.T("a_install" if info.get("installed") is False else "a_signin")
            vis = get_display(label, base_dir="R") if _HEB.search(label) else label
            tw = d.textlength(vis, font=f_hint)
            bw, bh = tw + u(20), u(22)
            bx = right - (0 if rtl else bw)
            d.rounded_rectangle((bx, cyy - bh // 2, bx + bw, cyy + bh // 2), radius=bh // 2, fill=(90, 43, 255, 255))
            d.text((bx + u(10), cyy - u(8)), vis, font=f_hint, fill=(255, 255, 255, 255))
        else:
            wins = (info.get("windows") or [])[:2]
            if wins:
                if rtl:
                    of = {"5h": "מ-5 שעות", "week": "מהשבוע", "month": "מהחודש", "day": "מהיום"}
                    label = "נשאר " + " · ".join(f"{max(0, 100 - int(w['used']))}% {of.get(w['label'], w['label'])}" for w in wins)
                else:
                    label = " · ".join(f"{max(0, 100 - int(w['used']))}% of {w['label']}" for w in wins) + " left"
                hot = any(int(w["used"]) >= 80 for w in wins)
                col = (255, 120, 160, 255) if hot else (170, 168, 210, 255)
            else:
                label = self.T("a_first" if (signed and kind == "claude") else ("a_ok" if signed else "a_checking"))
                col = (150, 148, 200, 255)
            text(right, cyy - u(7), label, _font(False, u(10.5)), col, anchor_end=True)
        self.menu_rects.append((key, r0))

    def _menu_hit(self, cx: int, cy: int) -> str | None:
        for key, (x0, y0, x1, y1) in self.menu_rects:
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                return key
        return None

    def _menu_click(self, key: str | None) -> None:
        h = self.hub
        if key is None:
            return
        if key.startswith("brain:"):
            kind = key.split(":", 1)[1]
            if kind != h.brain_kind and h.on_brain_switch is not None:
                h.brain_kind = kind
                self._save_pos()
                h.on_brain_switch(kind)
            h.bump()
            self._render_menu()
            return
        if key == "model":  # open or close the list of models
            self.model_open = not self.model_open
            self._render_menu()
            return
        if key.startswith("mopt:"):
            kind, mid = h.brain_kind, key.split(":", 1)[1] or None
            self.model_open = False
            if h.brain_models.get(kind) != mid:
                h.brain_models[kind] = mid
                self._save_pos()
                if h.on_brain_switch is not None:
                    h.on_brain_switch(kind)  # restart the same brain with the chosen model
            h.bump()
            self._render_menu()
            return
        if key.startswith("acct:"):
            from .accounts import open_login, refresh
            kind = key.split(":", 1)[1]
            info = h.accounts.get(kind) or {}
            if info.get("signed_in") is False:
                what = open_login(h, kind)
                h.event("policy", f"opened {what}")
                self._close_menu()
            else:
                refresh(h, (kind,), force=True)
            return
        if key.startswith("vgender:"):
            h.voice_gender = key.split(":", 1)[1]
            self._save_pos()
            h.bump()
            self._render_menu()
            return
        if key.startswith("lang:"):
            h.lang = key.split(":", 1)[1]
            h.bump()
            self._render_menu()  # stay open so the switch is visible
            return
        if key == "voice":
            h.voice = not h.voice
            h.bump()
            self._render_menu()
            return
        if key == "hold":
            h.hold_to_talk = not h.hold_to_talk
            if h.hold_to_talk:
                h.listening = False  # from now on the mic opens only while the keys are held
            self._save_pos()
            h.event("policy", f"hold {MIC_KEY} to talk" if h.hold_to_talk else f"click or {MIC_KEY} to talk")
            h.bump()
            self._render_menu()
            return
        if key == "auto":
            self.gate.autopilot = not self.gate.autopilot
            h.event("policy", "autopilot on" if self.gate.autopilot else "approve every step")
            self._render_menu()
            return
        self._close_menu()
        if key == "talk":
            self._toggle_listen()
        elif key in ("stop", "cancel"):
            self.stop_all()
        elif key == "room":
            webbrowser.open(self.room_url)
        elif key == "quit":
            h.quit = True
            h.bump()

    def stop_all(self) -> None:
        self.hub.listening = False
        self.gate.stop()
        self.gate.deny()
        if self.hub.on_interrupt:
            self.hub.on_interrupt()
        self.hub.event("stop", "■ STOP")
        self.hub.set_status("■ STOPPED", working=False)

    # ------------------------------------------------------------------ state
    def _state(self) -> str:
        h = self.hub
        if h.pending is not None:
            return "pending"
        if h.listening:
            return "listening"
        if h.brain in ("thinking", "starting"):
            return "thinking"
        if h.brain == "error" or (self.gate.stopped and h.brain != "thinking"):
            return "alert"
        return "idle"

    def _frame(self) -> None:
        h = self.hub
        now = time.monotonic()
        if self.menu_open:
            sig = repr(sorted(h.accounts.items()))
            if sig != getattr(self, "_acct_sig", None):
                self._acct_sig = sig
                self._render_menu()
        if self.last_brain == "thinking" and h.brain == "ready":
            self.pop_until = now + 0.5
            self.answer_until = now + 14
        self.last_brain = h.brain
        lv = float(getattr(h, "level", 0.0) or 0.0)
        self.levels = self.levels[1:] + [lv if h.listening else lv * 0.0]
        if self.hold_from is not None:
            need = 1.2 if (h.pending is not None and h.pending.irreversible) else 0.45
            if now - self.hold_from >= need:
                self.hold_from = None
                self.press = None
                self._release_capture()
                try:
                    self.gate.authorize(confirm_irreversible=True)
                    h.event("approve", "✓ approved on the orb")
                except GateError as e:
                    h.event("error", str(e))
        if self.menu_open:
            if self._esc_down():
                self._close_menu()
            elif self._buttons_down():
                gx, gy = self._cursor_pos()
                mx0, my0 = self.menu.pos
                mw, mh = self.menu.size
                in_menu = mx0 <= gx <= mx0 + mw and my0 <= gy <= my0 + mh
                in_orb = self.x <= gx <= self.x + self.px and self.y <= gy <= self.y + self.px
                if not in_menu and not in_orb:
                    self._close_menu()
        self._cursor_tick(now)
        self.orb.show(self._draw_orb(now), self.x, self.y)
        self._update_bubble(now)

    # ------------------------------------------------------------------ drawing
    def _base(self, key, fn):
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]

    def _draw_orb(self, now: float) -> Image.Image:
        k, ss = self.k, self.ss
        N = self.px * ss
        c = N / 2
        r = self.D / 2 * k * ss
        state = self._state()
        t = now - self.t0
        img = Image.new("RGBA", (N, N), (0, 0, 0, 0))

        # glow
        glow_col = {"idle": UV, "listening": CYAN, "thinking": BLUE, "pending": HOT, "alert": HOT}[state]
        breath = 0.55 + 0.25 * math.sin(t * 2.0)
        if state == "listening":
            breath = 0.55 + min(1.0, max(self.levels[-6:]) * 1.6) * 0.45
        elif state == "pending":
            breath = 0.6 + 0.4 * (0.5 + 0.5 * math.sin(t * 5))

        def mk_glow():
            g = Image.new("L", (N, N), 0)
            ImageDraw.Draw(g).ellipse((c - r * 1.18, c - r * 1.18, c + r * 1.18, c + r * 1.18), fill=255)
            return g.filter(ImageFilter.GaussianBlur(r * 0.32))
        glow = self._base(("glow", N), mk_glow)
        a = glow.point(lambda v: int(v * breath * 0.85))
        img.paste(Image.new("RGBA", (N, N), glow_col + (255,)), (0, 0), a)

        # body
        def mk_body():
            b = Image.new("RGBA", (N, N), (0, 0, 0, 0))
            d = ImageDraw.Draw(b)
            for i in range(24):
                f = i / 23
                rr = r * (1 - f * 0.96)
                col = tuple(int(INK2[j] * (1 - f) + INK[j] * f) for j in range(3))
                off = r * 0.18 * f
                d.ellipse((c - rr - off * 0.6, c - rr - off, c + rr - off * 0.6, c + rr - off), fill=col + (255,))
            mask = Image.new("L", (N, N), 0)
            ImageDraw.Draw(mask).ellipse((c - r, c - r, c + r, c + r), fill=255)
            b.putalpha(mask)
            return b
        img.alpha_composite(self._base(("body", N), mk_body))

        d = ImageDraw.Draw(img)
        w = max(2, round(2.6 * k * ss))

        # ring
        def mk_ring():
            ring = Image.new("RGBA", (N, N), (0, 0, 0, 0))
            rd = ImageDraw.Draw(ring)
            cols = [UV, BLUE, CYAN, VIO, UV]
            for deg in range(0, 360, 2):
                f = deg / 360 * 4
                i = int(f)
                u = f - i
                col = tuple(int(cols[i][j] * (1 - u) + cols[i + 1][j] * u) for j in range(3))
                rd.arc((c - r, c - r, c + r, c + r), deg, deg + 3, fill=col + (255,), width=w)
            return ring
        if state in ("idle", "thinking"):
            speed = 40 if state == "idle" else 300
            ring = self._base(("ring", N), mk_ring).rotate(-(t * speed) % 360, resample=Image.BICUBIC, center=(c, c))
            if state == "thinking":
                m = Image.new("L", (N, N), 0)
                a0 = (t * 420) % 360
                ImageDraw.Draw(m).pieslice((0, 0, N, N), a0, a0 + 250, fill=255)
                ring.putalpha(ImageChops.multiply(ring.getchannel("A"), m))
            img.alpha_composite(ring)
        elif state == "listening":
            n = len(self.levels)
            for i, lv in enumerate(self.levels):
                ang = -math.pi / 2 + i / n * math.tau
                ln = r * (0.10 + min(1.0, lv * 1.8) * 0.42)
                x0, y0 = c + math.cos(ang) * (r + w), c + math.sin(ang) * (r + w)
                x1, y1 = c + math.cos(ang) * (r + w + ln), c + math.sin(ang) * (r + w + ln)
                d.line((x0, y0, x1, y1), fill=CYAN + (235,), width=max(2, round(2.2 * k * ss)))
            d.ellipse((c - r, c - r, c + r, c + r), outline=CYAN + (255,), width=w)
        elif state in ("pending", "alert"):
            d.ellipse((c - r, c - r, c + r, c + r), outline=HOT + (255,), width=w)
            if self.hold_from is not None:
                need = 1.2 if (self.hub.pending is not None and self.hub.pending.irreversible) else 0.45
                p = min(1.0, (now - self.hold_from) / need)
                rr = r + w * 2.2
                d.arc((c - rr, c - rr, c + rr, c + rr), -90, -90 + 360 * p, fill=(255, 255, 255, 255), width=w * 2)

        # glyph
        g = r * 0.36
        white = (255, 255, 255, 255)
        if state == "thinking":
            for i in range(3):
                ph = math.sin(t * 6 - i * 0.7)
                yy = c - ph * r * 0.08
                xx = c + (i - 1) * r * 0.32
                rr = r * (0.085 + 0.02 * (ph + 1) / 2)
                d.ellipse((xx - rr, yy - rr, xx + rr, yy + rr), fill=white)
        elif state == "pending":
            lw = max(2, round(3 * k * ss))
            d.line((c - g * 0.75, c + g * 0.05, c - g * 0.15, c + g * 0.6, c + g * 0.85, c - g * 0.55), fill=white, width=lw, joint="curve")
        elif state == "alert":
            lw = max(2, round(3 * k * ss))
            d.rounded_rectangle((c - g * 0.5, c - g * 0.5, c + g * 0.5, c + g * 0.5), radius=g * 0.15, fill=white)
        else:
            lw = max(2, round(2.4 * k * ss))
            mw, mh = g * 0.62, g * 1.15
            d.rounded_rectangle((c - mw / 2, c - mh * 0.75, c + mw / 2, c + mh * 0.25), radius=mw / 2,
                                outline=white, width=lw, fill=white if state == "listening" else None)
            d.arc((c - g * 0.62, c - g * 0.75, c + g * 0.62, c + g * 0.62), 20, 160, fill=white, width=lw)
            d.line((c, c + g * 0.62, c, c + g * 0.95), fill=white, width=lw)

        out = img.resize((self.px, self.px), Image.LANCZOS)
        if now < self.pop_until:  # a little hop when a task finishes
            s = 1 + 0.12 * math.sin((1 - (self.pop_until - now) / 0.5) * math.pi)
            big = out.resize((round(self.px * s),) * 2, Image.LANCZOS)
            o = (big.width - self.px) // 2
            out = big.crop((o, o, o + self.px, o + self.px))
        return out

    # ------------------------------------------------------------------ bubble
    def _bubble_content(self, now: float):
        h = self.hub
        state = self._state()
        if state == "pending":
            p = h.pending
            lines = [a.replace(" [IRREVERSIBLE]", "") for a in p.actions[:3]]
            return ("pending", self.T("need"), p.comment or "", lines, self.T("hold"))
        if state == "listening":
            heard = (getattr(h, "heard", "") or "").strip()
            return ("listening", self.T("listening"), heard or self.T("speak"), [], self.T("pause") if heard else "")
        if state == "thinking":
            last_you = next((x["text"] for x in reversed(h.says) if x["kind"] == "you"), "")
            return ("thinking", h.caption or self.T("thinking"), last_you, [], "")
        last = h.says[-1] if h.says else None
        if last and last["kind"] in ("answer", "error") and last["t"] > self.dismissed_t and now < self.answer_until:
            return ("answer" if last["kind"] == "answer" else "alert", "", last["text"], [], "")
        if state == "alert" and h.brain == "error" and last and last["t"] > self.dismissed_t:
            return ("alert", "", last["text"], [], "")
        if now < self.hello_until:
            return ("hello", "", self.T("hello_hold" if self.hub.hold_to_talk else "hello"), [], "")
        return None

    def _update_bubble(self, now: float) -> None:
        content = self._bubble_content(now)
        if content is None:
            self._bubble_sig = None
            self.bubble.hide()
            return
        sig = (content, self.x, self.y, self.hub.lang)
        if sig == self._bubble_sig and self.bubble.visible:
            return
        self._bubble_sig = sig
        img = self._draw_bubble(*content)
        bx, by = self._bubble_pos(img.size)
        self.bubble.show(img, bx, by)

    def _bubble_pos(self, size) -> tuple[int, int]:
        bw, bh = size
        l, t, r, b = self.wa
        cx, cy = self.x + self.px // 2, self.y + self.px // 2
        gap = round(2 * self.k)
        if cx > (l + r) / 2:
            x = self.x - bw + round(14 * self.k) - gap
        else:
            x = self.x + self.px - round(14 * self.k) + gap
        y = cy - bh // 2
        y = max(t + 4, min(b - bh - 4, y))
        return x, y

    def _wrap(self, text: str, font, maxw: int, draw) -> list[str]:
        out = []
        for para in text.split("\n"):
            words, line = para.split(" "), ""
            for wd in words:
                cand = (line + " " + wd).strip()
                if draw.textlength(cand, font=font) <= maxw or not line:
                    line = cand
                else:
                    out.append(line)
                    line = wd
            out.append(line)
        return out

    def _draw_bubble(self, kind, title, body, lines, foot) -> Image.Image:
        k = self.k
        S = 2
        pad = round(14 * k) * S
        maxw = round(300 * k) * S
        f_title = _font(True, round(12.5 * k * S))
        f_body = _font(kind in ("thinking",), round(15 * k * S))
        f_mono = ImageFont.truetype(str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "consola.ttf"), round(11.5 * k * S)) \
            if (Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "consola.ttf").is_file() else f_title
        f_foot = _font(False, round(11.5 * k * S))
        scratch = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        body = re.sub(r"\*\*(.+?)\*\*", r"\1", body or "")
        body = re.sub(r"^\s*[-*]\s+", "• ", body, flags=re.M)
        allb = self._wrap(body, f_body, maxw, scratch) if body else []
        if kind == "listening" and len(allb) > 6:  # long dictation: show the latest words
            blines = ["…" + allb[-6]] + allb[-5:]
        else:
            blines = allb[:9]
            if len(allb) > 9:
                blines[-1] = blines[-1][: max(0, len(blines[-1]) - 1)] + "…"
        flines = self._wrap(foot, f_foot, maxw, scratch) if foot else []
        rows = []
        if title:
            rows.append(("title", title, f_title))
        rows += [("body", ln, f_body) for ln in blines]
        rows += [("mono", ln[:48], f_mono) for ln in lines]
        rows += [("foot", ln, f_foot) for ln in flines]
        def lh(f):
            return round(f.size * 1.42)
        width = 0
        for kind_r, txt, f in rows:
            vis = get_display(txt, base_dir="R") if _HEB.search(txt) else txt
            width = max(width, scratch.textlength(vis, font=f))
        W = int(min(maxw, width) + pad * 2)
        H = int(sum(lh(f) for _, _, f in rows) + pad * 2 - (rows and lh(rows[-1][2]) * 0.18 or 0))
        W = max(W, round(120 * k) * S)
        img = Image.new("RGB", (W, H), PANEL)  # solid, like the menu: nothing behind shows through
        d = ImageDraw.Draw(img, "RGBA")
        accent = {"pending": HOT, "listening": CYAN, "thinking": BLUE, "alert": HOT}.get(kind, UV)
        rad = round(18 * k) * S
        d.rounded_rectangle((0, 0, W - 1, H - 1), radius=rad, fill=PANEL, outline=(255, 255, 255, 34), width=S)
        y = pad
        rtl_default = self.hub.lang == "he"
        for kind_r, txt, f in rows:
            is_rtl = bool(_HEB.search(txt)) or (rtl_default and kind_r in ("title", "foot") and not txt.isascii())
            vis = get_display(txt, base_dir="R") if _HEB.search(txt) else txt
            col = {"title": accent + (255,), "body": (244, 243, 255, 255), "mono": (200, 198, 235, 255),
                   "foot": (190, 188, 225, 255)}[kind_r]
            if kind_r == "title" and kind == "thinking":
                col = (255, 255, 255, 255)
            tw = d.textlength(vis, font=f)
            x = W - pad - tw if (is_rtl and kind_r != "mono") else pad
            d.text((x, y), vis, font=f, fill=col)
            y += lh(f)
        shape = Image.new("L", (W, H), 0)
        ImageDraw.Draw(shape).rounded_rectangle((0, 0, W - 1, H - 1), radius=rad, fill=255)
        img = img.convert("RGBA")
        img.putalpha(shape)
        return img.resize((W // S, H // S), Image.LANCZOS)


def work_area() -> tuple[int, int, int, int]:
    if IS_MAC:
        from .desktop.mac import work_area as mac_work_area
        return mac_work_area()
    r = wintypes.RECT()
    user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
    return r.left, r.top, r.right, r.bottom


def system_scale() -> float:
    if IS_MAC:
        from .desktop.mac import scale
        return scale()
    try:
        return user32.GetDpiForSystem() / 96.0
    except Exception:
        return 1.0
