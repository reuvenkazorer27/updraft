"""Gemini as the brain, through Google's Antigravity CLI (`agy`) on your own
Google AI plan. (Google moved personal and AI Pro / Ultra accounts from Gemini
CLI to Antigravity CLI in June 2026.)

One long-running `agy --input-format stream-json` process; each thing you say
is one line on its stdin. updraft's MCP server is declared in the session's own
workspace (.agents/mcp_config.json) and the instructions in its AGENTS.md;
permission rules for this session only (--settings, never saved) allow the
updraft tools and deny shell commands, file writes and web or browser actions.
Sign-in is yours: `agy login` once, with your Google account.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

from .brain import POPEN_KW, TWO_STEP_TOOLS, BaseBrain, _kill
from .hub import HOME

PERMISSIONS = {
    "allow": ["mcp(updraft/*)"],
    "deny": ["command(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "download_url(*)"],
}


def find_agy() -> str | None:
    found = shutil.which("agy") or shutil.which("agy.exe")
    if found:
        return found
    if os.name == "nt":
        places = [Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "agy" / "bin" / "agy.exe"]
    else:  # where its installer may put it when that folder is not on PATH (e.g. an app started from Finder)
        places = [Path.home() / ".local" / "bin" / "agy", Path.home() / ".agy" / "bin" / "agy",
                  Path("/opt/homebrew/bin/agy"), Path("/usr/local/bin/agy")]
    return next((str(p) for p in places if p.exists()), None)


class AgyBrain(BaseBrain):
    KIND, NAME, CMD, LOGIN = "gemini", "Gemini (Antigravity)", "agy", "agy login"

    def __init__(self, hub, mcp_url, model=None) -> None:
        super().__init__(hub, mcp_url, model)
        self.exe: str | None = None
        self.conversation_id: str | None = None
        self.workdir = HOME / "live" / "gemini"
        self._wlock = threading.Lock()
        self._closed = False
        self._interrupted = False

    def prepare_workspace(self) -> Path:
        """Write the session's MCP server, instructions and permission rules. Returns the settings path."""
        (self.workdir / ".agents").mkdir(parents=True, exist_ok=True)
        mcp = {"mcpServers": {"updraft": {"serverUrl": self.mcp_url, "timeoutSeconds": 900,
                                          "disabledTools": list(TWO_STEP_TOOLS)}}}
        (self.workdir / ".agents" / "mcp_config.json").write_text(json.dumps(mcp), encoding="utf-8")
        (self.workdir / "AGENTS.md").write_text(self.prompt(), encoding="utf-8")
        settings = self.workdir.parent / "gemini-settings.json"
        settings.write_text(json.dumps({"permissions": PERMISSIONS}), encoding="utf-8")
        return settings

    def command(self, settings: Path) -> list[str]:
        assert self.exe
        cmd = [self.exe, "--input-format", "stream-json", "--output-format", "stream-json",
               "--settings", str(settings), "--disable-slash-commands"]
        # A voice assistant needs quick turns: low reasoning effort unless a model is named.
        cmd += ["--model", self.model] if self.model else ["--effort", "low"]
        if self.conversation_id:
            cmd += ["--conversation", self.conversation_id]
        return cmd

    def start(self) -> bool:
        self.exe = self.exe or find_agy()
        if not self.exe:
            return self.fail("no_cli")
        self.hub.set_brain("starting")
        if self.conversation_id is None:  # first start only: check the sign-in
            try:
                st = subprocess.run([self.exe, "login", "--status"], capture_output=True, timeout=30,
                                    stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                out = (st.stdout + st.stderr).decode("utf-8", "replace").lower()
                if st.returncode != 0 or "signed in" not in out or "not signed in" in out:
                    return self.fail("login")
            except (OSError, subprocess.TimeoutExpired):
                return self.fail("no_cli")
        settings = self.prepare_workspace()
        self.proc = subprocess.Popen(
            self.command(settings), cwd=str(self.workdir), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, **POPEN_KW)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="updraft-agy-out").start()
        threading.Thread(target=self._drain_err, args=(self.proc, "gemini"), daemon=True, name="updraft-agy-err").start()
        self.hub.set_brain("ready")
        return True

    def alive(self) -> bool:
        return not self._closed and self.exe is not None

    def _send_turn(self, text: str) -> bool:
        if self._closed:
            return False
        if not (self.proc and self.proc.poll() is None) and not self.start():  # restarted after a stop
            return False
        self.hub.set_brain("thinking")
        line = (json.dumps({"event": "user", "message": {"content": text}}, ensure_ascii=False) + "\n").encode("utf-8")
        with self._wlock:
            try:
                self.proc.stdin.write(line)  # type: ignore[union-attr]
                self.proc.stdin.flush()  # type: ignore[union-attr]
                return True
            except (OSError, ValueError):
                return False

    def _read(self, proc: subprocess.Popen) -> None:
        for raw in proc.stdout:  # type: ignore[union-attr]
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            try:
                self._handle(msg)
            except Exception:
                pass
        if proc is not self.proc or self._closed:
            return
        if self._interrupted:  # we stopped it ourselves; the next utterance resumes the conversation
            self._interrupted = False
            return
        self.fail("died")

    def _handle(self, msg: dict) -> None:
        e = msg.get("event")
        if e == "init":
            self.conversation_id = msg.get("conversation_id") or self.conversation_id
            model = (msg.get("init") or {}).get("model")
            if model:
                self.hub.model_in_use["gemini"] = str(model)
        elif e == "step_update":
            su = msg.get("step_update") or {}
            if su.get("step_type") == "tool" and su.get("state") == "ACTIVE":
                info = su.get("tool_info") or {}
                params = info.get("parameters") or {}
                if su.get("tool_name") == "call_mcp_tool" or info.get("name") == "call_mcp_tool":
                    self.tool_started(str(params.get("ToolName", "")), params.get("Arguments") or {})
        elif e == "result":
            r = msg.get("result") or {}
            self.conversation_id = r.get("conversation_id") or self.conversation_id
            text = (r.get("response") or "").strip()
            if text:
                self.hub.say(text)
            status = r.get("status", "SUCCESS")
            err = None
            if status not in ("SUCCESS", "CANCELED", "INTERRUPTED"):
                err = str(r.get("error") or status)
            u = r.get("usage") or {}
            self.turn_done(err, tokens_in=u.get("input_tokens"), tokens_out=u.get("output_tokens"))

    def interrupt(self) -> None:
        """No documented way to cancel a turn on the stream: stop the process.
        The next utterance starts it again with --conversation, so nothing is lost."""
        if self.proc and self.proc.poll() is None:
            self._interrupted = True
            _kill(self.proc)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        super().interrupt()

    def close(self) -> None:
        self._closed = True
        _kill(self.proc)
