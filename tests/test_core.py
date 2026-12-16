import sys
import threading
import time

import pytest

from updraft.desktop.base import WindowInfo
from updraft.desktop.mock import BTN_NEW, TEXT, MockDesktop
from updraft.gate import Gate, GateError
from updraft.hub import Hub
from updraft.safety import check_chord, check_window
from updraft.session import Session, UpdraftError


# ---------------------------------------------------------------- gate
def test_key_alone_never_executes():
    g = Gate()
    g.set_pending("pv-a", False)
    with pytest.raises(GateError):
        g.consume("pv-a")


def test_approval_is_one_time_and_bound_to_batch():
    g = Gate()
    g.set_pending("pv-a", False)
    g.authorize()
    with pytest.raises(GateError):
        g.consume("pv-b")  # wrong batch consumes the approval...
    with pytest.raises(GateError):
        g.consume("pv-a")  # ...and it is gone
    g.set_pending("pv-a", False)
    g.authorize()
    g.consume("pv-a")
    with pytest.raises(GateError):
        g.consume("pv-a")


def test_new_preview_invalidates_old_approval():
    g = Gate()
    g.set_pending("pv-a", False)
    g.authorize()
    g.set_pending("pv-b", False)
    with pytest.raises(GateError):
        g.consume("pv-a")


def test_approval_expires():
    g = Gate(ttl=0.05)
    g.set_pending("pv-a", False)
    g.authorize()
    time.sleep(0.1)
    with pytest.raises(GateError, match="expired"):
        g.consume("pv-a")


def test_irreversible_needs_hold_confirm():
    g = Gate()
    g.set_pending("pv-x", True)
    with pytest.raises(GateError, match="irreversible"):
        g.authorize()
    g.authorize(confirm_irreversible=True)
    g.consume("pv-x")


def test_stop_blocks_until_fresh_approval():
    g = Gate()
    g.set_pending("pv-a", False)
    g.authorize()
    g.stop()
    with pytest.raises(GateError):
        g.consume("pv-a")
    g.authorize()
    g.consume("pv-a")


# ---------------------------------------------------------------- safety
@pytest.mark.parametrize("title,proc", [
    ("updraft · לוח בקרה - Google Chrome", "chrome.exe"),
    ("Windows PowerShell", "WindowsTerminal.exe"),
    ("anything", "claude.exe"),
    ("Run", "explorer.exe"),
    ("בנק הפועלים - Microsoft Edge", "msedge.exe"),
    ("Bitwarden", "Bitwarden.exe"),
])
def test_blocked_windows(title, proc):
    assert check_window(title, proc)


def test_normal_window_allowed():
    assert check_window("Untitled - Notepad", "Notepad.exe") is None
    assert check_window("מסמך1 - Word", "WINWORD.EXE") is None


def test_shell_chords_blocked():
    assert check_chord("win+r")
    assert check_chord("WIN + X")
    assert check_chord("ctrl+s") is None


# ---------------------------------------------------------------- session on the virtual desktop
def make():
    d = MockDesktop()
    g, h = Gate(), Hub("mock", log_dir=None)
    h.log_path = None
    return d, g, h, Session(d, g, h)


def approve_later(g, confirm=False, delay=0.1):
    def go():
        time.sleep(delay)
        g.authorize(confirm_irreversible=confirm)
    threading.Thread(target=go, daemon=True).start()


def key_of(res):
    return res[0].split("preview_key: ")[1].split()[0]


def test_coordinates_are_mapped_from_the_downscaled_frame():
    d, g, h, s = make()
    res = s.capture()
    assert "1280x800" in res[0]  # 1600x1000 virtual screen, downscaled
    # centre of the New-note button in FRAME pixels (screen / 1.25)
    fx = (BTN_NEW[0] + BTN_NEW[2]) // 2 * 0.8
    fy = (BTN_NEW[1] + BTN_NEW[3]) // 2 * 0.8
    r = s.preview([{"type": "click", "x": fx, "y": fy}])
    approve_later(g)
    s.execute(key_of(r), 5)
    assert d.note_created, "click landed outside the button: coordinates were not scaled"


