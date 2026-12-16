"""Who is signed in, on which plan, and how much of each usage window is left.

Shown in the orb's menu for Claude, ChatGPT and Gemini. Nothing here spends a
request: Claude reports its 5-hour and weekly windows in every answer (the
brain passes them on), `codex app-server` answers account/rateLimits/read, and
`agy usage` prints the weekly bucket. Sign-in itself is always done by the user,
in the CLI's own browser flow; `open_login` only opens that window for them.
"""
from __future__ import annotations

import json
import os
import queue
import shlex
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

from .hub import Hub

KINDS = ("claude", "chatgpt", "gemini")
NAMES = {"claude": "Claude", "chatgpt": "ChatGPT", "gemini": "Gemini"}
INSTALL_URLS = {"claude": "https://claude.com/claude-code", "chatgpt": "https://github.com/openai/codex",
                "gemini": "https://antigravity.google/docs"}
REFRESH_S = 60.0
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_lock = threading.Lock()
_running: set[str] = set()


def window_label(minutes: int | None) -> str:
    """5h / week / month, from a window's length."""
    if not minutes:
        return "?"
    if minutes <= 24 * 60:
        return f"{round(minutes / 60)}h"
    if minutes <= 8 * 24 * 60:
        return "week"
    return "month"


def _exe(kind: str) -> str | None:
    if kind == "claude":
        from .brain import find_claude
        return find_claude()
    if kind == "chatgpt":
        from .brain_codex import find_codex
        return find_codex()
    from .brain_agy import find_agy
    return find_agy()


def _run(cmd: list[str], timeout: float = 30) -> tuple[int, str]:
    p = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, creationflags=_NOWIN)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


# --- per brain -----------------------------------------------------------------
def _claude(exe: str, info: dict) -> None:
    code, out = _run([exe, "auth", "status"])
    try:
        st = json.loads(out[out.index("{"):out.rindex("}") + 1])
    except ValueError:
        st = {}
    info["signed_in"] = bool(st.get("loggedIn")) if st else (code == 0)
    info["plan"] = st.get("planTier") or st.get("subscriptionType") or ""
    # usage windows arrive with each answer (claude_windows); keep the last ones we saw


def claude_windows(rate_limit_info: dict) -> list[dict]:
    """From Claude Code's stream-json rate_limit_event."""
    out = []
    for name, label in (("five_hour", "5h"), ("seven_day", "week")):
        w = (rate_limit_info.get("unifiedWindows") or {}).get(name)
        if w and w.get("utilization") is not None:
            out.append({"label": label, "used": round(float(w["utilization"]) * 100), "resets": w.get("resetsAt")})
    return out


def _codex(exe: str, info: dict) -> None:
    code, out = _run([exe, "login", "status"])
    low = out.lower()
    info["signed_in"] = code == 0 and "logged in" in low and "not logged in" not in low
    if not info["signed_in"]:
        return
    rl = _codex_rate_limits(exe)
    if rl:
        info["plan"] = rl.get("planType") or ""
        wins = []
        for slot in ("primary", "secondary"):
            w = rl.get(slot)
            if w and w.get("usedPercent") is not None:
                wins.append({"label": window_label(w.get("windowDurationMins")), "used": round(w["usedPercent"]),
                             "resets": w.get("resetsAt")})
        info["windows"] = wins


