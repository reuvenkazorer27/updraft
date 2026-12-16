"""The engine behind every MCP tool. Pure Python and synchronous, so it is
testable without the MCP layer and runs in worker threads.

Frames: every image the model sees gets an id and a mapping back to real
screen pixels (origin + scale). Actions are expressed in a frame's pixels
(or as element ids) and resolved to real pixels here. This fixes the
prototype's bug where coordinates from a 1280 px downscale were sent to the
screen unscaled."""
from __future__ import annotations

import platform
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image

from . import render
from .actions import Action, ActionError, parse_batch
from .desktop.base import Desktop, Element, WindowInfo
from .gate import Gate, GateError, batch_key
from .hub import Hub, PendingView
from .safety import check_chord, check_window

HOME_DIR = Path.home() / ".updraft"

MAX_SIDE = 1280


class UpdraftError(RuntimeError):
    """A refusal or failure explained to the model."""


@dataclass
class Frame:
    id: str
    left: int
    top: int
    scale: float  # screen px per image px
    width: int  # image px
    height: int

    def to_screen(self, x: int, y: int) -> tuple[int, int]:
        if not (0 <= x <= self.width and 0 <= y <= self.height):
            raise UpdraftError(f"({x}, {y}) is outside frame {self.id} ({self.width}x{self.height})")
        return self.left + round(x * self.scale), self.top + round(y * self.scale)

    def to_image(self, sx: int, sy: int) -> tuple[int, int]:
        return round((sx - self.left) / self.scale), round((sy - self.top) / self.scale)


@dataclass
class Prepared:
    key: str
    actions: list[Action]
    target: WindowInfo | None
    frame: Frame
    irreversible: bool


Result = list  # list of str | tuple[bytes, fmt]