def test_full_flow_with_elements_and_hebrew():
    d, g, h, s = make()
    s.capture()
    s.list_elements()
    r = s.preview([{"type": "click", "element": "e1"}])
    approve_later(g)
    s.execute(key_of(r), 5)
    s.capture()
    r = s.preview([{"type": "click", "x": 400, "y": 300}, {"type": "type", "text": "שלום hello"}])
    approve_later(g)
    out = s.execute(key_of(r), 5)
    assert "executed 2" in out[0]
    assert d.note_text == "שלום hello"
    assert isinstance(out[1], tuple)  # after-shot image


def test_cancel_runs_nothing():
    d, g, h, s = make()
    s.capture()
    r = s.preview([{"type": "click", "x": 100, "y": 70}])
    threading.Timer(0.1, g.deny).start()
    out = s.execute(key_of(r), 5)
    assert "CANCELLED" in out[0]
    assert d.applied == []


def test_timeout_runs_nothing():
    d, g, h, s = make()
    s.capture()
    r = s.preview([{"type": "click", "x": 100, "y": 70}])
    out = s.execute(key_of(r), 1)
    assert "No decision" in out[0]
    assert d.applied == []


def test_irreversible_requires_confirm():
    d, g, h, s = make()
    s.capture()
    r = s.preview([{"type": "click", "x": 100, "y": 70, "irreversible": True}])
    assert "IRREVERSIBLE" in r[0]
    with pytest.raises(GateError):
        g.authorize()
    approve_later(g, confirm=True)
    assert "executed 1" in s.execute(key_of(r), 5)[0]


def test_stop_mid_batch():
    d, g, h, s = make()
    s.capture()
    acts = [{"type": "click", "x": 100, "y": 70}, {"type": "wait", "ms": 600}, {"type": "click", "x": 500, "y": 400}]
    r = s.preview(acts)
    approve_later(g)
    threading.Timer(0.5, g.stop).start()
    out = s.execute(key_of(r), 5)
    assert "STOPPED" in out[0]
    assert len(d.applied) == 1


def test_typing_first_needs_a_target():
    d, g, h, s = make()
    s.capture()
    with pytest.raises(UpdraftError, match="window"):
        s.preview([{"type": "type", "text": "hi"}])
    r = s.preview([{"type": "type", "text": "hi"}], window="w1")
    assert "preview_key" in r[0]


def test_out_of_frame_and_bad_actions_refused():
    d, g, h, s = make()
    s.capture()
    with pytest.raises(UpdraftError, match="outside"):
        s.preview([{"type": "click", "x": 5000, "y": 10}])
    with pytest.raises(UpdraftError, match="invalid"):
        s.preview([{"type": "run_shell", "cmd": "calc"}])
    with pytest.raises(UpdraftError, match="blocked"):
        s.preview([{"type": "key", "key": "win+r"}], window="w1")


class TerminalDesktop(MockDesktop):
    def window_at(self, x, y):
        return WindowInfo("w9", "Claude Code", "WindowsTerminal.exe")


def test_refuses_terminal_targets():
    d = TerminalDesktop()
    g, h = Gate(), Hub("mock", log_dir=None)
    h.log_path = None
    s = Session(d, g, h)
    s.capture()
    with pytest.raises(UpdraftError, match="blocked"):
        s.preview([{"type": "click", "x": 100, "y": 100}])


class PasswordDesktop(MockDesktop):
    def focused_is_password(self):
        return True


def test_refuses_typing_into_password_field():
    d = PasswordDesktop()
    g, h = Gate(), Hub("mock", log_dir=None)
    h.log_path = None
    s = Session(d, g, h)
    s.capture()
    r = s.preview([{"type": "click", "x": 400, "y": 300}, {"type": "type", "text": "hunter2"}])
    approve_later(g)
    out = s.execute(key_of(r), 5)
    assert "password" in out[0]
    assert all("type" not in a for a in d.applied)


def test_user_notes_reach_the_model():
    d, g, h, s = make()
    h.add_note("goal", "פתח את המחשבון")
    h.add_note("steer", "use the keyboard")
    out = s.capture()[0]
    assert "פתח את המחשבון" in out and "use the keyboard" in out
    assert s.user_input()[0].startswith("no new")


