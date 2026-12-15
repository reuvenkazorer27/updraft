"""What a desktop backend has to provide (real Windows or the mock)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from PIL import Image

from ..actions import Action


@dataclass
class Monitor:
    index: int
    left: int
    top: int
    width: int
    height: int
    primary: bool = False


@dataclass
class WindowInfo:
    id: str  # stable for the life of the window, e.g. "w1a2b3"
    title: str
    process: str = ""
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)  # left, top, right, bottom
    minimized: bool = False

    @property
    def label(self) -> str:
        p = f"{self.process} - " if self.process else ""
        return f"{p}{self.title}"


@dataclass
class Element:
    role: str
    name: str
    rect: tuple[int, int, int, int]  # screen px: left, top, right, bottom
    value: str = ""
    enabled: bool = True
    password: bool = False
    depth: int = 0
    id: str = ""  # assigned by the session (e1, e2, ...)

    @property
    def center(self) -> tuple[int, int]:
        l, t, r, b = self.rect
        return (l + r) // 2, (t + b) // 2


class Desktop(Protocol):
    name: str
    real: bool

    def monitors(self) -> list[Monitor]: ...
    def capture(self, left: int, top: int, width: int, height: int) -> Image.Image: ...
    def apply(self, action: Action) -> None: ...
    def window_at(self, x: int, y: int) -> WindowInfo | None: ...
    def foreground(self) -> WindowInfo | None: ...
    def list_windows(self) -> list[WindowInfo]: ...
    def focus(self, window_id: str) -> WindowInfo: ...
    def elements(self, window_id: str | None, max_elements: int) -> tuple[WindowInfo | None, list[Element]]: ...
    def focused_is_password(self) -> bool: ...
    def cursor(self) -> tuple[int, int]: ...
