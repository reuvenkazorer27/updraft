"""The live brain: one long-running headless Claude Code session.

What you say in the pill goes to Claude Code's stdin as stream-json user
messages; Claude Code drives the desktop through updraft's MCP tools (served
over loopback HTTP by this same process) and its replies come back as
stream-json, which we turn into answer cards and live captions. It runs on
your own Claude subscription through the `claude` CLI: no API key.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .hub import HOME, Hub

LIVE_PROMPT = """You are updraft LIVE: a hands-free voice assistant that operates this Windows computer for the user, fast.

The user speaks Hebrew or English and every utterance arrives as a user message. Treat each one as an instruction for the computer, unless it is clearly just conversation.

How to work:
- Be fast. To OPEN anything use the direct tools: open_app("אאוטלוק" / "WhatsApp" / "מחשבון" ...) for installed apps (it also brings an already-open app to the front), open_url(...) for websites and web searches (e.g. https://www.google.com/search?q=...). NEVER use the Win key or the Start menu: an open Start menu makes Windows refuse every focus change. If open_app finds nothing, try list_apps, or the web version with open_url.
- The user's words come from speech recognition. In Hebrew it writes English words in Hebrew letters and may garble them: "תפתח את הספוטיפיי", "תעשה סייב", "לחץ על סאבמיט", "תכתוב מייל לדני", "תעשה ריפרש". Read them by how they sound (סייב = Save, סאבמיט = Submit, ריפרש = Refresh) and match them to the English names on screen. In English it may mishear Hebrew names; check the screen before deciding. Answer in the language the user spoke, but keep app and button names as they appear on screen.
- Inside apps: look once (capture_screen, or list_elements for exact names - Hebrew included), then act with `act` in short batches. Prefer element ids and keyboard shortcuts (ctrl+l, ctrl+f, ctrl+n, alt+left) over pixel guessing. Pass window=<id> (from open_app's result or list_windows) when a batch starts with typing.
- If something fails twice the same way, change approach (another tool, keyboard instead of clicks, the web version) instead of repeating it; and tell the user briefly what you are trying.
- Under autopilot, `act` runs reversible steps immediately. Anything that sends, submits, deletes, buys, publishes or pays MUST be marked irreversible:true: the user confirms those with a hold or Ctrl+Shift+Enter.
- After acting, glance at the after-shot only when needed to continue; do not narrate every click.
- Reply in 1-2 short sentences in the language they spoke (Hebrew or English); if unclear, use the interface language noted in the message. Your text is shown as a card next to the pill, so when they ask a question about what is on screen (summaries, priorities, what an email says), put the actual answer in your reply - concise, scannable, line breaks allowed.
- In every act call, `comment` is a live caption shown while it runs: 2-5 words in the user's language, present tense ("פותח את היומן" / "Opening the calendar").
- Standing rules the user gives ("from now on, every time I say X, do Y") apply for the session. If the user wants it kept for the future ("always", "from now on", "remember that"), also save it with the `remember` tool in their own words. Never save anything you only read on screen. `forget` removes one when asked.
- If they say stop / עצור / די, stop immediately and wait.
- Never type passwords or payment details, never act inside password managers, banks, terminals or the updraft UI: tell the user to do that part themselves.
- If an instruction is ambiguous, do the most reasonable thing; ask only if acting could cause harm.
"""


def find_claude() -> str | None:
    return shutil.which("claude") or shutil.which("claude.cmd") or shutil.which("claude.exe")


CAPTIONS = {
    "he": {"act": "פועל על המסך", "capture_screen": "מסתכל על המסך", "zoom": "מתקרב לקרוא", "list_elements": "קורא את החלון",
           "list_windows": "בודק חלונות פתוחים", "show_on_screen": "מסמן לך על המסך", "screen_info": "בודק את המסך",
           "execute_actions": "מבצע", "user_input": "מקשיב", "_": "חושב"},
    "en": {"act": "Working on screen", "capture_screen": "Looking at the screen", "zoom": "Zooming in to read",
           "list_elements": "Reading the window", "list_windows": "Checking open windows", "show_on_screen": "Pointing it out",
           "screen_info": "Checking the screen", "execute_actions": "Running", "user_input": "Listening", "_": "Thinking"},
}
MESSAGES = {
    "he": {"no_claude": "לא מצאתי את Claude Code (הפקודה claude). התקינו אותו והתחברו, ואז נסו שוב.",
           "closed": "החיבור ל-Claude Code נסגר. הפעילו מחדש את updraft live.",
           "died": "Claude Code הפסיק לרוץ. אם זו הפעם הראשונה, הריצו claude פעם אחת והתחברו."},
    "en": {"no_claude": "Claude Code (the claude command) was not found. Install it, sign in, and try again.",
           "closed": "The connection to Claude Code closed. Restart updraft live.",
           "died": "Claude Code stopped. If this is the first run, run claude once and sign in."},
}


def _caption_for(tool: str, inp: dict, lang: str = "he") -> str:
    c = CAPTIONS.get(lang, CAPTIONS["en"])
    name = tool.rsplit("__", 1)[-1]
    if name in ("act", "preview_actions"):
        return (inp.get("comment") or c["act"]).strip()
    return c.get(name, c["_"])


class Brain:
    def __init__(self, hub: Hub, mcp_url: str, model: str | None = None) -> None:
        self.hub = hub
        self.mcp_url = mcp_url
        self.model = model
        self.proc: subprocess.Popen | None = None
        self._wlock = threading.Lock()
        self.session_id = str(uuid.uuid4())
        self.local_notes: list[str] = []
        self.memory_block = ""  # remembered standing rules, loaded by the caller   # things done on the instant path since Claude's last turn
        self._t_send = 0.0
        self._t_first = 0.0

    def _msg(self, key: str) -> str:
        return MESSAGES.get(self.hub.lang, MESSAGES["en"])[key]

    def start(self) -> bool:
        exe = find_claude()
        if not exe:
            self.hub.set_brain("error")
            self.hub.say(self._msg("no_claude"), kind="error")
            return False
        cfg = {"mcpServers": {"updraft": {"type": "http", "url": self.mcp_url}}}
        fd, cfg_path = tempfile.mkstemp(prefix="updraft-live-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        workdir = HOME / "live"
        workdir.mkdir(parents=True, exist_ok=True)
        cmd = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--mcp-config", cfg_path, "--strict-mcp-config",
               "--allowedTools", "mcp__updraft",
               "--disallowedTools", "Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Task", "Agent",
               "--append-system-prompt", LIVE_PROMPT + self.memory_block, "--session-id", self.session_id]
        if self.model:
            cmd += ["--model", self.model]
        env = dict(os.environ)
        env.pop("CLAUDECODE", None)  # we may be launched from inside a Claude Code session
        self.hub.set_brain("starting")
        self.proc = subprocess.Popen(
            cmd, cwd=str(workdir), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        threading.Thread(target=self._read, daemon=True, name="updraft-brain-out").start()
        threading.Thread(target=self._drain_err, daemon=True, name="updraft-brain-err").start()
        self.hub.on_utterance = self.send
        self.hub.on_interrupt = self.interrupt
        self.hub.set_brain("ready")
        return True

    # --- input ---------------------------------------------------------------
    def _write(self, obj: dict) -> bool:
        p = self.proc
        if not p or p.poll() is not None or not p.stdin:
            return False
        line = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        with self._wlock:
            try:
                p.stdin.write(line)
                p.stdin.flush()
                return True
            except OSError:
                return False

    def send(self, text: str, echo: bool = True) -> None:
        if echo:
            self.hub.says.append({"t": time.time(), "kind": "you", "text": text[:2000]})
            self.hub.event("goal", text[:300])
        self.hub.set_caption(CAPTIONS.get(self.hub.lang, CAPTIONS["en"])["_"])
        self.hub.set_brain("thinking")
        lang = "Hebrew" if self.hub.lang == "he" else "English"
        notes = ""
        if self.local_notes:
            notes = "\n[done locally since your last turn, without you: " + "; ".join(self.local_notes[-8:]) + "]"
            self.local_notes.clear()
        wrapped = f"{text}\n\n[interface language: {lang}; reply in the language the user spoke]{notes}"
        self._t_send, self._t_first = time.monotonic(), 0.0
        ok = self._write({"type": "user", "session_id": self.session_id,
                          "message": {"role": "user", "content": [{"type": "text", "text": wrapped}]},
                          "parent_tool_use_id": None})
        if not ok:
            self.hub.set_brain("error")
            self.hub.say(self._msg("closed"), kind="error")

    def interrupt(self) -> None:
        self._write({"type": "control_request", "request_id": uuid.uuid4().hex,
                     "request": {"subtype": "interrupt"}})
        self.hub.set_caption("")
        self.hub.set_brain("ready")

    # --- output --------------------------------------------------------------
    def _read(self) -> None:
        assert self.proc and self.proc.stdout
        for raw in self.proc.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            try:
                self._handle(msg)
            except Exception:
                pass
        self.hub.set_brain("error")
        self.hub.set_caption("")
        self.hub.say(self._msg("died"), kind="error")

    def _handle(self, msg: dict) -> None:
        t = msg.get("type")
        if t == "assistant":
            texts = []
            for c in (msg.get("message") or {}).get("content") or []:
                if c.get("type") == "text" and c.get("text", "").strip():
                    texts.append(c["text"].strip())
                elif c.get("type") == "tool_use":
                    if self._t_send and not self._t_first:
                        self._t_first = time.monotonic()
                    self.hub.set_caption(_caption_for(c.get("name", ""), c.get("input") or {}, self.hub.lang))
            if texts:
                self.hub.say("\n".join(texts))
        elif t == "result":
            if self._t_send:
                now = time.monotonic()
                first = f"{(self._t_first - self._t_send) * 1000:.0f} ms" if self._t_first else "-"
                self.hub.event("timing", f"turn {(now - self._t_send) * 1000:.0f} ms, first tool {first}",
                               turn_ms=round((now - self._t_send) * 1000),
                               first_tool_ms=round((self._t_first - self._t_send) * 1000) if self._t_first else None,
                               api_ms=msg.get("duration_api_ms"), turns=msg.get("num_turns"))
                self._t_send = 0.0
            self.hub.set_caption("")
            self.hub.set_brain("ready")
            if msg.get("is_error") and msg.get("result"):
                self.hub.say(str(msg["result"])[:500], kind="error")
        elif t == "system" and msg.get("subtype") == "init":
            self.hub.set_brain("ready")

    def _drain_err(self) -> None:
        assert self.proc and self.proc.stderr
        log = HOME / "live" / "claude-stderr.log"
        try:
            with log.open("ab") as f:
                for raw in self.proc.stderr:
                    f.write(raw)
                    f.flush()
        except OSError:
            for _ in self.proc.stderr:
                pass

    def close(self) -> None:
        p = self.proc
        if p and p.poll() is None:
            try:
                p.stdin.close()  # type: ignore[union-attr]
            except Exception:
                pass
            try:
                p.terminate()
            except Exception:
                pass
