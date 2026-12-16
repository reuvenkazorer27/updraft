"""The ChatGPT (Codex CLI) and Gemini (Antigravity CLI) brains: their event
streams become the same cards, captions and timing as Claude's, and their
command lines keep them on updraft's tools only."""
import json

from updraft.brain import BrainHost, ClaudeBrain, make_brain
from updraft.brain_agy import PERMISSIONS, AgyBrain
from updraft.brain_codex import CodexBrain
from updraft.hub import Hub

URL = "http://127.0.0.1:1/tok/mcp"


def hub():
    h = Hub("mock", log_dir=None)
    h.log_path = None
    return h


def test_make_brain_by_any_name():
    h = hub()
    assert isinstance(make_brain("claude", h, URL), ClaudeBrain)
    for name in ("chatgpt", "codex", "openai"):
        assert isinstance(make_brain(name, h, URL), CodexBrain)
    for name in ("gemini", "google", "agy"):
        assert isinstance(make_brain(name, h, URL), AgyBrain)
    assert isinstance(make_brain("nonsense", h, URL), ClaudeBrain)


def test_codex_stream_becomes_cards_captions_and_thread():
    h = hub()
    b = CodexBrain(h, URL)
    b._t_send = 1.0
    b._handle({"type": "thread.started", "thread_id": "t-123"})
    assert b.thread_id == "t-123"
    b._handle({"type": "item.completed", "item": {"type": "agent_message", "text": "בודק את המסך", "phase": "commentary"}})
    assert h.caption == "בודק את המסך" and not h.says  # commentary is a caption, not a card
    b._handle({"type": "item.started", "item": {"type": "mcp_tool_call", "server": "updraft", "tool": "act",
                                                "arguments": {"comment": "פותח את המחשבון"}}})
    assert h.caption == "פותח את המחשבון"
    b._handle({"type": "item.completed", "item": {"type": "agent_message", "text": "פתחתי.", "phase": "final_answer"}})
    assert h.says[-1]["text"] == "פתחתי."
    b._handle({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}})
    assert h.caption == "" and h.brain == "ready"
    b._handle({"type": "turn.failed", "error": {"message": "quota"}})
    assert h.says[-1]["kind"] == "error" and "quota" in h.says[-1]["text"]


def test_codex_command_is_tools_only_and_resumes():
    b = CodexBrain(hub(), URL)
    b.exe = "codex.exe"
    first = b.command("hello")
    joined = " ".join(first)
    assert first[:2] == ["codex.exe", "exec"] and first[-1] == "hello"
    assert "--ignore-user-config" in first and "read-only" in first
    for feature in ("shell_tool", "unified_exec", "computer_use", "browser_use"):
        assert f"--disable {feature}" in joined
    assert f"mcp_servers.updraft.url={json.dumps(URL)}" in first
    instr = [a for a in first if a.startswith("developer_instructions=")][0]
    assert json.loads(instr.split("=", 1)[1]).startswith("You are updraft LIVE")  # valid TOML/JSON string
    assert "\n" not in instr  # one argument line, Hebrew escaped
    b.thread_id = "t-1"
    again = b.command("next")
    assert again[:5] == ["codex.exe", "exec", "--sandbox", "read-only", "resume"]
    assert again[-2:] == ["t-1", "next"] and "--json" in again[5:] and "--ignore-user-config" in again[5:]


def test_agy_stream_becomes_cards_and_keeps_the_conversation():
    h = hub()
    b = AgyBrain(h, URL)
    b._t_send = 1.0
    b._handle({"event": "init", "conversation_id": "c-9", "init": {"tools": []}})
    assert b.conversation_id == "c-9"
    b._handle({"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "call_mcp_tool",
               "tool_info": {"name": "call_mcp_tool", "parameters": {"ServerName": "updraft", "ToolName": "capture_screen",
                                                                      "Arguments": {}}}}})
    assert h.caption == "מסתכל על המסך"
    b._handle({"event": "result", "result": {"conversation_id": "c-9", "status": "SUCCESS", "response": "המסך פנוי.\n"}})
    assert h.says[-1]["text"] == "המסך פנוי." and h.brain == "ready" and h.caption == ""
    b._handle({"event": "result", "result": {"status": "ERROR", "response": "", "error": "authentication required"}})
    assert h.says[-1]["kind"] == "error"