def test_zoom_makes_an_actionable_frame():
    d, g, h, s = make()
    s.capture()
    z = s.zoom(80, 50, 300, 100)
    assert "f2" in z[0]
    # (0,0) of the zoom maps back to the region's origin on screen
    f = s.frames["f2"]
    assert f.to_screen(0, 0) == (100, 62)


class FocusThiefDesktop(MockDesktop):
    """The user clicks into another app between the click and the typing."""
    def __init__(self):
        super().__init__()
        self.stolen = False

    def apply(self, a):
        super().apply(a)
        if a.type == "click":
            self.stolen = True

    def foreground(self):
        if self.stolen:
            return WindowInfo("w2", "Inbox - Outlook", "OUTLOOK.EXE")
        return super().foreground()

    def list_windows(self):
        return [super().foreground(), WindowInfo("w2", "Inbox - Outlook", "OUTLOOK.EXE")]


def test_typing_refused_when_focus_moved_mid_batch():
    d = FocusThiefDesktop()
    g, h = Gate(), Hub("mock", log_dir=None)
    h.log_path = None
    s = Session(d, g, h)
    s.capture()
    r = s.preview([{"type": "click", "x": 400, "y": 300}, {"type": "type", "text": "secret plan"}])
    approve_later(g)
    out = s.execute(key_of(r), 5)
    assert "NOT sent" in out[0]
    assert d.note_text == ""


# ---------------------------------------------------------------- autopilot (live mode)
def test_autopilot_off_act_waits_for_the_human():
    d, g, h, s = make()
    s.capture()
    out = s.act([{"type": "click", "x": 100, "y": 70}], wait_seconds=0.6)
    assert "No decision" in out[0] and d.applied == []


def test_autopilot_runs_reversible_at_once():
    d, g, h, s = make()
    g.autopilot = True
    s.capture()
    out = s.act([{"type": "click", "x": 100, "y": 70}, {"type": "type", "text": "שלום"}], comment="כותב")
    assert "executed 2" in out[0] and len(d.applied) == 2


def test_autopilot_never_covers_irreversible():
    d, g, h, s = make()
    g.autopilot = True
    s.capture()
    out = s.act([{"type": "click", "x": 100, "y": 70, "irreversible": True}], wait_seconds=0.6)
    assert "No decision" in out[0] and d.applied == []
    approve_later(g, confirm=True, delay=0.8)
    s.capture()
    out = s.act([{"type": "click", "x": 100, "y": 70, "irreversible": True}], wait_seconds=5)
    assert "executed 1" in out[0]


def test_autopilot_respects_stop_until_new_instruction():
    d, g, h, s = make()
    g.autopilot = True
    g.stop()
    s.capture()
    out = s.act([{"type": "click", "x": 100, "y": 70}], wait_seconds=0.6)
    assert d.applied == [] and "executed" not in out[0]
    g.resume()
    s.capture()
    assert "executed 1" in s.act([{"type": "click", "x": 100, "y": 70}])[0]


def test_brain_turns_stream_json_into_cards_and_captions():
    from updraft.brain import Brain

    h = Hub("mock")
    b = Brain(h, "http://127.0.0.1:1/x/mcp")
    b._handle({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "mcp__updraft__act", "input": {"comment": "פותח את היומן", "actions": []}}]}})
    assert h.caption == "פותח את היומן"
    b._handle({"type": "assistant", "message": {"content": [{"type": "text", "text": "הזזתי את הפגישה למחר."}]}})
    assert h.says[-1]["text"] == "הזזתי את הפגישה למחר."
    b._handle({"type": "result", "subtype": "success"})
    assert h.caption == "" and h.brain == "ready"


# ---------------------------------------------------------------- instant commands
@pytest.mark.parametrize("text,kind,detail", [
    ("גלול למטה", "scroll", -5), ("scroll up", "scroll", 5), ("טאב הבא", "key", "ctrl+tab"),
    ("next tab", "key", "ctrl+tab"), ("תעתיק", "key", "ctrl+c"), ("חזור אחורה", "key", "alt+left"),
    ("תפתח את ווטסאפ", "open", "ווטסאפ"), ("open notepad", "open", "notepad"), ("תקליד שלום עולם", "type", "שלום עולם"),
])
def test_instant_matches(text, kind, detail):
    from updraft.instant import Instant

    p = Instant().match(text)
    assert p and p.kind == kind
    assert detail in (p.dy, p.key, p.text)