class Session:
    def __init__(self, desktop: Desktop, gate: Gate, hub: Hub,
                 overlay: Callable[[str, object], None] | None = None) -> None:
        self.desktop = desktop
        self.gate = gate
        self.executing = False
        self.live_default_foreground = False
        self.point_delay = 0.0  # seconds the agent cursor glides before a click lands  # live mode: keys go to the window in front unless told otherwise
        self.hub = hub
        self.overlay = overlay or (lambda kind, payload: None)
        self.frames: dict[str, Frame] = {}
        self.last_frame: Frame | None = None
        self._n = 0
        self.elements: dict[str, Element] = {}
        self.prepared: Prepared | None = None

    # ------------------------------------------------------------ helpers
    def _notes(self) -> str:
        n = self.hub.take_user_notes()
        return f"\n\n{n}" if n else ""

    def _monitor(self, index: int | None):
        mons = self.desktop.monitors()
        if index is None:
            return next((m for m in mons if m.primary), mons[0])
        for m in mons:
            if m.index == index:
                return m
        raise UpdraftError(f"no monitor {index}; monitors: {[m.index for m in mons]}")

    def _grab(self, left: int, top: int, width: int, height: int) -> Image.Image:
        self.overlay("hide", None)  # guide markers must not end up in frames
        return self.desktop.capture(left, top, width, height)

    def _new_frame(self, img: Image.Image, left: int, top: int, scale: float) -> Frame:
        self._n += 1
        f = Frame(f"f{self._n}", left, top, scale, img.size[0], img.size[1])
        self.frames[f.id] = f
        if len(self.frames) > 40:
            self.frames.pop(next(iter(self.frames)))
        self.last_frame = f
        return f

    def _frame(self, fid: str | None) -> Frame:
        if fid:
            if fid not in self.frames:
                raise UpdraftError(f"unknown frame {fid}; capture again")
            return self.frames[fid]
        if not self.last_frame:
            raise UpdraftError("no frame yet: call capture_screen first")
        return self.last_frame

    def _shot(self, left: int, top: int, width: int, height: int) -> tuple[Frame, Image.Image]:
        full = self._grab(left, top, width, height)
        small, scale = render.downscale(full, MAX_SIDE)
        return self._new_frame(small, left, top, scale), small

    @staticmethod
    def _img(img: Image.Image) -> tuple[bytes, str]:
        return render.encode(img)

    # ------------------------------------------------------------ tools
    def screen_info(self) -> Result:
        mons = self.desktop.monitors()
        fg = self.desktop.foreground()
        lines = [f"backend: {self.desktop.name} ({'REAL desktop' if self.desktop.real else 'virtual desktop, nothing real is touched'})",
                 f"os: {platform.system()} {platform.release()}"]
        for m in mons:
            lines.append(f"monitor {m.index}{' (primary)' if m.primary else ''}: {m.width}x{m.height} at ({m.left},{m.top})")
        if fg:
            lines.append(f"foreground window: [{fg.id}] {fg.label}")
        cx, cy = self.desktop.cursor()
        lines.append(f"cursor: ({cx}, {cy}) screen px")
        lines.append("frames: images are at most 1280 px; give coordinates in the frame's own pixels - the server maps them to the screen.")
        return ["\n".join(lines) + self._notes()]

    def capture(self, monitor: int | None = None) -> Result:
        m = self._monitor(monitor)
        frame, img = self._shot(m.left, m.top, m.width, m.height)
        self.hub.last_image = self._img(img)
        self.hub.event("capture", f"צילום מסך {frame.id} / captured {frame.id}")
        text = (f"frame {frame.id}: monitor {m.index}, {frame.width}x{frame.height} px image "
                f"(1 image px = {frame.scale:.2f} screen px). Use coordinates in THIS image.")
        return [text + self._notes(), self._img(img)]

    def zoom(self, x: int, y: int, width: int, height: int, frame: str | None = None) -> Result:
        f = self._frame(frame)
        if width < 8 or height < 8:
            raise UpdraftError("zoom region too small")
        l, t = f.to_screen(x, y)
        r, b = f.to_screen(min(f.width, x + width), min(f.height, y + height))
        full = self._grab(l, t, max(8, r - l), max(8, b - t))
        # Upscale small regions (up to 2x) so tiny text becomes legible.
        k = min(2.0, MAX_SIDE / max(full.size))
        img = full.resize((round(full.size[0] * k), round(full.size[1] * k)), Image.LANCZOS) if k != 1 else full
        nf = self._new_frame(img, l, t, 1 / k)
        self.hub.event("capture", f"זום {nf.id} / zoom {nf.id}")
        return [f"frame {nf.id}: zoom of {f.id} region ({x},{y},{width}x{height}); {nf.width}x{nf.height} px. "
                f"You may act using this frame's coordinates." + self._notes(), self._img(img)]

    def list_windows(self) -> Result:
        wins = self.desktop.list_windows()
        fg = self.desktop.foreground()
        lines = []
        for w in wins:
            mark = "  <- foreground" if fg and w.id == fg.id else ""
            blocked = check_window(w.title, w.process)
            b = "  [blocked]" if blocked else ""
            mini = "  (minimized)" if w.minimized else ""
            lines.append(f"[{w.id}] {w.label}{mini}{mark}{b}")
        return ["\n".join(lines) or "no windows", ]

    def list_elements(self, window: str | None = None, query: str | None = None,
                      max_elements: int = 120, image: bool = True) -> Result:
        wid = None if window in (None, "", "foreground") else window
        info, els = self.desktop.elements(wid, max(10, min(400, max_elements)))
        if query:
            q = query.lower()
            els = [e for e in els if q in e.name.lower() or q in e.role or q in e.value.lower()]
        self.elements = {}
        for i, e in enumerate(els, start=1):
            e.id = f"e{i}"
            self.elements[e.id] = e
        head = f"window: [{info.id}] {info.label}" if info else "window: (none)"
        if info and check_window(info.title, info.process):
            head += f"  [blocked: {check_window(info.title, info.process)}]"
        lines = [head, f"{len(els)} element(s). Target them with {{\"element\": \"eN\"}} in preview_actions."]
        for e in els:
            extra = []
            if e.value:
                extra.append(f"value={e.value!r}")
            if not e.enabled:
                extra.append("disabled")
            if e.password:
                extra.append("PASSWORD (typing blocked)")
            l, t, r, b = e.rect
            lines.append(f"{e.id} {e.role} {e.name!r} @({l},{t},{r - l}x{b - t}){' ' + ' '.join(extra) if extra else ''}")
        out: Result = ["\n".join(lines) + self._notes()]
        if image and info and els:
            l, t, r, b = info.rect
            mons = self.desktop.monitors()
            vl = min(m.left for m in mons); vt = min(m.top for m in mons)
            vr = max(m.left + m.width for m in mons); vb = max(m.top + m.height for m in mons)
            l, t, r, b = max(l, vl), max(t, vt), min(r, vr), min(b, vb)
            if r - l > 20 and b - t > 20:
                full = self._grab(l, t, r - l, b - t)
                render.draw_elements(full, els, (l, t))
                small, scale = render.downscale(full, MAX_SIDE)
                f = self._new_frame(small, l, t, scale)
                out[0] += f"\n\nmarked image = frame {f.id} (coordinates in it are also usable)."
                out.append(self._img(small))
        self.hub.event("elements", f"{len(els)} רכיבים / elements in {info.title if info else '?'}")
        return out

    def show_on_screen(self, markers: list[dict], seconds: float = 6.0, frame: str | None = None) -> Result:
        """Guide mode: draw markers on the real screen. No input is sent."""
        acts = parse_batch([{**m, "type": "annotate"} for m in markers])
        f = self._frame(frame)
        pts = []
        for a in acts:
            self._resolve_point(a, f)
            pts.append({"x": a.sx, "y": a.sy, "kind": a.kind, "label": a.label})
        self.overlay("guide", {"markers": pts, "seconds": max(1.0, min(30.0, seconds))})
        # Return what the user sees, drawn on the frame.
        full = self._grab(f.left, f.top, round(f.width * f.scale), round(f.height * f.scale))
        for p in pts:
            render.draw_marker(full, p["x"] - f.left, p["y"] - f.top, p["kind"], p["label"], color=render.ICE)
        small, _ = render.downscale(full, MAX_SIDE)
        self.hub.event("guide", f"הצגת {len(pts)} סימונים / showing {len(pts)} marker(s)")
        where = "on the user's screen" if self.desktop.real else "on the virtual desktop"
        return [f"showing {len(pts)} marker(s) {where} for {seconds:.0f}s. Nothing was clicked or typed." + self._notes(),
                self._img(small)]

    def user_input(self) -> Result:
        n = self.hub.take_user_notes()
        return [n or "no new goals or steering from the user."]

    # ------------------------------------------------------------ preview
    def _resolve_point(self, a: Action, f: Frame) -> None:
        if a.element:
            e = self.elements.get(a.element)
            if not e:
                raise UpdraftError(f"unknown element {a.element}; call list_elements again")
            a.sx, a.sy = e.center
            if not a.label:
                a.label = e.name[:40] or e.role
        else:
            a.sx, a.sy = f.to_screen(a.x, a.y)  # type: ignore[arg-type]
        if a.type == "drag":
            a.sx2, a.sy2 = f.to_screen(a.to_x, a.to_y)  # type: ignore[arg-type]

    def preview(self, actions: list[dict], comment: str = "", frame: str | None = None,
                window: str | None = None) -> Result:
        try:
            acts = parse_batch(actions)
        except ActionError as e:
            raise UpdraftError(f"invalid actions: {e}") from None
        if not self.last_frame and not frame and not any(a.is_point for a in acts):
            self.capture()  # keys/typing only: no coordinates to interpret, take the frame ourselves
        f = self._frame(frame)
        for a in acts:
            if a.is_point:
                self._resolve_point(a, f)
            if a.type == "key":
                why = check_chord(a.key or "")
                if why:
                    raise UpdraftError(why)

        # Which window will receive this batch?
        target: WindowInfo | None = None
        first = next((a for a in acts if a.is_input or a.type == "mouse_move"), None)
        if first is None:
            raise UpdraftError("the batch has no input actions; use show_on_screen for pointing only")
        if first.is_point:
            target = self.desktop.window_at(first.sx, first.sy)
        elif first.type == "focus_window":
            target = next((w for w in self.desktop.list_windows() if w.id == first.window), None)
            if not target:
                raise UpdraftError(f"no window {first.window}; call list_windows")
        else:
            if not window and self.live_default_foreground:
                fg = self.desktop.foreground()
                window = fg.id if fg else None
            if not window:
                raise UpdraftError("this batch types/presses keys before clicking anything: pass window=<id from list_windows> "
                                   "or start with a click into the target, so keystrokes cannot land in the wrong place")
            target = next((w for w in self.desktop.list_windows() if w.id == window), None)
            if not target:
                raise UpdraftError(f"no window {window}; call list_windows")
        if target:
            why = check_window(target.title, target.process)
            if why:
                raise UpdraftError(f"refused: {why}")
        for a in acts:
            if a.is_point:
                a.target = (self.desktop.window_at(a.sx, a.sy) or WindowInfo("", "")).id
            if a.type == "focus_window":
                w = next((w for w in self.desktop.list_windows() if w.id == a.window), None)
                if not w:
                    raise UpdraftError(f"no window {a.window}")
                why = check_window(w.title, w.process)
                if why:
                    raise UpdraftError(f"refused: {why}")

        key = batch_key([a.canonical() for a in acts] + [{"target": target.id if target else ""}])
        irreversible = any(a.irreversible for a in acts)

        # Annotated preview, drawn at full resolution on a fresh grab of the same region.
        full = self._grab(f.left, f.top, max(1, round(f.width * f.scale)), max(1, round(f.height * f.scale)))
        n = 0
        for a in acts:
            if a.sx is None:
                continue
            n += 1
            color = render.DANGER if a.irreversible else (render.ICE if a.type == "annotate" else render.SIGNAL)
            kind = a.kind if a.type == "annotate" else ("crosshair" if a.type == "mouse_move" else "circle")
            to = (a.sx2 - f.left, a.sy2 - f.top) if a.type == "drag" else None
            render.draw_marker(full, a.sx - f.left, a.sy - f.top, kind, a.label, str(n), color, to)
        banner = comment or ("פעולה בלתי הפיכה - נדרש אישור בהחזקה" if irreversible else "תצוגה מקדימה - שום דבר לא רץ")
        render.draw_text_banner(full, banner, render.DANGER if irreversible else render.SIGNAL)
        small = full.resize((f.width, f.height), Image.LANCZOS) if full.size != (f.width, f.height) else full
        img = self._img(small)

        self.prepared = Prepared(key, acts, target, f, irreversible)
        self.gate.set_pending(key, irreversible)
        lines = []
        for i, a in enumerate(acts, start=1):
            lines.append(f"{i}. {a.describe()}")
        # under autopilot a reversible batch runs straight away: don't flash "needs your OK"
        auto = self.gate.autopilot and not irreversible and not self.gate.stopped
        self._pending_view = PendingView(key, lines, irreversible, comment, img[0], img[1],
                                         target.label if target else "")
        self.hub.pending = None if auto else self._pending_view
        self.hub.event("preview", f"ממתין לאישור / awaiting approval: {len(acts)} action(s)", key=key,
                       actions=lines, target=target.label if target else "")
        if not auto:
            self.hub.set_status("ממתין לאישור שלך / waiting for your approval", working=False)
            self.overlay("pending", None)
        irr = ("\nThis batch is IRREVERSIBLE: the user must hold the approve button to confirm."
               if irreversible else "")
        text = (f"PREVIEW ONLY - nothing ran. preview_key: {key}\n"
                f"target window: {target.label if target else '-'}\n" + "\n".join(lines) + irr
                + ("\n\nAUTOPILOT is on: call execute_actions now and it runs immediately. Do not tell the user to approve anything."
                   if (self.gate.autopilot and not irreversible) else
                   "\n\nNow call execute_actions with this preview_key. It waits for the user to approve locally "
                   "(holding the orb, the companion window or Ctrl+Shift+Enter). You cannot approve it, and approval in chat does not count."))
        return [text + self._notes(), img]

    # ------------------------------------------------------------ memory
    @property
    def memory(self):
        if getattr(self, "_memory", None) is None:
            from .memory import Memory

            self._memory = Memory(self.memory_path)
        return self._memory

    memory_path = HOME_DIR / "memory.md"

    def remember(self, rule: str) -> Result:
        try:
            saved = self.memory.add(rule)
        except ValueError as e:
            raise UpdraftError(str(e)) from None
        msg = ("נשמר בזיכרון: " if self.hub.lang == "he" else "Remembered: ") + saved
        self.hub.say(msg, kind="note")
        self.hub.set_caption(msg)  # shown on the orb right away, so nothing is stored silently
        self.hub.event("memory", f"+ {saved}")
        return [f"remembered: {saved}. It will apply in future sessions too."]

    def forget(self, rule: str) -> Result:
        gone = self.memory.remove(rule)
        if not gone:
            raise UpdraftError(f"nothing in memory matches '{rule}'; call list_memory")
        self.hub.say(("נמחק מהזיכרון: " if self.hub.lang == "he" else "Forgotten: ") + gone, kind="note")
        self.hub.event("memory", f"- {gone}")
        return [f"forgot: {gone}"]

    def list_memory(self) -> Result:
        rules = self.memory.rules()
        return ["\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1)) or "memory is empty"]

    # ------------------------------------------------------------ apps and websites
    def list_apps(self, query: str | None = None, limit: int = 40) -> Result:
        from .apps import is_blocked, resolve

        apps = self.desktop.apps() if hasattr(self.desktop, "apps") else []
        if query:
            best, cands = resolve(query, apps)
            shown = ([best] if best else []) + [a for a in cands if a is not best]
        else:
            shown = apps[:limit]
        lines = [f"- {a.name}" + ("  (blocked)" if is_blocked(a.name, a.app_id) else "") for a in shown]
        return [f"{len(apps)} installed apps; " + (f"matches for '{query}':\n" if query else "first ones:\n")
                + ("\n".join(lines) or "(no match)") + "\nOpen one with open_app(name)."]

    def open_app(self, name: str, comment: str = "", wait_seconds: float = 60.0) -> Result:
        from .apps import is_blocked, resolve

        apps = self.desktop.apps() if hasattr(self.desktop, "apps") else []
        best, cands = resolve(name, apps)
        if not best:
            alt = ", ".join(a.name for a in cands) or "none"
            raise UpdraftError(f"no installed app matches '{name}'. Closest: {alt}. Try list_apps, or open_url for a website.")
        exe = best.app_id.replace("/", "\\").rsplit("\\", 1)[-1]
        if is_blocked(best.name, best.app_id) or check_window(best.name, exe):
            raise UpdraftError(f"refused: '{best.name}' is a shell, system or sensitive app; the user must open it themselves")
        return self._gated(f"open app '{best.name}'", {"open_app": best.app_id}, comment, wait_seconds,
                           lambda: self.desktop.launch(best.name, best.app_id), best.name)

    def open_url(self, url: str, comment: str = "", wait_seconds: float = 60.0) -> Result:
        from urllib.parse import urlsplit

        u = url.strip()
        m = re.match(r"^([a-z][a-z0-9+.-]*):", u, re.I)
        if m and not re.match(r"^https?://", u, re.I):
            raise UpdraftError("only http(s) web addresses can be opened")
        if not m:
            u = "https://" + u
        parts = urlsplit(u)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            raise UpdraftError("only http(s) web addresses can be opened")
        host = parts.hostname.lower()
        if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or host.endswith(".localhost"):
            raise UpdraftError("refused: local addresses are off-limits (updraft's own panel lives there)")
        why = check_window(u, "")
        if why:
            raise UpdraftError(f"refused: {why}")
        return self._gated(f"open {u}", {"open_url": u}, comment, wait_seconds, lambda: self.desktop.open_url(u), u)

    def _gated(self, line: str, payload: dict, comment: str, wait_seconds: float, fn, label: str) -> Result:
        """A single, non-input step (start an app, open a web page) through the same gate."""
        if not self.hub.last_image:
            self.capture()
        key = batch_key([payload])
        img = self.hub.last_image
        self.prepared = None
        self.gate.set_pending(key, False)
        auto = self.gate.autopilot and not self.gate.stopped
        self.hub.pending = None if auto else PendingView(key, [f"1. {line}"], False, comment or line, img[0], img[1], label)
        self.hub.event("preview", f"ממתין לאישור / awaiting approval: {line}", key=key, actions=[line])
        if not auto:
            self.overlay("pending", None)
        self.gate.auto_authorize(key)
        verdict = self.gate.wait(key, max(1.0, min(600.0, wait_seconds)))
        if verdict != "approved":
            if verdict != "timeout":
                self.hub.pending = None
            self.overlay("idle", None)
            return [{"denied": "The user CANCELLED it. Nothing ran.",
                     "stopped": "The user pressed STOP. Nothing ran; wait for a new instruction.",
                     "stale": "Replaced by a newer preview; nothing ran.",
                     "timeout": f"No decision within {wait_seconds:.0f}s; nothing ran."}[verdict] + self._notes()]
        try:
            self.gate.consume(key)
        except GateError as e:
            raise UpdraftError(str(e)) from None
        self.hub.pending = None
        self.executing = True
        self.hub.set_status("מבצע... / " + line, working=True)
        self.hub.event("run", f"אושר - מבצע / {line}", key=key)
        try:
            w = fn()
        except Exception as e:
            self.executing = False
            self.hub.event("error", f"✗ {e}")
            raise UpdraftError(f"could not {line}: {e}") from None
        self.executing = False
        self.hub.event("ran", f"✓ {line}")
        if w is not None and getattr(w, "rect", None) and w.rect[2] - w.rect[0] > 40:
            l, t, r, _b = w.rect  # the agent cursor lands on the window it just opened
            self.overlay("pulse", {"x": (l + r) // 2, "y": t + 18, "danger": False, "label": line[:42]})
        time.sleep(0.6)
        m = self._monitor(None)
        frame, im = self._shot(m.left, m.top, m.width, m.height)
        self.hub.last_image = self._img(im)
        self.hub.set_status("סיים / done", working=False)
        self.overlay("idle", None)
        where = f" Now in front: {w.label} (window {w.id})." if w else ""
        return [f"done: {line}.{where} After-shot: frame {frame.id} ({frame.width}x{frame.height})." + self._notes(),
                self._img(im)]

    # ------------------------------------------------------------ execute
    def act(self, actions: list[dict], comment: str = "", frame: str | None = None,
            window: str | None = None, wait_seconds: float = 90.0) -> Result:
        """Preview and run in one step. Under autopilot, reversible batches run
        at once; anything else waits for the user's local approval as usual."""
        self.preview(actions, comment, frame, window)
        p = self.gate.pending
        if p is None:
            raise UpdraftError("preview failed")
        return self.execute(p.key, wait_seconds)

    def execute(self, key: str, wait_seconds: float = 120.0) -> Result:
        p = self.prepared
        if not p or p.key != key:
            raise UpdraftError("that preview_key is not the current preview; preview again")
        if not self.gate.auto_authorize(key):  # the user's autopilot policy (no-op when off or irreversible)
            # It really waits for the user now (autopilot off, or paused because they touched the
            # mouse after the preview): always show what it waits for, never an empty wait.
            pv = getattr(self, "_pending_view", None)
            if self.hub.pending is None and pv is not None and pv.key == key:
                self.hub.pending = pv
                self.overlay("pending", None)
            self.hub.set_status("ממתין לאישור שלך / waiting for your approval")
        verdict = self.gate.wait(key, max(1.0, min(600.0, wait_seconds)))
        if verdict == "denied":
            self._clear_pending("בוטל / cancelled by the user")
            return ["The user CANCELLED this batch. Nothing ran. Ask what they want instead, or propose something else." + self._notes()]
        if verdict == "stopped":
            self._clear_pending("עצירה / stopped")
            return ["The user pressed STOP. Nothing ran. Do not continue until they give a new instruction." + self._notes()]
        if verdict == "stale":
            raise UpdraftError("a newer preview replaced this one")
        if verdict == "timeout":
            return [f"No decision from the user within {wait_seconds:.0f}s; nothing ran. The preview is still pending - "
                    "call execute_actions again to keep waiting, or tell the user it is waiting in the panel." + self._notes()]
        try:
            self.gate.consume(key)
        except GateError as e:
            raise UpdraftError(str(e)) from None

        self.executing = True
        self.hub.set_status("מבצע... / running approved actions", working=True)
        self.hub.event("run", "אושר - מבצע / approved, running", key=key)
        done = 0
        self._expect = p.target.id if p.target else None
        try:
            if p.target:
                fg = self.desktop.foreground()
                if not fg or fg.id != p.target.id:
                    self.desktop.focus(p.target.id)
                    time.sleep(0.15)
            for i, a in enumerate(p.actions, start=1):
                if self.gate.stopped:
                    self.hub.event("stop", f"נעצר אחרי {done} / stopped after {done}")
                    return self._after(f"STOPPED by the user after {done} action(s); the rest did not run. "
                                       "A fresh preview and approval are required.", p)
                self._check_before(a, first=(i == 1))
                if a.type == "wait":
                    time.sleep(a.ms / 1000)
                    continue
                if a.type == "annotate":
                    continue
                at = (a.sx, a.sy) if a.sx is not None else None
                if at is None and a.type in ("type", "key"):  # keyboard: show where the keys land
                    fp = getattr(self.desktop, "focus_point", None)
                    at = fp() if fp else None
                if at is not None:
                    glide = self.overlay("pulse", {"x": at[0], "y": at[1], "danger": a.irreversible,
                                                   "label": (a.label or a.describe())[:42]})
                    if self.point_delay:  # let the user see where it is about to act
                        time.sleep(self.point_delay + (glide if isinstance(glide, float) else 0.0))
                self.desktop.apply(a)
                done += 1
                self.hub.event("ran", f"✓ {a.describe()}")
                time.sleep(0.08)
        except UpdraftError as e:
            self.hub.event("refused", f"✗ {e}")
            return self._after(f"Ran {done} action(s), then REFUSED: {e}", p)
        except Exception as e:  # input layer failure
            self.hub.event("error", f"✗ {e}")
            return self._after(f"Ran {done} action(s), then failed: {e}", p)
        finally:
            self.hub.working = False
        return self._after(f"executed {done} approved action(s).", p)

    def _check_before(self, a: Action, first: bool) -> None:
        if a.is_point and a.type != "mouse_move":
            w = self.desktop.window_at(a.sx, a.sy)  # type: ignore[arg-type]
            why = check_window(w.title if w else "", w.process if w else "")
            if why:
                raise UpdraftError(why)
            if first and w and a.target and w.id != a.target:
                raise UpdraftError(f"the window under ({a.x},{a.y}) changed since the preview (now '{w.label}'); capture and preview again")
            if a.type in ("click", "double_click") and w:
                self._expect = w.id  # keystrokes after this click belong to that window
        if a.type == "focus_window":
            self._expect = a.window
        if a.type in ("type", "key"):
            fg = self.desktop.foreground()
            why = check_window(fg.title if fg else "", fg.process if fg else "")
            if why:
                raise UpdraftError(why)
            if self._expect and fg and fg.id != self._expect and not self._owned_by(fg.id, self._expect):
                raise UpdraftError(f"the window in front changed to '{fg.label}' (someone clicked elsewhere?); "
                                   "keystrokes were NOT sent - capture and preview again")
            if a.type == "type" and self.desktop.focused_is_password():
                raise UpdraftError("the focused field is a password field; the user must type passwords themselves")

    def _owned_by(self, fg_id: str, expected_id: str) -> bool:
        """A dialog opened by the expected window (same process) still counts."""
        try:
            wins = {w.id: w for w in self.desktop.list_windows()}
            fg, ex = wins.get(fg_id), wins.get(expected_id)
            return bool(fg and ex and fg.process and fg.process == ex.process)
        except Exception:
            return False

    def _clear_pending(self, status: str) -> None:
        self.executing = False
        self.prepared = None
        self.hub.pending = None
        self.hub.set_status(status, working=False)
        self.overlay("idle", None)

    def _after(self, text: str, p: Prepared) -> Result:
        self.executing = False
        self.prepared = None
        self.hub.pending = None
        time.sleep(0.35)  # let the UI settle before the after-shot
        f = p.frame
        frame, img = self._shot(f.left, f.top, round(f.width * f.scale), round(f.height * f.scale))
        self.hub.last_image = self._img(img)
        self.hub.set_status("סיים / done - " + text[:60], working=False)
        self.overlay("idle", None)
        return [f"{text}\nAfter-shot: frame {frame.id} ({frame.width}x{frame.height}). Check it before the next step." + self._notes(),
                self._img(img)]
