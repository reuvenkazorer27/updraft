"""The floating companion as a chromeless Microsoft Edge app window.

Same HTML design system as the panel, but pinned: always on top, top-right,
no title bar, not in the taskbar, and excluded from screen capture so it
never appears in the screenshots Claude sees. A dedicated Edge profile keeps
it a separate process we can close when the server exits."""
from __future__ import annotations

import atexit
import ctypes
import os
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path

from .hub import HOME

TITLE_PREFIX = "updraft · companion"
W, H = 400, 640  # CSS px

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32")
gdi32.CreateRoundRectRgn.restype = ctypes.c_void_p
user32.SetWindowRgn.argtypes = (wintypes.HWND, ctypes.c_void_p, wintypes.BOOL)
GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_CAPTION, WS_THICKFRAME, WS_SYSMENU = 0x00C00000, 0x00040000, 0x00080000
WS_MINIMIZEBOX, WS_MAXIMIZEBOX = 0x00020000, 0x00010000
WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = 0x80, 0x40000, 0x08000000
HWND_TOPMOST = wintypes.HWND(-1)
SWP_FRAMECHANGED, SWP_SHOWWINDOW, SWP_NOACTIVATE = 0x20, 0x40, 0x10

_GetLong = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
_SetLong = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
_GetLong.restype = ctypes.c_ssize_t
_GetLong.argtypes = (wintypes.HWND, ctypes.c_int)
_SetLong.restype = ctypes.c_ssize_t
_SetLong.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT)


def find_edge() -> str | None:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.is_file():
                return str(p)
    return None


_BIDI_MARKS = {c: None for c in (0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069)}


def _find_window(prefix: str):
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        n = user32.GetWindowTextLengthW(h)
        b = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(h, b, n + 1)
        title = b.value.translate(_BIDI_MARKS)
        if title.startswith(prefix) and user32.IsWindowVisible(h):
            found.append(h)
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else None


def _rect(h) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _render_child(h):
    """Screen rect of the page area (Chromium's render widget), or None."""
    hits = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(c, _):
        b = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(c, b, 64)
        if b.value == "Chrome_RenderWidgetHostHWND":
            hits.append(_rect(c))
        return True

    user32.EnumChildWindows(h, cb, 0)
    hits = [r for r in hits if r[2] - r[0] > 50 and r[3] - r[1] > 50]
    return max(hits, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])) if hits else None