def _codex_rate_limits(exe: str, timeout: float = 20) -> dict | None:
    """Ask a short-lived `codex app-server` for the account's limits (no model call)."""
    p = subprocess.Popen([exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, creationflags=_NOWIN)
    q: queue.Queue = queue.Queue()

    def rd():
        for line in p.stdout:  # type: ignore[union-attr]
            try:
                q.put(json.loads(line))
            except ValueError:
                pass
    threading.Thread(target=rd, daemon=True).start()
    try:
        for msg in ({"id": 0, "method": "initialize",
                     "params": {"clientInfo": {"name": "updraft", "title": "Updraft", "version": "1"}}},
                    {"method": "initialized"}, {"id": 1, "method": "account/rateLimits/read"}):
            p.stdin.write((json.dumps(msg) + "\n").encode())  # type: ignore[union-attr]
        p.stdin.flush()  # type: ignore[union-attr]
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                m = q.get(timeout=0.5)
            except queue.Empty:
                continue
            if m.get("id") == 1:
                return (m.get("result") or {}).get("rateLimits")
    except OSError:
        return None
    finally:
        p.kill()
    return None


def _agy(exe: str, info: dict) -> None:
    code, out = _run([exe, "login", "--status"])
    low = out.lower()
    info["signed_in"] = code == 0 and "signed in" in low and "not signed in" not in low
    if not info["signed_in"]:
        return
    code, out = _run([exe, "usage", "--json"], timeout=40)
    try:
        data = json.loads(out[out.index("{"):out.rindex("}") + 1])
    except ValueError:
        return
    wins = []
    for g in ((data.get("command") or {}).get("data") or {}).get("groups") or []:
        for b in g.get("buckets") or []:
            if b.get("remaining_fraction") is None:
                continue
            wins.append({"label": {"weekly": "week", "daily": "day"}.get(b.get("window"), b.get("window") or "?"),
                         "used": round((1 - float(b["remaining_fraction"])) * 100), "resets": b.get("reset_time")})
    info["windows"] = wins[:2]


CLAUDE_MODELS = [{"id": "opus", "name": "Opus"}, {"id": "sonnet", "name": "Sonnet"}, {"id": "haiku", "name": "Haiku"}]


def models(kind: str, exe: str | None) -> list[dict]:
    """The models a brain can be switched to (id for the CLI, short name for the menu)."""
    if kind == "claude":
        return CLAUDE_MODELS
    if not exe:
        return []
    try:
        if kind == "chatgpt":
            return codex_models()
        code, out = _run([exe, "models"])
        found = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) == 2 and parts[0].strip() and " " not in parts[0].strip():
                name = parts[1].strip().replace("Gemini ", "")
                found.append({"id": parts[0].strip(), "name": name})
        return found
    except Exception:
        return []


def codex_models(home: str | None = None) -> list[dict]:
    """The models this ChatGPT account may use, from the list Codex keeps for the signed-in account
    (CODEX_HOME/models_cache.json). Codex's bundled catalogue is not used: a ChatGPT sign-in
    refuses most of it ("not supported when using Codex with a ChatGPT account")."""
    from pathlib import Path

    path = Path(home or os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    ms = data.get("models", []) if isinstance(data, dict) else data
    ms = sorted((m for m in ms if m.get("visibility") == "list" and m.get("slug")), key=lambda m: m.get("priority", 99))
    return [{"id": m["slug"], "name": m.get("display_name") or m["slug"]} for m in ms[:6]]


FETCH = {"claude": _claude, "chatgpt": _codex, "gemini": _agy}


def refresh(hub: Hub, kinds=KINDS, force: bool = False) -> None:
    """Update hub.accounts in the background; at most once a minute per brain unless forced."""
    for kind in kinds:
        cur = hub.accounts.get(kind) or {}
        if not force and time.time() - cur.get("checked", 0) < REFRESH_S:
            continue
        with _lock:
            if kind in _running:
                continue
            _running.add(kind)
        threading.Thread(target=_refresh_one, args=(hub, kind), daemon=True, name=f"updraft-acct-{kind}").start()


def _refresh_one(hub: Hub, kind: str) -> None:
    info = dict(hub.accounts.get(kind) or {})
    info["checked"] = time.time()
    try:
        exe = _exe(kind)
        info["installed"] = bool(exe)
        if exe:
            FETCH[kind](exe, info)
            if not info.get("models"):
                info["models"] = models(kind, exe)
        else:
            info["signed_in"] = False
    except Exception as e:  # a slow or broken CLI must never break the menu
        info["error"] = str(e)[:200]
    finally:
        hub.accounts[kind] = info
        with _lock:
            _running.discard(kind)
        hub.bump()


def open_login(hub: Hub, kind: str) -> str:
    """Open the CLI's own sign-in in a terminal window the user sees; they sign in there.
    Returns what was opened, for the log."""
    exe = _exe(kind)
    if not exe:
        webbrowser.open(INSTALL_URLS[kind])
        return f"install page for {NAMES[kind]}"
    args = {"claude": [exe, "auth", "login"], "chatgpt": [exe, "login"], "gemini": [exe, "login"]}[kind]
    if os.name == "nt":
        subprocess.Popen(["cmd.exe", "/k", subprocess.list2cmdline(args)],
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10))
    elif sys.platform == "darwin":  # a Terminal window running the sign-in
        line = " ".join(shlex.quote(a) for a in args).replace("\\", "\\\\").replace('"', '\\"')
        subprocess.Popen(["osascript", "-e", f'tell application "Terminal" to do script "{line}"',
                          "-e", 'tell application "Terminal" to activate'])
    else:
        term = shutil.which("x-terminal-emulator")
        subprocess.Popen([term, "-e", *args] if term else args)
    # check again soon after: the user is signing in now
    info = dict(hub.accounts.get(kind) or {})
    info["checked"] = 0
    hub.accounts[kind] = info
    return f"{NAMES[kind]} sign-in"
