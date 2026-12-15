"""The on-screen layer (Windows): a companion window and a guide overlay.

Companion: small, always on top, and it never takes focus (WS_EX_NOACTIVATE),
so approving there leaves your target app in front. It shows the annotated
preview and the planned actions, with hold-to-approve (longer hold for
irreversible batches), Cancel, STOP, and a link to the full panel.

Overlay: a transparent, click-through, topmost layer over the whole desktop
that draws guide markers (show_on_screen) and pulses each point as it runs.
Our own SendInput clicks pass straight through it.
"""
from __future__ import annotations

import ctypes
import io
import queue
import threading
import time
import webbrowser

from .gate import Gate, GateError
from .hub import Hub

BG = "#0D0A26"
CARD = "#111A3F"
LINE = "#22306B"
INK = "#EEF2FF"
DIM = "#9AA6D8"
SIGNAL = "#14C4FF"
DANGER = "#DD0F6B"
ICE = "#5A2BFF"
KEY = "#010203"  # transparent colour key for the overlay
FONT = "Segoe UI"  # has Hebrew glyphs (the Variable fonts do not, which scrambles RTL in Tk)

GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST = 0x80, 0x08000000, 0x8


def _exstyle(widget, add: int) -> None:
    u = ctypes.windll.user32
    hwnd = u.GetParent(widget.winfo_id()) or widget.winfo_id()
    GetLong = getattr(u, "GetWindowLongPtrW", u.GetWindowLongW)
    SetLong = getattr(u, "SetWindowLongPtrW", u.SetWindowLongW)
    GetLong.restype = ctypes.c_ssize_t
    SetLong.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
    SetLong(hwnd, GWL_EXSTYLE, GetLong(hwnd, GWL_EXSTYLE) | add)


def _exclude_from_capture(widget) -> bool:
    """WDA_EXCLUDEFROMCAPTURE (Win10 2004+): visible to the user, absent from
    screenshots, so our UI never pollutes what the model sees."""
    import os

    if os.environ.get("UPDRAFT_SHOW_IN_CAPTURE"):  # for screenshots of the UI itself
        return False
    u = ctypes.windll.user32
    hwnd = u.GetParent(widget.winfo_id()) or widget.winfo_id()
    return bool(u.SetWindowDisplayAffinity(hwnd, 0x11))


