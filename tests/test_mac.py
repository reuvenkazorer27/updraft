"""macOS pieces. The pure parts run everywhere; the rest only on a Mac (CI has a macOS job)."""
import sys

import pytest

mac = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")


def test_prompt_names_the_system(monkeypatch):
    from updraft import brain

    monkeypatch.setattr(brain.sys, "platform", "darwin")
    p = brain.platform_prompt()
    assert "macOS computer" in p and "Start menu" not in p and "⌘" in p
    monkeypatch.setattr(brain.sys, "platform", "win32")
    p = brain.platform_prompt()
    assert "Windows computer" in p and "{os_name}" not in p


@mac
def test_windows_chords_become_mac_chords():
    import Quartz

    from updraft.desktop.mac import KEYCODES, mac_chord

    assert mac_chord("ctrl+s") == (KEYCODES["s"], Quartz.kCGEventFlagMaskCommand)
    assert mac_chord("ctrl+tab")[1] == Quartz.kCGEventFlagMaskControl  # tab switching keeps Control
    assert mac_chord("alt+f4") == mac_chord("cmd+w")
    assert mac_chord("enter") == (36, 0)


@mac
def test_desktop_sees_the_screen_and_windows():
    from updraft.desktop.mac import MacDesktop, screen_recording_ok

    d = MacDesktop()
    mons = d.monitors()
    assert mons and any(m.primary for m in mons)
    m = mons[0]
    if screen_recording_ok():
        img = d.capture(m.left, m.top, 200, 120)
        assert img.size == (200, 120)
    assert isinstance(d.list_windows(), list)
    assert d.apps(), "no apps found in /Applications or /System/Applications"


@mac
def test_orb_runs_its_windows_and_stops():
    import time

    from updraft.gate import Gate
    from updraft.hub import Hub
    from updraft.orb import Orb, system_scale, work_area

    h = Hub("mock", log_dir=None)
    o = Orb(h, Gate(), "http://127.0.0.1:1/", work_area(), system_scale())
    t0 = time.monotonic()
    seen = {}

    def until():
        if time.monotonic() - t0 > 1.5:
            seen["orb"] = o.orb.visible
            o._menu()
            seen["menu"] = o.menu.visible and o.menu.size[1] > 100
            return True
        return False

    o.run_main(until)
    assert seen == {"orb": True, "menu": True}