@pytest.mark.parametrize("text", [
    "תפתח את היומן ותזיז את הפגישה למחר", "open my email and reply to Leah", "תפתח את המייל של לאה",
    "כתוב מייל לאנה", "what should I prioritize?", "type a reply to Anna, then send it",
])
def test_tasks_go_to_claude(text):
    from updraft.instant import Instant

    assert Instant().match(text) is None


def test_instant_again_repeats_scroll():
    from updraft.instant import Instant

    i = Instant()
    i.match("גלול למטה")
    assert i.match("עוד").kind == "scroll"


def test_instant_runs_through_the_gate_on_mock():
    from updraft.instant import Instant, run

    d, g, h, s = make()
    g.autopilot = True
    assert "executed 1" in run(s, Instant().match("תקליד שלום"))
    g.autopilot = False
    assert "No decision" in s.act([{"type": "key", "key": "enter"}], window=s.desktop.foreground().id, wait_seconds=0.5)[0]


@pytest.mark.parametrize("text,dy", [("יכול לרדת למטה קצת.", -3), ("תרד למטה", -5), ("can you scroll down please", -5),
                                     ("תעלה למעלה", 5), ("אתה יכול לגלול למטה בבקשה", -5)])
def test_instant_everyday_phrasing(text, dy):
    from updraft.instant import Instant

    p = Instant().match(text)
    assert p and p.kind == "scroll" and p.dy == dy


# ---------------------------------------------------------------- opening apps and websites
def test_resolve_hebrew_and_english_names():
    from updraft.apps import App, is_blocked, resolve

    apps = [App("Outlook", "Microsoft.OutlookForWindows!App"), App("Outlook (classic)", "OUTLOOK.EXE"),
            App("WhatsApp", "WhatsAppDesktop!App"), App("מחשבון", "Calculator!App"), App("Google Chrome", "Chrome"),
            App("פנקס רשימות", "Notepad!App"), App("Notepad 8 - FREE Software!", "N8"), App("Windows PowerShell", "x\\powershell.exe")]
    for q, want in [("אאוטלוק", "Outlook"), ("וואטסאפ", "WhatsApp"), ("calculator", "מחשבון"), ("מחשבון", "מחשבון"),
                    ("כרום", "Google Chrome"), ("notepad", "פנקס רשימות"), ("את המחשבון", "מחשבון")]:
        best, _ = resolve(q, apps)
        assert best and best.name == want, (q, best)
    assert is_blocked("Windows PowerShell", "x\\powershell.exe") and not is_blocked("Outlook")


def test_open_app_and_url_go_through_the_gate():
    d, g, h, s = make()
    s.capture()
    assert "No decision" in s.open_app("מחשבון", wait_seconds=0.5)[0] and d.applied == []
    g.autopilot = True
    assert s.open_app("calculator")[0].startswith("done: open app 'מחשבון'")
    assert s.open_url("web.whatsapp.com")[0].startswith("done: open https://web.whatsapp.com")
    assert d.applied == ["launch מחשבון", "open_url https://web.whatsapp.com"]


@pytest.mark.parametrize("call", [
    lambda s: s.open_app("powershell"), lambda s: s.open_url("http://127.0.0.1:47821/t/x/"),
    lambda s: s.open_url("file:///C:/Windows"), lambda s: s.open_url("javascript:alert(1)"),
    lambda s: s.open_app("no such app zzz"),
])
def test_open_refusals(call):
    d, g, h, s = make()
    g.autopilot = True
    s.capture()
    with pytest.raises(UpdraftError):
        call(s)
    assert d.applied == []


def test_instant_open_websites():
    from updraft.instant import Instant

    assert Instant().match("תפתח את הוואטסאפ ווב").text == "web.whatsapp.com"
    assert Instant().match("open gmail").text == "mail.google.com"
    assert Instant().match("תפתח את האתר של העירייה") is None


