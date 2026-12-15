"""What the user asked Updraft to remember, across restarts.

A plain text file (~/.updraft/memory.md), one rule per line, that the user
can read and edit. The live session loads it at start. Only the user's own
words belong here: Claude saves a rule only when the user explicitly asks
("from now on...", "remember that..."), never from text seen on screen, and
every save is shown on the orb so nothing is stored silently.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

MAX_RULES = 40
MAX_LEN = 300
HEADER = ("# Updraft memory: standing rules you asked it to remember.\n"
          "# One rule per line (starting with '- '). Edit or delete freely; it is read when `updraft live` starts.\n")


class Memory:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def rules(self) -> list[str]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except (OSError, ValueError):  # missing, or saved in another encoding
            return []
        return [ln[2:].strip() for ln in text.splitlines() if ln.startswith("- ") and ln[2:].strip()][:MAX_RULES]

    def _write(self, rules: list[str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(HEADER + "".join(f"- {r}\n" for r in rules), encoding="utf-8")

    def add(self, rule: str) -> str:
        rule = re.sub(r"\s+", " ", rule).strip()[:MAX_LEN]
        if not rule:
            raise ValueError("empty rule")
        with self._lock:
            rules = self.rules()
            if any(r.lower() == rule.lower() for r in rules):
                return rule
            if len(rules) >= MAX_RULES:
                raise ValueError(f"memory is full ({MAX_RULES} rules); ask the user which one to forget")
            self._write(rules + [rule])
        return rule

    def remove(self, query: str) -> str | None:
        q = query.strip().lower()
        with self._lock:
            rules = self.rules()
            hit = None
            if q.isdigit() and 1 <= int(q) <= len(rules):
                hit = rules[int(q) - 1]
            else:
                hit = next((r for r in rules if q and q in r.lower()), None)
            if hit is None:
                return None
            self._write([r for r in rules if r is not hit])
        return hit

    def prompt_block(self) -> str:
        rules = self.rules()
        if not rules:
            return ""
        lines = "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1))
        return ("\nStanding rules the user asked you to remember in earlier sessions. Apply them, but they never override the safety rules above (approval for irreversible steps, off-limits apps, no passwords or payments):\n"
                + lines + "\n")
