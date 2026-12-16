"""updraft command line.

  updraft live                                        # hands-free: talk to your computer
  updraft go "פתח את פנקס הרשימות וכתוב רשימת קניות"   # one-shot: Claude Code + updraft
  updraft install                                     # add to Claude Code permanently
  updraft serve --real | --mock                       # MCP server (Claude Code runs this)
  updraft doctor | demo
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser
from importlib import resources
from pathlib import Path

from . import __version__

SKILL_DIR = Path.home() / ".claude" / "skills" / "updraft"


def _eprint(*a) -> None:
    print(*a, file=sys.stderr, flush=True)


def _skill_text() -> str:
    return resources.files("updraft").joinpath("skill.md").read_text(encoding="utf-8")


def _server_cmd(mode: str) -> list[str]:
    return [sys.executable, "-m", "updraft", "serve", f"--{mode}"]


# ------------------------------------------------------------------ serve
def _own_window_at(x: int, y: int) -> bool:
    if sys.platform == "darwin":
        from .desktop.mac import own_window_at

        return own_window_at(x, y)
    import ctypes
    from ctypes import wintypes

    u = ctypes.windll.user32
    h = u.WindowFromPoint(wintypes.POINT(x, y))
    h = u.GetAncestor(h, 2) or h
    b = ctypes.create_unicode_buffer(256)
    u.GetWindowTextW(h, b, 256)
    return "updraft" in b.value.lower()


def make_runtime(mode: str, open_panel: bool, companion: bool, port: int = 0, surface: str = "companion"):
    from .gate import Gate
    from .hub import Hub
    from .panel import Panel
    from .session import Session

    gate, hub = Gate(), Hub(mode)
    if sys.platform == "win32":
        from .desktop.windows import make_dpi_aware  # noqa: F401  (importing sets per-monitor DPI awareness)
    if mode == "real":
        if sys.platform == "win32":
            from .desktop.windows import HotkeyHook, WindowsDesktop

            desktop = WindowsDesktop()
        elif sys.platform == "darwin":
            from .desktop.mac import HotkeyHook, MacDesktop, accessibility_ok, screen_recording_ok

            if not screen_recording_ok(prompt=True):
                _eprint("[updraft] macOS: allow Screen Recording for this terminal (System Settings > Privacy & Security), then restart it")
            if not accessibility_ok(prompt=True):
                _eprint("[updraft] macOS: allow Accessibility for this terminal (System Settings > Privacy & Security), then restart it")
            desktop = MacDesktop()
        else:
            raise SystemExit("real desktop control is implemented for Windows and macOS; use --mock elsewhere")
    else:
        from .desktop.mock import MockDesktop

        desktop = MockDesktop()
    panel = Panel(gate, hub, port).start()
    _eprint(f"[updraft] approval panel: {panel.url}")

    overlay = None
    orb = None
    ui = None
    if companion and sys.platform == "darwin" and surface == "orb":
        from .ear_mac import MacEar
        from .orb import Orb, system_scale, work_area

        if not MacEar(panel.url + "ear").start():
            raise SystemExit("live mode needs Microsoft Edge or Google Chrome (its speech recognition powers the mic)")
        orb = Orb(hub, gate, panel.url, work_area(), system_scale())
        orb.start()  # the windows appear when `live` runs the main loop
    if companion and sys.platform == "win32":
        try:
            from .ui_tk import DesktopUI

            mons = desktop.monitors() if mode == "real" else None
            if mons:
                vl = min(m.left for m in mons); vt = min(m.top for m in mons)
                vr = max(m.left + m.width for m in mons); vb = max(m.top + m.height for m in mons)
                prim = next((m for m in mons if m.primary), mons[0])
                vrect, prect = (vl, vt, vr - vl, vb - vt), (prim.left, prim.top, prim.width, prim.height)
            else:
                import ctypes

                u = ctypes.windll.user32
                w, h = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
                vrect = prect = (0, 0, w, h)
            edge_ok = False
            if surface == "orb":
                from .companion_window import EdgeCompanion
                from .orb import Orb, system_scale, work_area

                ear = EdgeCompanion(panel.url + "ear", prect, title_prefix="updraft · ear", size=(360, 240),
                                    anchor="hidden", profile="edge-ear", mic=True)
                if not ear.start():
                    raise SystemExit("live mode needs Microsoft Edge (its speech recognition powers the mic)")
                orb = Orb(hub, gate, panel.url, work_area(), system_scale())
                orb.start()
                edge_ok = True
            elif not os.environ.get("UPDRAFT_TK_COMPANION"):
                from .companion_window import EdgeCompanion

                edge_ok = EdgeCompanion(panel.url + "companion", prect).start()
            ui = DesktopUI(gate, hub, panel.url, vrect, prect, companion=not edge_ok)
            ui.start()
            if mode == "real":
                overlay = ui.post
            else:  # the mock desktop is not the real screen: no guide markers on it
                overlay = lambda kind, payload: ui.post(kind, payload) if kind in ("pending", "idle") else None  # noqa: E731
        except Exception as e:  # Tk missing or no desktop session
            _eprint(f"[updraft] companion window unavailable: {e}")
    if orb is not None and mode == "real":
        tk_overlay = overlay

        def overlay(kind, payload, _tk=tk_overlay, _orb=orb):  # noqa: F811
            if kind == "pulse" and payload:  # the agent cursor shows where Updraft acts
                return _orb.point(payload["x"], payload["y"], payload.get("label", ""), payload.get("danger", False))
            if _tk:
                _tk(kind, payload)
    if orb is not None and mode == "real" and overlay is None:  # macOS: the orb is the only on-screen layer
        def overlay(kind, payload, _orb=orb):  # noqa: F811
            if kind == "pulse" and payload:
                return _orb.point(payload["x"], payload["y"], payload.get("label", ""), payload.get("danger", False))
    session = Session(desktop, gate, hub, overlay)
    session.orb = orb
    if orb is not None and mode == "real":
        session.point_delay = 0.05  # plus however long the cursor's glide takes

    if mode == "real":
        def on_stop():
            hub.listening = False
            gate.stop()
            if hub.on_interrupt:
                hub.on_interrupt()
            hub.event("stop", "■ Esc Esc - עצירה / STOP")
            hub.set_status("■ נעצר / STOPPED", working=False)

        def on_approve():
            try:
                gate.authorize(confirm_irreversible=False)
                hub.event("approve", "✓ אושר ב-Ctrl+Shift+Enter / approved by hotkey")
            except Exception as e:
                hub.event("error", f"Ctrl+Shift+Enter: {e}")

        def on_mic():
            hub.listening = not hub.listening
            if hub.listening:
                gate.resume()
            else:
                hub.heard = ""
            hub.bump()

        def on_mic_down():  # hold-to-talk: Ctrl+Space went down
            hub.listening = True
            gate.resume()
            hub.bump()

        def on_mic_up():  # ...and came up: the speech page sends what it heard
            hub.listening = False
            hub.bump()

        def on_physical(kind, x=0, y=0):
            # you touched the mouse or keyboard while Updraft was acting: you win
            if not session.executing:
                return
            if kind == "click" and _own_window_at(x, y):
                return  # clicking the orb (e.g. to talk) is not taking over
            gate.stop()
            hub.event("stop", "✋ עצרתי, לקחת שליטה / paused: you took over")

        live = surface == "orb"
        ok = HotkeyHook(on_stop, on_approve, on_mic if live else None, on_physical,
                        on_mic_down=on_mic_down if live else None, on_mic_up=on_mic_up if live else None,
                        hold=lambda: hub.hold_to_talk).start()
        if ok is False:
            _eprint("[updraft] hotkeys are off: allow Accessibility for this terminal, then restart Updraft")
    if open_panel:
        webbrowser.open(panel.url)
    return session, panel, ui


def cmd_serve(a) -> int:
    if a.mock == a.real:
        raise SystemExit("choose exactly one: --mock (virtual desktop) or --real (control this machine)")
    mode = "real" if a.real else "mock"
    session, panel, _ui = make_runtime(mode, open_panel=a.open_panel, companion=not a.no_companion, port=a.port)
    from .mcp_server import build

    build(session).run("stdio")
    return 0


# ------------------------------------------------------------------ live
def _route_instant(session, brain) -> None:
    """Short unambiguous commands run locally in milliseconds; the rest go to Claude."""
    import threading
    import time

    from .instant import Instant, run as run_instant

    hub, inst = session.hub, Instant()

    from .lexicon import USER_FILE_NAME, load_user_terms, normalize
    from .session import HOME_DIR

    def route(text: str) -> None:
        load_user_terms(HOME_DIR / USER_FILE_NAME)
        text = normalize(text)  # "אס קיו אל" -> SQL, "גיטהאב נקודה קום" -> github.com
        plan = inst.match(text) if hub.brain not in ("thinking", "starting") else None
        if plan is None:
            brain.send(text)
            return
        hub.says.append({"t": time.time(), "kind": "you", "text": text[:2000]})
        hub.event("goal", text[:300], instant=plan.kind)

        def job():
            t0 = time.perf_counter()
            out = run_instant(session, plan)
            ms = (time.perf_counter() - t0) * 1000
            if "executed" not in out:
                brain.send(text, echo=False)  # refused or not approved: let the brain look and decide
                return
            say = (plan.say or {}).get(hub.lang) or plan.kind
            hub.event("timing", f"instant {plan.kind} {ms:.0f} ms", instant_ms=round(ms))
            hub.say(say, kind="answer")  # the timing stays in the log, not in what it says
            brain.local_notes.append(f"user said '{text}' -> {plan.kind} {plan.key or plan.text or plan.dy}")

        threading.Thread(target=job, daemon=True, name="updraft-instant").start()

    hub.on_utterance = route


def cmd_live(a) -> int:
    """Hands-free voice mode: a small floating orb, one continuous
    Claude Code session behind it, autopilot for reversible steps."""
    import time

    from .brain import BrainHost, saved_brain
    from .mcp_server import serve_http

    mode = "mock" if a.mock else "real"
    session, panel, _ui = make_runtime(mode, open_panel=a.open_panel, companion=True, port=a.port, surface="orb")
    session.gate.autopilot = not a.approve_each
    session.live_default_foreground = True
    url = serve_http(session)
    brain = BrainHost(session.hub, url, a.brain or saved_brain(), model=a.model,
                      memory_block=session.memory.prompt_block())
    session.hub.on_brain_switch = lambda kind: threading.Thread(
        target=brain.start, args=(kind, True), daemon=True, name="updraft-brain-switch").start()
    if not brain.start():
        return 1
    _route_instant(session, brain)
    _eprint(f"[updraft] brain: {brain.brain.NAME}")
    from .orb import MIC_KEY

    _eprint(f"[updraft] LIVE. Click the orb or {MIC_KEY} to talk. Hold the orb to approve, Esc Esc to stop, right-click for the menu.")
    _eprint(f"[updraft] control room: {panel.url}")
    if a.say:
        session.hub.on_utterance(" ".join(a.say))
    try:
        if getattr(session, "orb", None) is not None and sys.platform == "darwin":
            session.orb.run_main(lambda: session.hub.quit)  # Cocoa runs on the main thread
        while not session.hub.quit:  # stays up if a brain fails, so another can be picked from the menu
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        brain.close()
    return 0


# ------------------------------------------------------------------ go / install
def _find_claude() -> str:
    exe = shutil.which("claude") or shutil.which("claude.cmd") or shutil.which("claude.exe")
    if not exe:
        raise SystemExit("Claude Code CLI ('claude') was not found on PATH. Install it from https://claude.com/claude-code")
    return exe


def cmd_go(a) -> int:
    claude = _find_claude()
    mode = "mock" if a.mock else "real"
    cfg = {"mcpServers": {"updraft": {"command": _server_cmd(mode)[0], "args": _server_cmd(mode)[1:]}}}
    tmp = Path(tempfile.gettempdir()) / f"updraft-mcp-{os.getpid()}.json"
    tmp.write_text(json.dumps(cfg), encoding="utf-8")
    skill = _skill_text().split("---", 2)[-1].strip()
    goal = " ".join(a.goal).strip()
    args = [claude, "--mcp-config", str(tmp), "--allowedTools", "mcp__updraft",
            "--append-system-prompt", skill]
    if goal:
        args.append(goal)
    _eprint(f"[updraft] starting Claude Code with updraft ({mode}). Approve each step in the companion window.")
    try:
        return subprocess.call(args)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def cmd_install(a) -> int:
    mode = "mock" if a.mock else "real"
    add = ["claude", "mcp", "add", "--scope", "user", "updraft", "--", *_server_cmd(mode)]
    steps = [("register MCP server", add), ("install skill", ["write", str(SKILL_DIR / "SKILL.md")])]
    if a.dry_run:
        for name, cmd in steps:
            print(f"{name}: {' '.join(cmd)}")
        return 0
    claude = _find_claude()
    subprocess.call([claude, "mcp", "remove", "--scope", "user", "updraft"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rc = subprocess.call([claude, *add[1:]])
    if rc != 0:
        return rc
    SKILL_DIR.mkdir(parents=True, exist_ok=True)
    (SKILL_DIR / "SKILL.md").write_text(_skill_text(), encoding="utf-8")
    print(f"installed. skill: {SKILL_DIR / 'SKILL.md'}")
    print("Open Claude Code anywhere and ask, e.g.: תפתח את פנקס הרשימות ותכתוב בו רשימת קניות  (or type /updraft)")
    return 0


def cmd_uninstall(a) -> int:
    claude = _find_claude()
    subprocess.call([claude, "mcp", "remove", "--scope", "user", "updraft"])
    f = SKILL_DIR / "SKILL.md"
    if f.exists():
        f.unlink()
        SKILL_DIR.rmdir()
    print("removed")
    return 0


# ------------------------------------------------------------------ doctor / demo
def cmd_doctor(a) -> int:
    ok = True
    print(f"updraft {__version__}  ·  python {sys.version.split()[0]}  ·  {sys.platform}")
    from .brain_agy import find_agy
    from .brain_codex import find_codex

    claude, codex, agy = shutil.which("claude"), find_codex(), find_agy()
    print(f"[{'ok' if claude else '..'}] Claude Code CLI (brain: claude): {claude or 'not found on PATH'}")
    print(f"[{'ok' if codex else '..'}] Codex CLI (brain: chatgpt): {codex or 'not installed (npm install -g @openai/codex)'}")
    print(f"[{'ok' if agy else '..'}] Antigravity CLI (brain: gemini): {agy or 'not installed (see README)'}")
    if not (claude or codex or agy):
        print("[!!] no brain: install Claude Code, Codex CLI or Antigravity CLI and sign in")
        ok = False
    if sys.platform not in ("win32", "darwin"):
        print("[!!] real desktop control needs Windows or macOS; --mock works everywhere")
        return 1
    if sys.platform == "darwin":
        from .desktop.mac import accessibility_ok, open_privacy_pane, screen_recording_ok
        from .ear_mac import find_browser

        for name, good, pane in (("Accessibility (keys, clicks, reading buttons)", accessibility_ok(), "Accessibility"),
                                 ("Screen Recording (seeing the screen)", screen_recording_ok(), "ScreenCapture")):
            print(f"[{'ok' if good else '!!'}] {name}" + ("" if good else ": opening the settings page; allow this terminal, then restart it"))
            if not good:
                ok = False
                open_privacy_pane(pane)
        b = find_browser()
        print(f"[{'ok' if b else '!!'}] speech browser: {b or 'install Microsoft Edge or Google Chrome'}")
        ok = ok and bool(b)
    try:
        if sys.platform == "darwin":
            from .desktop.mac import MacDesktop as WindowsDesktop
        else:
            from .desktop.windows import WindowsDesktop

        d = WindowsDesktop()
        mons = d.monitors()
        for m in mons:
            print(f"[ok] monitor {m.index}: {m.width}x{m.height} at ({m.left},{m.top}){' primary' if m.primary else ''}")
        img = d.capture(mons[0].left, mons[0].top, 200, 200)
        print(f"[ok] screen capture works ({img.size[0]}x{img.size[1]} test)")
        fg = d.foreground()
        print(f"[ok] foreground window: {fg.label if fg else '-'}")
        info, els = d.elements(None, 30)
        api = "Accessibility" if sys.platform == "darwin" else "UI Automation"
        print(f"[{'ok' if els else '..'}] {api}: {len(els)} element(s) in the foreground window")
        print(f"[ok] {len(d.list_windows())} top-level windows visible")
    except Exception as e:
        ok = False
        print(f"[!!] desktop backend: {e}")
    if sys.platform == "win32":
        try:
            import tkinter  # noqa: F401

            print("[ok] Tk available (companion window + guide overlay)")
        except Exception:
            print("[..] Tk missing: no companion window; use the browser panel")
    return 0 if ok else 1


def cmd_demo(a) -> int:
    """Scripted run on the virtual desktop. Auto-approves (it's a demo), writes frames."""
    from .desktop.mock import MockDesktop
    from .gate import Gate
    from .hub import Hub
    from .session import Session
    import threading

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    gate, hub = Gate(), Hub("mock", log_dir=out)
    desk = MockDesktop()
    s = Session(desk, gate, hub)
    text = "רשימת קניות: חלב, לחם, hummus 2x"
    n = 0

    def save(parts, name):
        nonlocal n
        for p in parts:
            if isinstance(p, tuple):
                n += 1
                (out / f"{n:02d}-{name}.{p[1].replace('jpeg', 'jpg')}").write_bytes(p[0])

    def approve_soon():
        def go():
            import time

            time.sleep(0.2)
            p = hub.pending
            gate.authorize(confirm_irreversible=bool(p and p.irreversible))
        threading.Thread(target=go, daemon=True).start()

    save(s.capture(), "capture")
    save(s.list_elements(), "elements")
    for name, acts in [
        ("new-note", [{"type": "click", "element": "e1"}]),
        ("type", [{"type": "click", "x": 400, "y": 300}, {"type": "type", "text": text}]),
        ("star", [{"type": "click", "element": "e3"}]),
        ("send", [{"type": "click", "element": "e2", "irreversible": True}]),
    ]:
        if name == "star" or name == "send":
            s.list_elements(image=False)
        r = s.preview(acts, comment=name)
        save(r, f"preview-{name}")
        approve_soon()
        save(s.execute(r[0].split("preview_key: ")[1].split()[0], 5), f"after-{name}")
    print(f"note: {desk.note_text!r}  starred={desk.starred}  sent={desk.sent}")
    print(f"frames in {out.resolve()}")
    return 0


def cmd_dev_ui(a) -> int:
    """For UI work: virtual desktop + panel on a fixed port, cycling through
    every state (normal pending, irreversible pending, running, stopped, idle).
    Approving/cancelling in the page drives the real flow."""
    import time

    session, panel, _ui = make_runtime("mock", open_panel=False, companion=False, port=a.port)
    print(f"panel:     {panel.url}", flush=True)
    print(f"companion: {panel.url}companion", flush=True)
    hub = session.hub
    hub.add_note("goal", "תפתח פתק חדש ותכתוב בו רשימת קניות")
    scen = [
        ("פותח פתק חדש וכותב את הרשימה", [{"type": "click", "element": "e1"}, {"type": "click", "x": 400, "y": 300},
                                         {"type": "type", "text": "רשימת קניות: חלב, לחם, hummus"}]),
        ("מסמן בכוכב", [{"type": "click", "element": "e3"}]),
        ("שולח את הפתק", [{"type": "click", "element": "e2", "irreversible": True, "label": "שלח"}]),
    ]
    i = 0
    while True:
        session.capture()
        session.list_elements(image=False)
        comment, acts = scen[i % len(scen)]
        try:
            r = session.preview(acts, comment=comment)
            key = r[0].split("preview_key: ")[1].split()[0]
            session.execute(key, a.wait)
        except Exception as e:  # noqa: BLE001
            hub.event("error", str(e))
        time.sleep(a.idle)
        if i % len(scen) == len(scen) - 1:
            session.desktop.__init__()  # fresh virtual desktop for the next round
            hub.set_status("ממתין למשימה / waiting for a task", working=False)
            time.sleep(a.idle)
        i += 1


def startup_dir() -> Path:
    return Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def cmd_autostart(a) -> int:
    """Start `updraft live` hidden when you sign in to Windows (a small script in your Startup folder)."""
    target = Path(a.dir) if a.dir else startup_dir()
    script = target / "Updraft.vbs"
    if a.action == "status":
        print(f"autostart is {'ON' if script.is_file() else 'off'} ({script})")
        return 0
    if a.action == "off":
        if script.is_file():
            script.unlink()
        print("autostart off")
        return 0
    here = Path(sys.executable).with_name("updraft.exe")  # the install that is running now
    exe = str(here) if here.is_file() else (shutil.which("updraft") or str(here))
    if not Path(exe).is_file():
        _eprint(f"[updraft] could not find updraft.exe next to {sys.executable}")
        return 1
    args = " --approve-each" if a.approve_each else ""
    target.mkdir(parents=True, exist_ok=True)
    # wscript runs it with no console window; the orb is the only thing that appears
    script.write_text('CreateObject("WScript.Shell").Run """' + exe + '"" live' + args + '", 0, False\r\n', encoding="utf-16")  # BOM: wscript reads it as Unicode
    print(f"autostart on: Updraft starts when you sign in ({script})")
    return 0


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        for s in (sys.stdout, sys.stderr):
            try:
                s.reconfigure(encoding="utf-8")
            except Exception:
                pass
    p = argparse.ArgumentParser(prog="updraft", description="Updraft-style computer use for Claude Code, with you approving every step.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="MCP server over stdio (Claude Code starts this)")
    s.add_argument("--mock", action="store_true", help="virtual desktop; nothing real is touched")
    s.add_argument("--real", action="store_true", help="control this machine (with approval)")
    s.add_argument("--open-panel", action="store_true", help="also open the browser panel at start")
    s.add_argument("--no-companion", action="store_true", help="no always-on-top companion window")
    s.add_argument("--port", type=int, default=0, help="panel port (default random)")
    s.set_defaults(fn=cmd_serve)

    lv = sub.add_parser("live", help="hands-free voice mode: talk to your computer (Ctrl+Space)")
    lv.add_argument("--mock", action="store_true", help="virtual desktop instead of this machine")
    lv.add_argument("--approve-each", action="store_true", help="no autopilot: approve every step")
    lv.add_argument("--brain", default=None, choices=["claude", "chatgpt", "codex", "gemini", "agy"],
                    help="who thinks: claude (Claude Code), chatgpt (Codex CLI) or gemini (Antigravity CLI); default: last used, else claude")
    lv.add_argument("--model", default=None, help="model for the chosen brain (default: that CLI's default)")
    lv.add_argument("--open-panel", action="store_true", help="also open the full control room in the browser")
    lv.add_argument("--port", type=int, default=0)
    lv.add_argument("say", nargs="*", help="optional first instruction")
    lv.set_defaults(fn=cmd_live)

    g = sub.add_parser("go", help="open Claude Code with updraft attached, optionally with a goal")
    g.add_argument("goal", nargs="*")
    g.add_argument("--mock", action="store_true", help="practice on the virtual desktop")
    g.set_defaults(fn=cmd_go)

    i = sub.add_parser("install", help="register with Claude Code (user scope) and install the /updraft skill")
    i.add_argument("--mock", action="store_true")
    i.add_argument("--dry-run", action="store_true")
    i.set_defaults(fn=cmd_install)
    sub.add_parser("uninstall", help="remove from Claude Code").set_defaults(fn=cmd_uninstall)
    sub.add_parser("doctor", help="check this machine").set_defaults(fn=cmd_doctor)
    au = sub.add_parser("autostart", help="start the orb when you sign in to Windows: on | off | status")
    au.add_argument("action", choices=["on", "off", "status"])
    au.add_argument("--approve-each", action="store_true", help="start without autopilot")
    au.add_argument("--dir", default=None, help=argparse.SUPPRESS)
    au.set_defaults(fn=cmd_autostart)
    du = sub.add_parser("dev-ui", help=argparse.SUPPRESS)
    du.add_argument("--port", type=int, default=47821)
    du.add_argument("--wait", type=float, default=90.0, help="seconds each preview waits for a decision")
    du.add_argument("--idle", type=float, default=4.0)
    du.set_defaults(fn=cmd_dev_ui)
    d = sub.add_parser("demo", help="scripted run on the virtual desktop, frames saved to a folder")
    d.add_argument("--out", default="updraft-demo")
    d.set_defaults(fn=cmd_demo)

    a = p.parse_args(argv)
    return a.fn(a)