# ---------------------------------------------------------------- memory and autostart
def test_memory_persists_and_is_editable(tmp_path):
    from updraft.memory import Memory

    m = Memory(tmp_path / "memory.md")
    assert m.prompt_block() == ""
    m.add("When I say 'boss' I mean Dana Cohen")
    m.add("  always   answer in Hebrew ")
    m.add("Always answer in Hebrew")  # duplicate, ignored
    again = Memory(tmp_path / "memory.md")  # a new session reads the same file
    assert again.rules() == ["When I say 'boss' I mean Dana Cohen", "always answer in Hebrew"]
    assert "1. When I say 'boss'" in again.prompt_block()
    assert again.remove("2") == "always answer in Hebrew"
    assert again.remove("nothing like this") is None
    assert again.rules() == ["When I say 'boss' I mean Dana Cohen"]


def test_remember_tool_through_session(tmp_path):
    d, g, h, s = make()
    s.memory_path = tmp_path / "m.md"
    assert s.remember("open Outlook every morning")[0].startswith("remembered")
    assert "open Outlook every morning" in s.list_memory()[0]
    assert h.says[-1]["kind"] == "note"
    s.forget("outlook")
    assert s.list_memory()[0] == "memory is empty"
    with pytest.raises(UpdraftError):
        s.forget("zzz")


def test_autostart_on_off(tmp_path, monkeypatch):
    import argparse
    import shutil

    from updraft import cli

    fake = tmp_path / "updraft.exe"
    fake.write_text("")
    monkeypatch.setattr(cli.sys, "executable", str(tmp_path / "python.exe"))
    ns = lambda action: argparse.Namespace(action=action, approve_each=False, dir=str(tmp_path / "Startup"))  # noqa: E731
    assert cli.cmd_autostart(ns("on")) == 0
    vbs = (tmp_path / "Startup" / "Updraft.vbs").read_text(encoding="utf-16")
    assert str(fake) in vbs and " live" in vbs and ", 0, False" in vbs
    assert cli.cmd_autostart(ns("off")) == 0
    assert not (tmp_path / "Startup" / "Updraft.vbs").exists()


def test_memory_survives_a_file_in_another_encoding(tmp_path):
    from updraft.memory import Memory

    p = tmp_path / "memory.md"
    p.write_bytes("- כלל\n".encode("cp1255"))
    assert Memory(p).rules() == [] and Memory(p).prompt_block() == ""


def test_autopilot_does_not_flash_needs_your_ok():
    d, g, h, s = make()
    s.capture()
    g.autopilot = True
    s.preview([{"type": "click", "x": 100, "y": 100}])
    assert h.pending is None  # reversible under autopilot: no approval card
    s.preview([{"type": "click", "x": 100, "y": 100, "irreversible": True}])
    assert h.pending is not None and h.pending.irreversible  # still asks for irreversible steps


def test_apps_found_by_sound_when_said_in_hebrew_letters():
    from updraft.apps import App, resolve
    apps = [App(n, n) for n in ["Spotify", "Figma", "Notion", "Canva", "Brave", "Gemini", "Adobe Acrobat",
                                 "VLC media player", "OBS Studio", "Slack", "Steam", "Microsoft Edge", "Game Bar"]]
    for said, want in {"ספוטיפיי": "Spotify", "הפיגמה": "Figma", "נוטיון": "Notion", "קאנבה": "Canva",
                       "בראב": "Brave", "ג'מיני": "Gemini", "אקרובט": "Adobe Acrobat", "וי אל סי": "VLC media player",
                       "או בי אס": "OBS Studio"}.items():
        best, _ = resolve(said, apps)
        assert best and best.name == want, (said, best)
    for word in ["שלום", "מחר", "כלב", "מה השעה", "שולחן", "בננה"]:  # everyday words open nothing
        assert resolve(word, apps)[0] is None, word


def test_keyboard_actions_show_the_agent_cursor():
    d, g, h, s = make()
    pulses = []
    s.overlay = lambda kind, payload: pulses.append(payload) if kind == "pulse" else None
    d.focus_point = lambda: (500, 300)
    s.capture()
    g.autopilot = True
    s.act([{"type": "click", "x": 100, "y": 100}, {"type": "type", "text": "hello"}])
    assert len(pulses) == 2 and (pulses[1]["x"], pulses[1]["y"]) == (500, 300)  # the typing is shown too