def test_agy_workspace_allows_only_updraft(tmp_path):
    b = AgyBrain(hub(), URL)
    b.workdir = tmp_path / "gemini"
    b.exe = "agy.exe"
    settings = b.prepare_workspace()
    mcp = json.loads((b.workdir / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    assert mcp["mcpServers"]["updraft"]["serverUrl"] == URL
    assert (b.workdir / "AGENTS.md").read_text(encoding="utf-8").startswith("You are updraft LIVE")
    perms = json.loads(settings.read_text(encoding="utf-8"))["permissions"]
    assert perms == PERMISSIONS and "mcp(updraft/*)" in perms["allow"]
    assert {"command(*)", "write_file(*)", "execute_url(*)"} <= set(perms["deny"])
    assert not any(r.startswith("mcp(") for r in perms["deny"])  # deny beats allow: never deny mcp(*)
    cmd = b.command(settings)
    assert "--dangerously-skip-permissions" not in cmd and "--conversation" not in cmd
    b.conversation_id = "c-1"
    assert b.command(settings)[-2:] == ["--conversation", "c-1"]


def test_brain_host_switch_keeps_routing_and_notes(monkeypatch):
    h = hub()
    started = []
    monkeypatch.setattr(ClaudeBrain, "start", lambda self: started.append("claude") or True)
    monkeypatch.setattr(CodexBrain, "start", lambda self: started.append("chatgpt") or True)
    monkeypatch.setattr(ClaudeBrain, "close", lambda self: started.append("closed"))
    host = BrainHost(h, URL, "claude", memory_block="\nRULE")
    assert host.start()
    route = lambda text: None  # live mode's instant-command router
    h.on_utterance = route
    host.local_notes.append("scrolled")
    assert host.start("codex", announce=True)
    assert started == ["claude", "closed", "chatgpt"]
    assert h.brain_kind == "chatgpt" and h.on_utterance is route  # the router survives the switch
    assert host.brain.local_notes == ["scrolled"] and host.brain.memory_block == "\nRULE"
    assert "ChatGPT" in h.says[-1]["text"]


def test_account_windows_from_each_cli():
    from updraft.accounts import claude_windows, window_label

    assert [window_label(m) for m in (300, 10080, 43200)] == ["5h", "week", "month"]
    wins = claude_windows({"unifiedWindows": {"five_hour": {"utilization": 0.4, "resetsAt": 1},
                                              "seven_day": {"utilization": 0.11, "resetsAt": 2}}})
    assert wins == [{"label": "5h", "used": 40, "resets": 1}, {"label": "week", "used": 11, "resets": 2}]


def test_claude_stream_updates_its_usage():
    h = hub()
    b = ClaudeBrain(h, URL)
    b._handle({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
        "five_hour": {"utilization": 0.9}, "seven_day": {"utilization": 0.2}}}})
    assert h.accounts["claude"]["signed_in"] is True
    assert [w["used"] for w in h.accounts["claude"]["windows"]] == [90, 20]


def test_agy_usage_json_is_read(monkeypatch):
    from updraft import accounts

    out = json.dumps({"command": {"data": {"groups": [{"buckets": [
        {"window": "weekly", "remaining_fraction": 0.8, "reset_time": "2026-12-23T19:51:13Z"}]}]}}})
    calls = iter([(0, "Signed in as someone (Google OAuth)."), (0, out)])
    monkeypatch.setattr(accounts, "_run", lambda cmd, timeout=30: next(calls))
    info = {}
    accounts._agy("agy.exe", info)
    assert info["signed_in"] is True and info["windows"] == [{"label": "week", "used": 20, "resets": "2026-12-23T19:51:13Z"}]