class EdgeCompanion:
    """A pinned, chromeless Edge app window. anchor 'top-right' is the approval
    companion; 'top-center' is the live voice pill, whose visible height
    follows its content (set_visible_height) so clicks outside the pill and
    its cards fall through to the apps below."""

    def __init__(self, url: str, primary_rect: tuple[int, int, int, int], *, title_prefix: str = TITLE_PREFIX,
                 size: tuple[int, int] = (W, H), anchor: str = "top-right", profile: str = "edge-companion",
                 margin: int = 24, radius: int = 22, mic: bool = False) -> None:
        self.url = url
        self.prect = primary_rect
        self.title_prefix = title_prefix
        self.w, self.h = size
        self.anchor = anchor
        self.profile = profile
        self.margin = margin
        self.radius = radius
        self.mic = mic
        self.visible_h = self.h
        self.visible_w = self.w
        self.activatable = False
        self.proc: subprocess.Popen | None = None
        self.hwnd = None
        self.clipped = False
        self._page = None
        self._lock = threading.Lock()

    def _pos(self, cw: int, scale: float) -> tuple[int, int]:
        pl, pt, pw, ph = self.prect
        m = round(self.margin * scale)
        if self.anchor == "hidden":
            return -12000, -12000
        if self.anchor == "top-center":
            return pl + (pw - cw) // 2, pt + m
        return pl + pw - cw - m, pt + m

    def start(self) -> bool:
        edge = find_edge()
        if not edge:
            return False
        profile = HOME / self.profile
        profile.mkdir(parents=True, exist_ok=True)
        x, y = self._pos(self.w, 1.0)
        args = [edge, f"--app={self.url}", f"--user-data-dir={profile}", f"--window-size={self.w},{self.h}",
                f"--window-position={x},{y}", "--no-first-run", "--no-default-browser-check",
                "--disable-features=Translate,msEdgeSidebarV2" + (",CalculateNativeWinOcclusion" if self.anchor == "hidden" else ""),
                "--disable-sync", "--hide-crash-restore-bubble",
                "--autoplay-policy=no-user-gesture-required"]
        if self.anchor == "hidden":
            # an off-screen engine page: keep it running at full speed
            args += ["--disable-background-timer-throttling",
                     "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"]
        if self.mic:
            # this profile only ever opens our own loopback page: let it use the
            # microphone without Edge's permission bubble
            args.append("--use-fake-ui-for-media-stream")
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        atexit.register(self.close)
        threading.Thread(target=self._pin, daemon=True, name="updraft-companion-pin").start()
        return True

    def _pin(self) -> None:
        for _ in range(150):  # up to ~15 s for Edge to open the page
            h = _find_window(self.title_prefix)
            if h:
                self.hwnd = h
                break
            time.sleep(0.1)
        if not self.hwnd:
            return
        time.sleep(1.0)  # Edge restores its own bounds right after the page loads
        want = None
        while user32.IsWindow(self.hwnd):
            try:
                if want is None or not self.clipped or _rect(self.hwnd) != want:
                    with self._lock:
                        want = self._apply(self.hwnd)
            except Exception:
                pass
            time.sleep(1.5)

    def _scale(self, h) -> float:
        try:
            return user32.GetDpiForWindow(h) / 96.0
        except Exception:
            return 1.0

    def _style(self, h) -> None:
        ex = _GetLong(h, GWL_EXSTYLE)
        ex = (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        if self.activatable or os.environ.get("UPDRAFT_COMPANION_ACTIVATES"):
            ex &= ~WS_EX_NOACTIVATE
        else:
            ex |= WS_EX_NOACTIVATE  # clicking it leaves your app in front
        _SetLong(h, GWL_EXSTYLE, ex)

    def _apply(self, h):
        """Pin, size and clip the window. Returns the window rect we set."""
        self._style(h)
        if self.anchor == "hidden":
            user32.SetWindowPos(h, None, -12000, -12000, self.w, self.h, SWP_NOACTIVATE | 0x4)  # NOZORDER
            self.clipped = True
            return _rect(h)
        if not os.environ.get("UPDRAFT_SHOW_IN_CAPTURE"):
            user32.SetWindowDisplayAffinity(h, 0x11)  # WDA_EXCLUDEFROMCAPTURE
        scale = self._scale(h)
        cw, ch = round(self.w * scale), round(self.h * scale)
        x0, y0 = self._pos(cw, scale)
        page = _render_child(h)
        self.clipped = bool(page)
        if not page:
            user32.SetWindowPos(h, HWND_TOPMOST, x0, y0, cw, ch, SWP_SHOWWINDOW | SWP_NOACTIVATE)
            return _rect(h)
        # Edge draws its own title bar and frame inside the window: size the
        # window so the PAGE is exactly w x h, then clip to the page area so
        # only the design shows. Several passes, because the inner frame
        # changes once the window is resized.
        for _ in range(3):
            wl, wt, wr, wb = _rect(h)
            l, t, r, b = page
            ox, oy = l - wl, t - wt
            extra_w, extra_h = (wr - wl) - (r - l), (wb - wt) - (b - t)
            x = x0 - ox
            y = max(self.prect[1], y0 - oy)  # Windows clamps windows that start above the screen
            user32.SetWindowPos(h, HWND_TOPMOST, x, y, cw + extra_w, ch + extra_h, SWP_SHOWWINDOW | SWP_NOACTIVATE)
            time.sleep(0.3)
            page = _render_child(h) or page
            if (page[2] - page[0], page[3] - page[1]) == (cw, ch):
                break
        self._page = page
        self._clip(h, scale)
        return _rect(h)

    def _clip(self, h, scale: float) -> None:
        if not self._page:
            return
        wl, wt, _, _ = _rect(h)
        l, t, r, b = self._page
        vis = min(b - t, max(10, round(self.visible_h * scale)))
        vw = min(r - l, max(40, round(self.visible_w * scale)))
        x0 = l - wl + ((r - l) - vw) // 2 if self.anchor == "top-center" else l - wl
        rad = round(self.radius * scale)
        rgn = gdi32.CreateRoundRectRgn(x0, t - wt, x0 + vw + 1, t - wt + vis + 1, rad, rad)
        user32.SetWindowRgn(h, rgn, True)

    def set_visible_height(self, css_px: int, css_w: int | None = None) -> None:
        """The page reports how big its content is; show only that much."""
        self.visible_h = max(40, min(self.h, int(css_px)))
        if css_w:
            self.visible_w = max(80, min(self.w, int(css_w)))
        h = self.hwnd
        if h and self._page:
            with self._lock:
                self._clip(h, self._scale(h))

    def set_activatable(self, on: bool) -> None:
        """Let the window take keyboard focus (to type in it), or give it back."""
        self.activatable = bool(on)
        h = self.hwnd
        if not h:
            return
        with self._lock:
            self._style(h)
            if on:
                # the foreground lock allows this right after the user's own click on us
                user32.SetForegroundWindow(h)

    def close(self) -> None:
        h = self.hwnd or _find_window(self.title_prefix)
        if h:
            user32.PostMessageW(h, 0x0010, 0, 0)  # WM_CLOSE: Edge may hand off to another process
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