def test_lexicon_spells_english_terms_heard_in_hebrew():
    from updraft.lexicon import normalize as N
    assert N("תכתוב שאילתת אס קיו אל") == "תכתוב שאילתת SQL"
    assert N("תעתיק את היו אר אל של הדף") == "תעתיק את ה-URL של הדף"
    assert N("תחבר את האיי פי איי של אנתרופיק") == "תחבר את ה-API של Anthropic"
    assert N("תיכנס לגיטהאב נקודה קום") == "תיכנס ל-github.com"
    assert N("תכתוב סקריפט בפייתון") == "תכתוב סקריפט ב-Python"
    assert N("תפתח את הוי אס קוד") == "תפתח את ה-VS Code"
    assert N("תוריד את הקובץ אם פי פור") == "תוריד את הקובץ MP4"
    assert N("open the U R L and go to github dot com") == "open the URL and go to github.com"
    for everyday in ["אם תוכל תפתח את זה", "אל תשכח להתקשר לאמא", "די לי עם זה", "או שזה או שזה",
                     "אני רוצה פי שניים יותר", "תפתח את גוגל", "לחץ אנטר", "תעבור לטאב הבא"]:
        assert N(everyday) == everyday


def test_lexicon_user_terms_file(tmp_path):
    from updraft import lexicon
    f = tmp_path / "terms.txt"
    f.write_text("# my words\nסיילספורס = Salesforce\n", encoding="utf-8")
    assert lexicon.load_user_terms(f) == 1
    assert lexicon.normalize("תפתח את הסיילספורס") == "תפתח את ה-Salesforce"
    lexicon.TERMS.pop("סיילספורס", None)


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows keyboard hook")
def test_hold_to_talk_keys():
    from updraft.desktop.windows import HotkeyHook
    calls = []
    hold = {"on": True}
    hk = HotkeyHook(None, None, on_mic=lambda: calls.append("toggle"), on_mic_down=lambda: calls.append("down"),
                    on_mic_up=lambda: calls.append("up"), hold=lambda: hold["on"])
    hk.mic_down(); hk.mic_down(); hk.mic_down()   # key repeat while held
    assert calls == ["down"]
    assert hk.key_up(0x41) is False and calls == ["down"]  # another key coming up changes nothing
    assert hk.key_up(0x20) is True and calls == ["down", "up"]  # letting go of Space sends; it is swallowed
    hk.mic_down(); assert hk.key_up(0xA2) is False and calls[-1] == "up"  # letting go of Ctrl ends it too
    hold["on"] = False
    hk.mic_down(); assert calls[-1] == "toggle"  # normal mode: Ctrl+Space toggles as before
    assert hk.key_up(0x20) is False


def test_hold_to_talk_is_off_by_default():
    _d, _g, h, _s = make()
    assert h.hold_to_talk is False


def test_wait_after_autopilot_pause_shows_the_card():
    """Autopilot hid the card at preview time; the user then touched the mouse (pause).
    The run now really waits, so the card must be on screen, not an empty wait."""
    d, g, h, s = make()
    g.autopilot = True
    s.capture()
    s.preview([{"type": "click", "x": 100, "y": 70}])
    assert h.pending is None  # autopilot: nothing to approve yet
    g.stop()  # the user took over
    key = s.prepared.key
    import threading
    t = threading.Thread(target=lambda: s.execute(key, wait_seconds=1.5)); t.start()
    time.sleep(0.4)
    assert h.pending is not None and h.pending.key == key
    t.join()


def test_new_request_cancels_a_waiting_approval():
    """A step waits for approval and the brain is blocked on it: a new spoken request
    (POST /api/say) cancels it, so the new words are not left unheard."""
    import json as _json
    import urllib.request

    from updraft.panel import Panel

    d, g, h, s = make()
    g.autopilot = False
    s.capture()
    s.preview([{"type": "click", "x": 100, "y": 70}])
    assert g.pending is not None
    heard = []
    h.on_utterance = heard.append
    panel = Panel(g, h).start()
    req = urllib.request.Request(panel.url + "api/say", data=_json.dumps({"text": "תפתח את היומן"}).encode(),
                                 headers={"content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        assert r.status == 200
    assert g.pending is None and h.pending is None and heard == ["תפתח את היומן"]