def test_signed_out_account_opens_its_own_login(monkeypatch):
    from updraft import accounts

    opened = []
    monkeypatch.setattr(accounts, "_exe", lambda kind: "codex.exe")
    monkeypatch.setattr(accounts.subprocess, "Popen", lambda args, **kw: opened.append(args))
    h = hub()
    h.accounts["chatgpt"] = {"signed_in": False, "checked": 123}
    assert "ChatGPT" in accounts.open_login(h, "chatgpt")
    assert "login" in " ".join(map(str, opened[0])) and "codex.exe" in " ".join(map(str, opened[0]))
    assert h.accounts["chatgpt"]["checked"] == 0  # checked again on the next menu open


def test_model_choice_is_used_when_the_brain_starts(monkeypatch):
    h = hub()
    got = []
    monkeypatch.setattr(CodexBrain, "start", lambda self: got.append(self.model) or True)
    monkeypatch.setattr(ClaudeBrain, "start", lambda self: got.append(self.model) or True)
    monkeypatch.setattr(ClaudeBrain, "close", lambda self: None)
    host = BrainHost(h, URL, "claude", model="sonnet")
    host.start()
    h.brain_models["chatgpt"] = "gpt-6.2-sol"
    host.start("chatgpt", announce=True)
    assert got == ["sonnet", "gpt-6.2-sol"]
    assert "gpt-6.2-sol" in h.says[-1]["text"]


def test_short_model_names():
    from updraft.orb import _short_model

    assert _short_model("claude-opus-5-5") == "Opus 5.5"
    assert _short_model("gemini-4-hydrogen-low") == "Hydrogen low"
    assert _short_model("gpt-6.3-astra") == "gpt-6.3-astra"


def test_codex_models_come_from_the_accounts_own_list(tmp_path):
    from updraft.accounts import codex_models

    (tmp_path / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "gpt-reserve", "display_name": "GPT-Reserve", "visibility": "hide", "priority": 1},
        {"slug": "gpt-5.6-luna", "display_name": "GPT-5.6-Luna", "visibility": "list", "priority": 4},
        {"slug": "gpt-6-luna", "display_name": "GPT-6-Luna", "visibility": "list", "priority": 2}]}), encoding="utf-8")
    assert codex_models(str(tmp_path)) == [{"id": "gpt-6-luna", "name": "GPT-6-Luna"},
                                           {"id": "gpt-5.6-luna", "name": "GPT-5.6-Luna"}]
    assert codex_models(str(tmp_path / "missing")) == []


def test_model_list_opens_and_the_pick_restarts_the_brain():
    import types

    from updraft.orb import Orb

    h = hub()
    h.brain_kind = "chatgpt"
    h.accounts["chatgpt"] = {"models": [{"id": "gpt-6-luna", "name": "GPT-6-Luna"}]}
    switched = []
    h.on_brain_switch = switched.append
    o = types.SimpleNamespace(hub=h, model_open=False, menu_open=True, T=lambda k: k,
                              _render_menu=lambda: None, _save_pos=lambda: None, _close_menu=lambda: None)
    o._model_options = types.MethodType(Orb._model_options, o)
    o._menu_items = types.MethodType(Orb._menu_items, o)
    click = types.MethodType(Orb._menu_click, o)
    click("model")
    assert o.model_open and [k for k, *_ in o._menu_items() if k.startswith("mopt:")] == ["mopt:", "mopt:gpt-6-luna"]
    click("mopt:gpt-6-luna")
    assert not o.model_open and h.brain_models["chatgpt"] == "gpt-6-luna" and switched == ["chatgpt"]
    click("model"); click("mopt:")  # back to the CLI's default
    assert h.brain_models["chatgpt"] is None and switched == ["chatgpt", "chatgpt"]
