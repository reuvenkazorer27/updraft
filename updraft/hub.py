"""Shared live state between the MCP session and the human surfaces
(browser panel, companion window, guide overlay). Every change bumps a
version so the panel can long-poll instead of reloading."""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

HOME = Path.home() / ".updraft"


@dataclass
class PendingView:
    key: str
    actions: list[str]
    irreversible: bool
    comment: str
    image: bytes
    image_fmt: str
    target: str
    created: float = field(default_factory=time.time)


class Hub:
    def __init__(self, mode: str, log_dir: Path | None = None) -> None:
        self.mode = mode
        self._cv = threading.Condition()
        self.version = 0
        self.status = "ממתין למשימה / waiting for a task"
        self.working = False
        self.events: deque[dict] = deque(maxlen=80)
        self.steer: list[str] = []
        self.goals: list[str] = []
        self.pending: PendingView | None = None
        self.last_image: tuple[bytes, str] | None = None
        self.listeners: list = []
        # live voice mode
        self.says: deque[dict] = deque(maxlen=12)   # what Claude said back, newest last
        self.caption = ""                           # what Claude is doing right now
        self.brain = "off"                          # off | starting | ready | thinking | error
        self.lang = "he"                            # UI language picked in the pill: he | en
        self.voice = True                           # read answers aloud (live mode)
        self.speaking = False                       # the speech page is talking right now
        self.mic_toggle = 0
        self.listening = False                      # the orb / hotkey turned the mic on
        self.hold_to_talk = False                   # listen only while Ctrl+Space is held
        self.brain_models: dict[str, str | None] = {}  # per brain: the model picked in the menu (None = CLI default)
        self.model_in_use: dict[str, str] = {}      # per brain: the model the CLI reported
        self.accounts: dict[str, dict] = {}         # per brain: signed_in, plan, usage windows (accounts.py)
        self.voices: list[str] = []                 # the speech voices Edge reported
        self.voice_gender = "male"                  # spoken replies: male (Avri / Guy) or female (Hila / Aria)
        self.brain_kind = "claude"                  # which assistant thinks: claude | chatgpt | gemini
        self.on_brain_switch = None                 # callable(kind) set by live mode
        self.heard = ""                             # live transcript while listening
        self.level = 0.0                            # mic level 0..1 for the orb's ring
        self.quit = False                         # bumped by the global hotkey
        self.on_utterance = None                    # callable(text) set by the live brain
        self.on_interrupt = None                    # callable() set by the live brain
        self.on_window = None                       # callable(kind, value) set by the pill window
        log_dir = log_dir or (HOME / "sessions")
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            self.log_path: Path | None = log_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{mode}.jsonl"
        except OSError:
            self.log_path = None

    def bump(self) -> None:
        with self._cv:
            self.version += 1
            self._cv.notify_all()
        for f in list(self.listeners):
            try:
                f()
            except Exception:
                pass

    def wait_change(self, since: int, timeout: float) -> int:
        with self._cv:
            self._cv.wait_for(lambda: self.version != since, timeout)
            return self.version

    def event(self, kind: str, text: str, **data) -> None:
        ev = {"t": time.time(), "kind": kind, "text": text}
        self.events.append(ev)
        if self.log_path:
            try:
                with self.log_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({**ev, **data}, ensure_ascii=False) + "\n")
            except OSError:
                pass
        self.bump()

    def set_status(self, text: str, working: bool | None = None) -> None:
        self.status = text
        if working is not None:
            self.working = working
        self.bump()

    def take_user_notes(self) -> str:
        with self._cv:
            goals, steer = self.goals, self.steer
            self.goals, self.steer = [], []
        parts = []
        if goals:
            parts.append("NEW GOAL FROM THE USER (typed or spoken in the local panel; this is now your task - preview before acting): "
                         + " | ".join(goals))
        if steer:
            parts.append("STEERING FROM THE USER (typed in the local panel; follow it): " + " | ".join(steer))
        return "\n".join(parts)

    def add_note(self, kind: str, text: str) -> None:
        text = text.strip()[:500]
        if not text:
            return
        with self._cv:
            (self.goals if kind == "goal" else self.steer).append(text)
        self.event(kind, text)

    def say(self, text: str, kind: str = "answer") -> None:
        text = text.strip()
        if not text:
            return
        self.says.append({"t": time.time(), "kind": kind, "text": text[:4000]})
        self.event("say", text[:300])

    def set_caption(self, text: str) -> None:
        self.caption = text[:200]
        self.bump()

    def set_brain(self, state: str) -> None:
        self.brain = state
        self.working = state == "thinking"
        self.bump()
