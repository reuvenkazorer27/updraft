"""Smoke run on a real Mac (CI's macOS runner): the desktop layer and the orb, with screenshots.

    python scripts/mac_smoke.py OUT_DIR

Prints one line per check and saves what the screen looked like, so a person can look.
Typing and clicking need Accessibility; where the machine has not granted it, those
checks say so instead of failing the run."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from updraft.actions import Action
from updraft.desktop.mac import MacDesktop, accessibility_ok, screen_recording_ok


def main(out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    d = MacDesktop()
    print(f"accessibility={accessibility_ok()} screen_recording={screen_recording_ok()}")
    mons = d.monitors()
    print("monitors:", [(m.width, m.height, m.primary) for m in mons])
    m = next(x for x in mons if x.primary)
    d.capture(m.left, m.top, m.width, m.height).save(out / "1-screen.png")
    print("apps:", len(d.apps()), [a.name for a in d.apps()][:8])

    w = d.launch("TextEdit", "TextEdit")
    print("launched:", w.label if w else None)
    time.sleep(2)
    d.apply(Action("key", key="ctrl+n"))  # a new document (cmd+n on a Mac)
    time.sleep(1)
    fg = d.foreground()
    print("foreground:", fg.label if fg else None, fg.rect if fg else None)
    print("focus point:", d.focus_point())
    _, els = d.elements(None, 40)
    print("elements:", len(els), [(e.role, e.name) for e in els[:10]])
    a = Action("type", text="Hello from Updraft on a Mac · שלום")
    d.apply(a)
    time.sleep(0.8)
    d.capture(m.left, m.top, m.width, m.height).save(out / "2-textedit.png")
    _, els = d.elements(None, 80)  # read it back the way the brain would, through Accessibility
    txt = " | ".join(e.value for e in els if e.role == "edit" and e.value)
    print("TextEdit has:", repr(txt))
    print("buttons the brain could click:", [e.name for e in els if e.role == "button"][:8])

    # switch away and back by window id, the way focus_window does
    te = d.foreground()
    d.launch("Finder", "Finder")
    time.sleep(1)
    print("after opening Finder, in front:", d.foreground().process)
    back = d.focus(te.id)
    print("focus_window back to", te.id, "->", back.process, back.title)

    # the hotkey tap: a key press that does not carry Updraft's tag counts as the user's
    import Quartz

    from updraft.desktop.mac import HotkeyHook

    hits = []
    hook = HotkeyHook(lambda: hits.append("stop"), lambda: hits.append("approve"), lambda: hits.append("mic"))
    print("hotkey tap:", "on" if hook.start() else "OFF (no Accessibility)")
    for down in (True, False):  # Option+Space, untagged, as if typed
        ev = Quartz.CGEventCreateKeyboardEvent(None, 49, down)
        Quartz.CGEventSetFlags(ev, Quartz.kCGEventFlagMaskAlternate)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    for _ in range(2):  # Esc Esc
        for down in (True, False):
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateKeyboardEvent(None, 53, down))
    time.sleep(0.8)
    print("hotkeys heard:", hits)

    # the speech page in a hidden browser app window: it reports the voices it has
    from updraft.ear_mac import MacEar, find_browser
    from updraft.gate import Gate
    from updraft.hub import Hub
    from updraft.panel import Panel

    hub = Hub("mock", log_dir=None)
    panel = Panel(Gate(), hub).start()
    print("speech browser:", find_browser())
    ear = MacEar(panel.url + "ear", profile="smoke-ear")
    if ear.start():
        for _ in range(60):
            if hub.voices:
                break
            time.sleep(0.5)
        he = [v for v in hub.voices if "[he" in v]
        print(f"speech page voices: {len(hub.voices)} ({len(he)} Hebrew: {he[:3]})")
        d.capture(m.left, m.top, m.width, m.height).save(out / "6-after-ear.png")
        ear.close()

    # the orb, its menu, and the agent cursor
    from updraft.orb import Orb, system_scale, work_area

    h = Hub("mock", log_dir=None)
    h.on_brain_switch = lambda kind: None
    h.accounts = {"claude": {"signed_in": True, "plan": "pro", "windows": [{"label": "5h", "used": 40}]},
                  "chatgpt": {"signed_in": False, "installed": False}, "gemini": {"signed_in": False, "installed": True}}
    o = Orb(h, Gate(), "http://127.0.0.1:1/", work_area(), system_scale())
    t0 = time.monotonic()
    shots = {}

    def until():
        t = time.monotonic() - t0
        if t > 1.0 and "orb" not in shots:
            shots["orb"] = 1
            d.capture(m.left, m.top, m.width, m.height).save(out / "3-orb.png")
            o._menu()
        elif t > 2.0 and "menu" not in shots:
            shots["menu"] = 1
            d.capture(m.left, m.top, m.width, m.height).save(out / "4-menu.png")
            o._close_menu()
            o.point(m.left + m.width // 2, m.top + m.height // 2, "Click here")
        elif t > 3.2 and "cursor" not in shots:
            shots["cursor"] = 1
            d.capture(m.left, m.top, m.width, m.height).save(out / "5-cursor.png")
        return t > 3.6

    o.run_main(until)
    print("orb windows:", {"orb": o.orb.size, "menu": o.menu.size, "cursor": o.cursor.size})
    ok = bool(mons) and "Hello from Updraft" in txt
    print("RESULT:", "typing reached TextEdit" if ok else "typing did NOT reach TextEdit (see screenshots)")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else "mac-smoke")))
