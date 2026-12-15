"""The action vocabulary.

This is the ONLY thing the model can ask for. There is deliberately no shell,
file or process primitive: the model can move, click, drag, scroll, type,
press keys, focus a window, wait, or draw guide markers. Nothing else.

Coordinates are always given in the pixel space of a *frame* (a screenshot
the model has seen). The server maps them back to real screen pixels, so a
model looking at a 1280 px downscale still clicks the right spot on a 4K
screen. Alternatively an action may target an `element` id returned by
list_elements; the server clicks the centre of that element.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

POINT_TYPES = {"mouse_move", "click", "double_click", "scroll", "drag"}
INPUT_TYPES = {"click", "double_click", "type", "key", "scroll", "drag", "focus_window"}
ALL_TYPES = POINT_TYPES | INPUT_TYPES | {"wait", "annotate"}
BUTTONS = {"left", "right", "middle"}
MARKER_KINDS = {"circle", "arrow", "crosshair", "box"}

MAX_TEXT = 2000
MAX_BATCH = 25
MAX_WAIT_MS = 10_000


class ActionError(ValueError):
    """The model sent an action we refuse to parse."""


@dataclass
class Action:
    type: str
    x: int | None = None
    y: int | None = None
    to_x: int | None = None
    to_y: int | None = None
    element: str | None = None
    button: str = "left"
    text: str | None = None
    key: str | None = None
    dy: int = 0
    ms: int = 0
    window: str | None = None
    kind: str = "circle"
    label: str | None = None
    irreversible: bool = False
    # Filled in by resolution: real screen pixels.
    sx: int | None = None
    sy: int | None = None
    sx2: int | None = None
    sy2: int | None = None
    # Identity of the top-level window under the point at preview time.
    target: str | None = None

    @property
    def is_input(self) -> bool:
        return self.type in INPUT_TYPES

    @property
    def is_point(self) -> bool:
        return self.type in POINT_TYPES

    def describe(self) -> str:
        t = self.type
        where = ""
        if self.element:
            where = f" on element {self.element}" + (f" '{self.label}'" if self.label else "")
        elif self.x is not None:
            where = f" at ({self.x}, {self.y})"
        flag = "  [IRREVERSIBLE]" if self.irreversible else ""
        if t == "click":
            b = "" if self.button == "left" else f" {self.button}"
            return f"click{b}{where}{flag}"
        if t == "double_click":
            return f"double-click{where}{flag}"
        if t == "mouse_move":
            return f"move mouse{where}"
        if t == "drag":
            return f"drag{where} to ({self.to_x}, {self.to_y}){flag}"
        if t == "scroll":
            return f"scroll {'up' if self.dy > 0 else 'down'} {abs(self.dy)}{where}"
        if t == "type":
            shown = self.text if len(self.text or "") <= 80 else (self.text or "")[:77] + "..."
            return f"type {shown!r}{flag}"
        if t == "key":
            return f"press {self.key}{flag}"
        if t == "focus_window":
            return f"bring window {self.window} to front"
        if t == "wait":
            return f"wait {self.ms} ms"
        if t == "annotate":
            return f"mark {self.kind}{where}" + (f": {self.label}" if self.label else "")
        return t

    def canonical(self) -> dict[str, Any]:
        """Stable dict used for the batch hash (resolved screen coords included)."""
        return {
            k: v
            for k, v in self.__dict__.items()
            if v not in (None, "", 0, False) or k in ("type",)
        }


def _int(d: dict, k: str, required: bool = False) -> int | None:
    v = d.get(k)
    if v is None:
        if required:
            raise ActionError(f"'{k}' is required")
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ActionError(f"'{k}' must be a number")
    return int(round(v))


def parse_action(d: Any) -> Action:
    if not isinstance(d, dict):
        raise ActionError("each action must be an object")
    t = d.get("type")
    if t not in ALL_TYPES:
        raise ActionError(f"unknown action type {t!r}; allowed: {sorted(ALL_TYPES)}")
    a = Action(type=t)
    a.irreversible = bool(d.get("irreversible", False))
    a.label = d.get("label")
    if a.label is not None:
        a.label = str(a.label)[:120]
    if t in POINT_TYPES or t == "annotate":
        a.element = d.get("element")
        if a.element is not None:
            a.element = str(a.element)
        a.x, a.y = _int(d, "x"), _int(d, "y")
        if a.element is None and (a.x is None or a.y is None):
            raise ActionError(f"{t} needs x and y, or an element id")
    if t == "click":
        a.button = d.get("button", "left")
        if a.button not in BUTTONS:
            raise ActionError("button must be left, right or middle")
    if t == "drag":
        a.to_x, a.to_y = _int(d, "to_x", True), _int(d, "to_y", True)
    if t == "scroll":
        a.dy = _int(d, "dy", True) or 0
        a.dy = max(-30, min(30, a.dy))
    if t == "type":
        text = d.get("text")
        if not isinstance(text, str) or not text:
            raise ActionError("type needs non-empty text")
        if len(text) > MAX_TEXT:
            raise ActionError(f"text longer than {MAX_TEXT} characters")
        a.text = text
    if t == "key":
        key = d.get("key")
        if not isinstance(key, str) or not key.strip():
            raise ActionError("key needs a key name, e.g. 'enter' or 'ctrl+s'")
        a.key = key.strip().lower()
    if t == "wait":
        a.ms = max(0, min(MAX_WAIT_MS, _int(d, "ms", True) or 0))
    if t == "focus_window":
        w = d.get("window")
        if not isinstance(w, str) or not w:
            raise ActionError("focus_window needs a window id from list_windows")
        a.window = w
    if t == "annotate":
        a.kind = d.get("kind", "circle")
        if a.kind not in MARKER_KINDS:
            raise ActionError(f"kind must be one of {sorted(MARKER_KINDS)}")
    return a


def parse_batch(actions: Any) -> list[Action]:
    if not isinstance(actions, list) or not actions:
        raise ActionError("actions must be a non-empty list")
    if len(actions) > MAX_BATCH:
        raise ActionError(f"at most {MAX_BATCH} actions per batch; split it")
    return [parse_action(d) for d in actions]


def parse_chord(chord: str) -> tuple[list[str], str]:
    parts = [p.strip().lower() for p in chord.split("+") if p.strip()]
    if not parts:
        return [], ""
    return parts[:-1], parts[-1]


ACTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": sorted(ALL_TYPES)},
        "x": {"type": "integer", "description": "x in the pixels of the frame you are looking at"},
        "y": {"type": "integer"},
        "element": {"type": "string", "description": "element id from list_elements (e.g. 'e12'), instead of x/y"},
        "to_x": {"type": "integer", "description": "drag end x (frame pixels)"},
        "to_y": {"type": "integer"},
        "button": {"type": "string", "enum": sorted(BUTTONS)},
        "text": {"type": "string", "description": "text to type (any language, Hebrew included)"},
        "key": {"type": "string", "description": "key or chord: enter, tab, escape, backspace, ctrl+s, alt+f4, win+r ..."},
        "dy": {"type": "integer", "description": "scroll notches, positive = up"},
        "ms": {"type": "integer", "description": "wait duration, max 10000"},
        "window": {"type": "string", "description": "window id from list_windows (focus_window)"},
        "kind": {"type": "string", "enum": sorted(MARKER_KINDS)},
        "label": {"type": "string", "description": "short human label shown in the preview"},
        "irreversible": {
            "type": "boolean",
            "description": "TRUE for anything that cannot be undone: send, submit, delete, buy, publish, pay. The user must hold-to-confirm it.",
        },
    },
    "required": ["type"],
}
