"""A small virtual desktop: a notes app with a "New note" button, a star
toggle, a text area and a "Send" button, rendered with real Hebrew glyphs.
Lets the whole protocol (preview -> approve -> execute) run with no screen
access, for tests and for trying the tool safely."""
from __future__ import annotations

import threading
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..actions import Action
from ..render import visual
from .base import Element, Monitor, WindowInfo

W, H = 1600, 1000
BTN_NEW = (120, 80, 360, 168)
BTN_STAR = (1380, 80, 1492, 168)
BTN_SEND = (1180, 80, 1350, 168)
TEXT = (120, 240, 1492, 920)
FONT_PATH = Path(__file__).resolve().parent.parent / "assets" / "NotoSansHebrew.ttf"


def _inside(x: int, y: int, r: tuple[int, int, int, int]) -> bool:
    return r[0] <= x < r[2] and r[1] <= y < r[3]


def _is_rtl(s: str) -> bool:
    return any("֐" <= c <= "׿" for c in s)


class MockDesktop:
    name = "mock"
    real = False

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.note_created = False
        self.note_text = ""
        self.starred = False
        self.sent = False
        self.focused = False
        self.cursor_pos = (W // 2, H // 2)
        self.applied: list[str] = []
        self._font = ImageFont.truetype(str(FONT_PATH), 34)
        self._font_small = ImageFont.truetype(str(FONT_PATH), 28)

    # --- Desktop protocol ---------------------------------------------------
    def monitors(self) -> list[Monitor]:
        return [Monitor(1, 0, 0, W, H, primary=True)]

    def capture(self, left: int, top: int, width: int, height: int) -> Image.Image:
        return self.render().crop((left, top, left + width, top + height))

    def window_at(self, x: int, y: int) -> WindowInfo | None:
        return self.foreground()

    def foreground(self) -> WindowInfo | None:
        return WindowInfo("w1", "Notes (virtual desktop)", "notes.exe", (0, 0, W, H))

    def list_windows(self) -> list[WindowInfo]:
        return [self.foreground()]  # type: ignore[list-item]

    def focus(self, window_id: str) -> WindowInfo:
        if window_id != "w1":
            raise RuntimeError(f"no window {window_id}")
        return self.foreground()  # type: ignore[return-value]

    def elements(self, window_id, max_elements):
        els = [
            Element("button", "פתק חדש / New note", BTN_NEW),
            Element("button", "שלח / Send", BTN_SEND, enabled=self.note_created),
            Element("button", "כוכב / Star", BTN_STAR, enabled=self.note_created),
            Element("edit", "Note text", TEXT, value=self.note_text, enabled=self.note_created),
        ]
        return self.foreground(), els[:max_elements]

    def apps(self) -> list:
        from ..apps import App

        return [App("Notes", "mock.notes"), App("מחשבון", "mock.calc"), App("Windows PowerShell", "x\\powershell.exe")]

    def launch(self, name: str, app_id: str):
        self.applied.append(f"launch {name}")
        return self.foreground()

    def open_url(self, url: str):
        self.applied.append(f"open_url {url}")
        return self.foreground()

    def focused_is_password(self) -> bool:
        return False

    def cursor(self) -> tuple[int, int]:
        return self.cursor_pos

    def apply(self, a: Action) -> None:
        with self.lock:
            self.applied.append(a.describe())
            x, y = a.sx, a.sy
            if a.type == "mouse_move":
                self.cursor_pos = (x, y)
            elif a.type in ("click", "double_click"):
                self.cursor_pos = (x, y)
                if _inside(x, y, BTN_NEW):
                    self.note_created = True
                elif _inside(x, y, BTN_STAR) and self.note_created:
                    self.starred = not self.starred
                elif _inside(x, y, BTN_SEND) and self.note_created:
                    self.sent = True
                self.focused = self.note_created and _inside(x, y, TEXT)
            elif a.type == "type" and self.focused:
                self.note_text += a.text or ""
            elif a.type == "key" and self.focused:
                if a.key == "enter":
                    self.note_text += "\n"
                elif a.key == "backspace":
                    self.note_text = self.note_text[:-1]

    # --- rendering ----------------------------------------------------------
    def render(self) -> Image.Image:
        img = Image.new("RGB", (W, H), (14, 18, 38))
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, W, 48), fill=(28, 34, 66))
        d.text((24, 6), "Notes  ·  virtual desktop", font=self._font_small, fill=(200, 210, 255))
        d.rounded_rectangle(BTN_NEW, 16, fill=(255, 214, 10))
        d.text((150, 100), visual("+  פתק חדש"), font=self._font, fill=(10, 12, 30))
        send_fill = (255, 77, 109) if self.note_created else (70, 74, 100)
        d.rounded_rectangle(BTN_SEND, 16, fill=send_fill)
        d.text((1210, 100), visual("שלח Send"), font=self._font, fill=(255, 255, 255))
        star = (255, 214, 10) if self.starred else (110, 116, 150)
        d.rounded_rectangle(BTN_STAR, 16, outline=star, width=4)
        cx, cy, R, r = 1436, 124, 30, 12
        import math
        pts = [(cx + (R if i % 2 == 0 else r) * math.sin(i * math.pi / 5),
                cy - (R if i % 2 == 0 else r) * math.cos(i * math.pi / 5)) for i in range(10)]
        d.polygon(pts, fill=star if self.starred else None, outline=star, width=3)
        if self.sent:
            d.text((420, 100), visual("נשלח / sent"), font=self._font, fill=(255, 214, 10))
        fill = (246, 247, 252) if self.note_created else (40, 46, 80)
        d.rounded_rectangle(TEXT, 18, fill=fill, outline=(255, 214, 10) if self.focused else None, width=4)
        y = TEXT[1] + 24
        for line in self.note_text.split("\n"):
            if _is_rtl(line):
                vis = visual(line)
                w = d.textlength(vis, font=self._font)
                d.text((TEXT[2] - 30 - w, y), vis, font=self._font, fill=(16, 18, 40))
            else:
                d.text((TEXT[0] + 30, y), line, font=self._font, fill=(16, 18, 40))
            y += 50
        cx, cy = self.cursor_pos
        d.line((cx - 14, cy, cx + 14, cy), fill=(255, 77, 109), width=3)
        d.line((cx, cy - 14, cx, cy + 14), fill=(255, 77, 109), width=3)
        return img