class DesktopUI:
    def __init__(self, gate: Gate, hub: Hub, panel_url: str | None, virtual_rect, primary_rect,
                 companion: bool = True) -> None:
        self.gate, self.hub, self.panel_url = gate, hub, panel_url
        self.with_companion = companion
        self.vrect = virtual_rect  # left, top, width, height
        self.prect = primary_rect
        self.q: queue.Queue = queue.Queue()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="updraft-ui")
        self._hold_job = None
        self._hold_start = 0.0
        self._thumb = None
        self._shown_version = -1

    # called from any thread
    def start(self) -> None:
        self.thread.start()
        self.ready.wait(5)
        self.hub.listeners.append(lambda: self.q.put(("refresh", None)))

    def post(self, kind: str, payload) -> None:
        if kind == "hide" and getattr(self, "capture_safe", False):
            return  # markers are already invisible to capture; keep them on screen
        self.q.put((kind, payload))
        if kind == "hide":
            time.sleep(0.06)  # give Tk a moment to clear markers before a capture

    # ------------------------------------------------------------ Tk thread
    def _run(self) -> None:
        import tkinter as tk

        self.tk = tk
        root = self.root = tk.Tk()
        root.withdraw()
        self._build_overlay()
        if self.with_companion:
            self._build_companion()
        self.ready.set()
        root.after(50, self._pump)
        root.mainloop()

    def _build_overlay(self) -> None:
        tk = self.tk
        l, t, w, h = self.vrect
        ov = self.ov = tk.Toplevel(self.root)
        ov.title("updraft overlay")
        ov.overrideredirect(True)
        ov.geometry(f"{w}x{h}+{l}+{t}")
        ov.configure(bg=KEY)
        ov.attributes("-transparentcolor", KEY)
        ov.attributes("-topmost", True)
        self.cv = tk.Canvas(ov, bg=KEY, highlightthickness=0, width=w, height=h)
        self.cv.pack(fill="both", expand=True)
        ov.update_idletasks()
        _exstyle(ov, WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        self.capture_safe = _exclude_from_capture(ov)
        ov.withdraw()
        self._ov_clear_job = None

    def _build_companion(self) -> None:
        tk = self.tk
        c = self.comp = tk.Toplevel(self.root)
        c.title("updraft companion")
        c.overrideredirect(True)
        c.attributes("-topmost", True)
        c.configure(bg=BG, highlightbackground=LINE, highlightthickness=1)
        pl, pt, pw, ph = self.prect
        self.cw = 400
        c.geometry(f"{self.cw}x10+{pl + pw - self.cw - 24}+{pt + 24}")

        head = tk.Frame(c, bg=BG)
        head.pack(fill="x", padx=14, pady=(12, 6))
        self.dot = tk.Canvas(head, width=14, height=14, bg=BG, highlightthickness=0)
        self.dot.pack(side="left")
        self.dot_id = self.dot.create_oval(2, 2, 12, 12, fill=ICE, outline="")
        tk.Label(head, text="updraft", font=(FONT, 13, "bold"), fg=INK, bg=BG).pack(side="left", padx=(6, 0))
        tk.Label(head, text=f" · {self.hub.mode}", font=(FONT, 10), fg=DIM, bg=BG).pack(side="left")
        self.btn_close = tk.Label(head, text="⤢", font=(FONT, 12), fg=DIM, bg=BG, cursor="hand2")
        self.btn_close.pack(side="right")
        self.btn_close.bind("<Button-1>", lambda e: self._open_panel())
        # drag to move
        for w in (head,):
            w.bind("<ButtonPress-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)

        self.status = tk.Label(c, text="", font=(FONT, 10), fg=DIM, bg=BG, anchor="e", justify="right",
                               wraplength=self.cw - 28)
        self.status.pack(fill="x", padx=14)

        self.body = tk.Frame(c, bg=BG)
        self.body.pack(fill="x", padx=14, pady=(8, 0))
        self.thumb = tk.Label(self.body, bg=CARD, bd=0)
        self.actions = tk.Label(self.body, text="", font=(FONT, 10), fg=INK, bg=CARD, anchor="w",
                                justify="left", wraplength=self.cw - 48, padx=10, pady=8)

        self.hold = tk.Canvas(self.body, height=46, bg=CARD, highlightthickness=0, cursor="hand2")
        self.hold.bind("<ButtonPress-1>", self._hold_down)
        self.hold.bind("<ButtonRelease-1>", self._hold_up)
        self.hold.bind("<Leave>", self._hold_up)

        row = tk.Frame(c, bg=BG)
        row.pack(fill="x", padx=14, pady=(8, 14))
        self.btn_stop = tk.Label(row, text="■  עצור הכל", font=(FONT, 11, "bold"), fg="#fff", bg=DANGER,
                                 padx=14, pady=8, cursor="hand2")
        self.btn_stop.pack(side="right")
        self.btn_stop.bind("<Button-1>", lambda e: self._stop())
        self.btn_cancel = tk.Label(row, text="בטל", font=(FONT, 10), fg=INK, bg=CARD, padx=12, pady=8,
                                   cursor="hand2")
        self.btn_cancel.bind("<Button-1>", lambda e: self._cancel())
        self.btn_panel = tk.Label(row, text="פאנל מלא ⤢", font=(FONT, 10), fg=DIM, bg=BG, padx=6, pady=8,
                                  cursor="hand2")
        self.btn_panel.pack(side="left")
        self.btn_panel.bind("<Button-1>", lambda e: self._open_panel())
        c.update_idletasks()
        _exstyle(c, WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        _exclude_from_capture(c)
        self._render()

    # -- companion behaviour
    def _drag_start(self, e):
        self._dx, self._dy = e.x_root - self.comp.winfo_x(), e.y_root - self.comp.winfo_y()

    def _drag_move(self, e):
        self.comp.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    def _open_panel(self):
        if self.panel_url:
            webbrowser.open(self.panel_url)

    def _stop(self):
        self.gate.stop()
        self.hub.event("stop", "■ עצירה מהחלון הצף / STOP from companion")
        self.hub.set_status("■ נעצר / STOPPED", working=False)

    def _cancel(self):
        self.gate.deny()
        self.hub.event("cancel", "בוטל מהחלון הצף / cancelled from companion")

    def _hold_ms(self) -> int:
        p = self.hub.pending
        return 1500 if p and p.irreversible else 550

    def _hold_down(self, _e):
        if not self.hub.pending:
            return
        self._hold_start = time.monotonic()
        self._hold_tick()

    def _hold_tick(self):
        frac = (time.monotonic() - self._hold_start) * 1000 / self._hold_ms()
        self._draw_hold(min(1.0, frac))
        if frac >= 1.0:
            self._hold_job = None
            p = self.hub.pending
            try:
                self.gate.authorize(confirm_irreversible=bool(p and p.irreversible))
                self.hub.event("approve", "✓ אושר בחלון הצף / approved in companion")
            except GateError as ex:
                self.hub.event("error", str(ex))
            return
        self._hold_job = self.root.after(16, self._hold_tick)

    def _hold_up(self, _e):
        if self._hold_job:
            self.root.after_cancel(self._hold_job)
            self._hold_job = None
            self._draw_hold(0.0)

    def _draw_hold(self, frac: float):
        p = self.hub.pending
        irr = bool(p and p.irreversible)
        col = DANGER if irr else SIGNAL
        h = self.hold
        h.delete("all")
        w = self.cw - 28
        h.create_rectangle(1, 1, w - 2, 45, fill=CARD, outline=col, width=2)
        if frac > 0:
            h.create_rectangle(0, 0, int(w * frac), 46, fill=col, outline="")
        label = "החזק לאישור בלתי הפיך" if irr else "החזק כדי לאשר ולהריץ"
        h.create_text(w // 2, 23, text=label, font=(FONT, 11, "bold"), fill=BG if frac > 0.5 else INK)

    def _render(self):
        p = self.hub.pending
        st = self.hub.status
        self.status.configure(text=st.split(" / ")[0])
        color = DANGER if self.gate.stopped else (SIGNAL if p else (ICE if not self.hub.working else SIGNAL))
        self.dot.itemconfigure(self.dot_id, fill=color)
        for w in (self.thumb, self.actions, self.hold):
            w.pack_forget()
        self.btn_cancel.pack_forget()
        if p:
            try:
                from PIL import Image, ImageTk

                im = Image.open(io.BytesIO(p.image))
                tw = self.cw - 28
                im = im.resize((tw, max(1, int(im.size[1] * tw / im.size[0]))), Image.LANCZOS)
                self._thumb = ImageTk.PhotoImage(im)
                self.thumb.configure(image=self._thumb)
                self.thumb.pack(fill="x")
            except Exception:
                pass
            lines = p.actions[:7] + (["…"] if len(p.actions) > 7 else [])
            tgt = f"→ {p.target}\n" if p.target else ""
            warn = "⚠ כולל פעולה בלתי הפיכה\n" if p.irreversible else ""
            self.actions.configure(text=warn + tgt + "\n".join(lines), fg=INK)
            self.actions.pack(fill="x", pady=(6, 6))
            self.hold.configure(width=self.cw - 28)
            self.hold.pack(fill="x")
            self._draw_hold(0.0)
            self.btn_cancel.pack(side="right", padx=(0, 8))
        self.comp.update_idletasks()
        self.comp.geometry(f"{self.cw}x{self.comp.winfo_reqheight()}")

    # -- overlay drawing
    def _ov_show(self, seconds: float):
        self.ov.deiconify()
        self.ov.attributes("-topmost", True)
        if self._ov_clear_job:
            self.root.after_cancel(self._ov_clear_job)
        self._ov_clear_job = self.root.after(int(seconds * 1000), self._ov_hide)

    def _ov_hide(self):
        self.cv.delete("all")
        self.ov.withdraw()
        self._ov_clear_job = None

    def _xy(self, x, y):
        return x - self.vrect[0], y - self.vrect[1]

    def _guide(self, payload):
        self.cv.delete("all")
        for i, m in enumerate(payload["markers"], start=1):
            x, y = self._xy(m["x"], m["y"])
            kind = m.get("kind", "circle")
            r = 30
            if kind == "arrow":
                self.cv.create_line(x - 120, y - 120, x - 10, y - 10, fill=ICE, width=6, arrow="last",
                                    arrowshape=(26, 30, 10))
            elif kind == "box":
                self.cv.create_rectangle(x - 70, y - 34, x + 70, y + 34, outline=ICE, width=5)
            elif kind == "crosshair":
                self.cv.create_line(x - 50, y, x + 50, y, fill=ICE, width=4)
                self.cv.create_line(x, y - 50, x, y + 50, fill=ICE, width=4)
            else:
                self.cv.create_oval(x - r, y - r, x + r, y + r, outline=ICE, width=6)
                self.cv.create_oval(x - r - 12, y - r - 12, x + r + 12, y + r + 12, outline=SIGNAL, width=2)
            if m.get("label"):
                tid = self.cv.create_text(x + r + 22, y + 4, text=m["label"], anchor="w",
                                          font=(FONT, 16, "bold"), fill="#FFFFFF")
                bx = self.cv.bbox(tid)
                rid = self.cv.create_rectangle(bx[0] - 12, bx[1] - 6, bx[2] + 12, bx[3] + 6, fill=ICE, outline="")
                self.cv.tag_raise(tid, rid)
        self._ov_show(payload.get("seconds", 6))

    def _pulse(self, payload):
        x, y = self._xy(payload["x"], payload["y"])
        col = DANGER if payload.get("danger") else SIGNAL
        ids = [self.cv.create_oval(x - 18, y - 18, x + 18, y + 18, outline=col, width=5)]
        self._ov_show(0.7)

        def grow(step=0):
            if step > 8:
                for i in ids:
                    self.cv.delete(i)
                return
            r = 18 + step * 5
            self.cv.coords(ids[0], x - r, y - r, x + r, y + r)
            self.root.after(30, lambda: grow(step + 1))

        grow()

    def _pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "hide":
                    self._ov_hide()
                elif kind == "guide":
                    self._guide(payload)
                elif kind == "pulse":
                    self._pulse(payload)
                elif kind in ("refresh", "pending", "idle") and self.with_companion:
                    if self.hub.version != self._shown_version:
                        self._shown_version = self.hub.version
                        self._render()
        except queue.Empty:
            pass
        except Exception:
            pass
        self.root.after(40, self._pump)
