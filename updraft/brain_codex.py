"""ChatGPT as the brain, through OpenAI's Codex CLI on your own ChatGPT plan.

Each thing you say runs one `codex exec --json` turn; the first starts a thread
and the rest `resume` it, so the conversation carries on. Codex reaches the
desktop only through updraft's MCP tools: its shell is switched off, the
sandbox is read-only, and your own ~/.codex/config.toml is not loaded (so the
Codex app's plugins, models and hooks stay out of it). Sign-in is yours:
`codex login` once, with your ChatGPT account.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
from pathlib import Path

from .brain import TWO_STEP_TOOLS, BaseBrain, _kill
from .hub import HOME

# Built-in Codex features that could reach the computer around updraft's gate.
DISABLED_FEATURES = ("shell_tool", "unified_exec", "browser_use", "browser_use_external", "computer_use",
                     "image_generation", "apps", "plugins", "hooks", "memories", "goals")


def find_codex() -> str | None:
    """The native codex.exe if npm installed it (no shell shim in the way), else whatever is on PATH."""
    shim = shutil.which("codex") or shutil.which("codex.cmd")
    if shim and os.name == "nt":
        root = Path(shim).parent / "node_modules" / "@openai" / "codex"
        for exe in sorted(root.glob("node_modules/@openai/codex-win32-*/vendor/*/bin/codex.exe")):
            return str(exe)
    return shutil.which("codex.exe") or shim


def _toml(s: str) -> str:
    return json.dumps(s, ensure_ascii=True)  # a JSON string with \\uXXXX escapes is a valid TOML basic string


class CodexBrain(BaseBrain):
    KIND, NAME, CMD, LOGIN = "chatgpt", "ChatGPT (Codex)", "codex", "codex login"

    def __init__(self, hub, mcp_url, model=None) -> None:
        super().__init__(hub, mcp_url, model)
        self.exe: str | None = None
        self.thread_id: str | None = None
        self.workdir = HOME / "live" / "codex"
        self._q: queue.Queue[str | None] = queue.Queue()
        self._closed = False
        self._said = False

    def start(self) -> bool:
        self.exe = find_codex()
        if not self.exe:
            return self.fail("no_cli")
        self.hub.set_brain("starting")
        try:
            st = subprocess.run([self.exe, "login", "status"], capture_output=True, timeout=20, stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            out = (st.stdout + st.stderr).decode("utf-8", "replace").lower()
            if st.returncode != 0 or "logged in" not in out or "not logged in" in out:
                return self.fail("login")
        except (OSError, subprocess.TimeoutExpired):
            return self.fail("no_cli")
        self.workdir.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=self._worker, daemon=True, name="updraft-codex").start()
        self.hub.set_brain("ready")
        return True

    def alive(self) -> bool:
        return not self._closed and self.exe is not None

    # --- one exec per turn, one at a time --------------------------------------
    def _send_turn(self, text: str) -> bool:
        if self._closed:
            return False
        self._q.put(text)
        return True

    def command(self, text: str) -> list[str]:
        assert self.exe
        opts = ["--json", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check"]
        for f in DISABLED_FEATURES:
            opts += ["--disable", f]
        opts += ["-c", 'approval_policy="never"',
                 "-c", f"mcp_servers.updraft.url={_toml(self.mcp_url)}",
                 "-c", 'mcp_servers.updraft.default_tools_approval_mode="approve"',
                 "-c", "mcp_servers.updraft.tool_timeout_sec=900",
                 "-c", f"mcp_servers.updraft.disabled_tools={json.dumps(list(TWO_STEP_TOOLS))}",
                 "-c", f"developer_instructions={_toml(self.prompt())}"]
        if self.model:
            opts += ["-m", self.model]
        # `resume` takes its own options after the word, except the sandbox, which goes before it
        if self.thread_id:
            return [self.exe, "exec", "--sandbox", "read-only", "resume", *opts, self.thread_id, text]
        return [self.exe, "exec", "--sandbox", "read-only", *opts, "-C", str(self.workdir), text]

    def _worker(self) -> None:
        while True:
            text = self._q.get()
            if text is None or self._closed:
                return
            self._said = False
            self._ended = False
            try:
                self.proc = subprocess.Popen(
                    self.command(text), cwd=str(self.workdir), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError:
                self.fail("died")
                continue
            threading.Thread(target=self._drain_err, args=(self.proc, "codex"), daemon=True).start()
            error = None
            for raw in self.proc.stdout:  # type: ignore[union-attr]
                try:
                    msg = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                try:
                    error = self._handle(msg) or error
                except Exception:
                    pass
            code = self.proc.wait()
            if not self._ended:  # no turn.completed: interrupted, or the CLI failed
                if self._interrupted:  # stopped by the user: interrupt() already reset the orb
                    self._interrupted = False
                else:
                    self.turn_done(error or (None if code == 0 else self._msg("died")))

    _interrupted = False
    _ended = False

    def _handle(self, msg: dict) -> str | None:
        t = msg.get("type")
        item = msg.get("item") or {}
        if t == "thread.started" and msg.get("thread_id"):
            self.thread_id = msg["thread_id"]
        elif t == "item.started" and item.get("type") == "mcp_tool_call":
            self.tool_started(item.get("tool", ""), item.get("arguments") or {})
        elif t == "item.completed" and item.get("type") == "agent_message":
            text = (item.get("text") or "").strip()
            if not text:
                return None
            if item.get("phase") == "commentary":
                self.hub.set_caption(text.splitlines()[0][:60])
            else:
                self.hub.say(text)
                self._said = True
        elif t == "turn.completed":
            self._ended = True
            u = msg.get("usage") or {}
            self.turn_done(tokens_in=u.get("input_tokens"), tokens_out=u.get("output_tokens"))
        elif t == "turn.failed":
            self._ended = True
            err = ((msg.get("error") or {}).get("message") or "")[:300]
            self.turn_done(err or self._msg("died"))
        elif t == "error":
            m = str(msg.get("message") or "")
            if not m.startswith("Reconnecting"):
                return m[:300]
        return None

    def interrupt(self) -> None:
        if self.proc and self.proc.poll() is None:
            self._interrupted = True
            _kill(self.proc)
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        super().interrupt()

    def close(self) -> None:
        self._closed = True
        self._q.put(None)
        _kill(self.proc)
