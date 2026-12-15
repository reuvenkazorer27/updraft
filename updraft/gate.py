"""The human gate.

A preview key the model holds is NOT approval. Execution needs a local human
gesture that never travels the MCP protocol: the Approve button in the local
panel, the companion window, or a physical Ctrl+Shift+Enter. Every
authorization is one-time, bound to the exact hash of the resolved batch
(real screen coordinates included) and expires after AUTH_TTL seconds.
Batches that contain irreversible actions need an explicit hold-to-confirm.

Autopilot (live voice mode) is a standing policy the HUMAN sets from the CLI
or the local surfaces, never through MCP: while it is on, batches with no
irreversible action are authorized as they are previewed, the way the user
asked for "just do it" behaviour. Irreversible batches still wait for a local
gesture, and STOP still wins until the user gives a new instruction.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass

AUTH_TTL = 60.0


class GateError(RuntimeError):
    pass


@dataclass
class Pending:
    key: str
    irreversible: bool
    created: float


def batch_key(canonical_actions: list[dict]) -> str:
    blob = json.dumps(canonical_actions, sort_keys=True, ensure_ascii=False).encode()
    return "pv-" + hashlib.sha256(blob).hexdigest()[:20]


class Gate:
    def __init__(self, ttl: float = AUTH_TTL):
        self.ttl = ttl
        self._cv = threading.Condition()
        self.pending: Pending | None = None
        self._auth: tuple[str, float] | None = None
        self._denied: str | None = None
        self.stopped = False
        self._stop_epoch = 0
        self.autopilot = False
        self.listeners: list = []  # callables(event: str), e.g. panel/companion refresh

    def _emit(self, ev: str) -> None:
        for f in list(self.listeners):
            try:
                f(ev)
            except Exception:
                pass

    # --- called by the MCP side -------------------------------------------------
    def set_pending(self, key: str, irreversible: bool) -> None:
        with self._cv:
            self.pending = Pending(key, irreversible, time.monotonic())
            self._auth = None  # a new preview invalidates any earlier gesture
            self._denied = None
            self._cv.notify_all()
        self._emit("pending")

    def wait(self, key: str, timeout: float) -> str:
        """Block until the human decides. Returns approved/denied/stopped/stale/timeout."""
        deadline = time.monotonic() + timeout
        with self._cv:
            epoch = self._stop_epoch
            while True:
                if self._auth and self._auth[0] == key:
                    return "approved"
                if self._denied == key:
                    return "denied"
                if self._stop_epoch != epoch:
                    return "stopped"
                if not self.pending or self.pending.key != key:
                    return "stale"
                left = deadline - time.monotonic()
                if left <= 0:
                    return "timeout"
                self._cv.wait(min(left, 0.5))

    def consume(self, key: str) -> None:
        """One-time check right before running: exact batch, in TTL, not stopped."""
        with self._cv:
            if self.stopped:
                raise GateError("stopped by the user; preview again and get a fresh approval")
            auth, self._auth = self._auth, None
            if not auth:
                raise GateError("not approved: the user must approve this preview locally (panel, companion window or Ctrl+Shift+Enter)")
            if auth[0] != key:
                raise GateError("the approval belongs to a different batch; preview again")
            if time.monotonic() - auth[1] > self.ttl:
                raise GateError(f"approval expired ({int(self.ttl)} s); preview again")
            self.pending = None
        self._emit("consumed")

    def auto_authorize(self, key: str) -> bool:
        """Policy approval for autopilot. Never covers irreversible batches,
        and never runs while the user's STOP stands."""
        with self._cv:
            p = self.pending
            if not (self.autopilot and p and p.key == key and not p.irreversible and not self.stopped):
                return False
            self._auth = (key, time.monotonic())
            self._cv.notify_all()
        self._emit("approved")
        return True

    def resume(self) -> None:
        """The user gave a new instruction after a STOP."""
        with self._cv:
            self.stopped = False
            self._cv.notify_all()

    # --- called ONLY by local human surfaces ------------------------------------
    def authorize(self, confirm_irreversible: bool = False) -> str:
        with self._cv:
            p = self.pending
            if not p:
                raise GateError("nothing pending")
            if p.irreversible and not confirm_irreversible:
                raise GateError("this batch has irreversible actions: hold the button to confirm")
            self.stopped = False
            self._auth = (p.key, time.monotonic())
            self._cv.notify_all()
            key = p.key
        self._emit("approved")
        return key

    def deny(self) -> None:
        with self._cv:
            if self.pending:
                self._denied = self.pending.key
            self.pending = None
            self._auth = None
            self._cv.notify_all()
        self._emit("denied")

    def stop(self) -> None:
        with self._cv:
            self.stopped = True
            self._stop_epoch += 1
            self._auth = None
            self._cv.notify_all()
        self._emit("stopped")

    def auth_remaining(self) -> float | None:
        with self._cv:
            if not self._auth:
                return None
            return max(0.0, self.ttl - (time.monotonic() - self._auth[1]))
