"""Find installed apps by what people call them, in Hebrew or English.

Opening an app through the Start menu is fragile for an agent (the menu
steals the foreground and Windows then refuses focus changes), so Updraft
launches apps directly from the system's own app list (the same list the
Start menu shows: desktop shortcuts and Store apps alike).
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass

# what people say -> words that appear in the Start-menu name
ALIASES = {
    "אאוטלוק": "outlook", "אוטלוק": "outlook", "דואר": "outlook", "מייל": "outlook", "המייל": "outlook",
    "וואטסאפ": "whatsapp", "ווטסאפ": "whatsapp", "וואצאפ": "whatsapp", "ווצאפ": "whatsapp", "whats app": "whatsapp",
    "כרום": "chrome", "גוגל כרום": "chrome", "אדג": "edge", "אדג'": "edge", "פיירפוקס": "firefox",
    "פנקס רשימות": "notepad", "פנקס הרשימות": "notepad", "נוטפד": "notepad", "מחשבון": "calculator",
    "המחשבון": "calculator", "וורד": "word", "אקסל": "excel", "פאוורפוינט": "powerpoint", "פאואר פוינט": "powerpoint",
    "וואן נוט": "onenote", "וואןנוט": "onenote", "טימס": "teams", "זום": "zoom", "ספוטיפיי": "spotify",
    "טלגרם": "telegram", "סלאק": "slack", "דיסקורד": "discord", "סייר הקבצים": "file explorer",
    "סייר קבצים": "file explorer", "קבצים": "file explorer", "הגדרות": "settings", "ההגדרות": "settings",
    "צייר": "paint", "פיינט": "paint", "יומן": "calendar", "היומן": "calendar", "לוח שנה": "calendar",
    "תמונות": "photos", "מצלמה": "camera", "שעון": "clock", "מפות": "maps", "חנות": "store",
    "פאוור בי איי": "power bi", "פאוור בי": "power bi", "וי אס קוד": "visual studio code", "ויז'ואל סטודיו קוד": "visual studio code",
    "קלוד": "claude", "צ'אט ג'יפיטי": "chatgpt", "צאט גיפיטי": "chatgpt", "פוטושופ": "photoshop",
    "אינסטינקט": "instinct", "גוגל": "chrome",
    "calculator": "calculator", "מחשבון": "calculator", "settings": "settings", "notepad": "notepad",
}

# never launched by the agent (same spirit as safety.BLOCKED_PROCESSES)
BLOCKED_APP_WORDS = ("terminal", "powershell", "command prompt", "cmd", "registry", "regedit", "task manager",
                     "run", "windows security", "credential", "1password", "bitwarden", "keepass", "lastpass",
                     "dashlane", "authenticator", "bank", "בנק", "claude code", "updraft")


@dataclass
class App:
    name: str
    app_id: str


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).lower()
    s = re.sub(r"[‎‏‪-‮⁦-⁩]", "", s)
    s = re.sub(r"[()\[\]{}.,:;!?\"'’`]", " ", s)
    return " ".join(s.split())


def _alias(q: str) -> str:
    n = _norm(q)
    n = re.sub(r"^(?:את |ה(?=[א-ת]{3,}))", "", n) if n not in ALIASES else n
    if n in ALIASES:
        return ALIASES[n]
    for k, v in sorted(ALIASES.items(), key=lambda kv: -len(kv[0])):
        if k in n:
            return n.replace(k, v)
    return n


def is_blocked(name: str, app_id: str = "") -> bool:
    n, a = _norm(name), app_id.lower()
    words = set(n.split())
    for w in BLOCKED_APP_WORDS:
        if (" " in w and w in n) or w in words:
            return True
    return any(x in a for x in ("powershell", "cmd.exe", "windowsterminal", "regedit", "taskmgr", "wt.exe"))


def _queries(query: str) -> list[str]:
    raw, al = _norm(query), _alias(query)
    qs = [x for x in (raw, re.sub(r"^(?:את )", "", raw), al) if x]
    # the Start menu may itself be in Hebrew: also try the Hebrew names that map to the same app
    qs += [_norm(k) for k, v in ALIASES.items() if v == al and len(k) > 2]
    seen, out = set(), []
    for q in qs:
        if q not in seen:
            seen.add(q)
            out.append(q)
    return out


def _score(q: str, n: str) -> float:
    if n == q:
        return 100
    if n.startswith(q):
        return 90 - len(n) * 0.1
    if re.search(rf"(^|\s){re.escape(q)}(\s|$)", n):
        return 80 - len(n) * 0.1
    if q in n:
        return 60 - len(n) * 0.1
    return difflib.SequenceMatcher(None, q, n).ratio() * 55


def resolve(query: str, apps: list[App]) -> tuple[App | None, list[App]]:
    """Best match and up to five candidates."""
    qs = _queries(query)
    if not qs:
        return None, []
    scored = []
    for a in apps:
        n = _norm(a.name)
        s = max(_score(q, n) for q in qs)
        # prefer the real app over helpers like "... uninstall" / "... help"
        if re.search(r"(uninstall|help|readme|documentation|website|הסרת)", n):
            s -= 30
        scored.append((s, a))
    scored.sort(key=lambda x: -x[0])
    cands = [a for s, a in scored[:5] if s >= 30]
    best = scored[0][1] if scored and scored[0][0] >= 50 else None
    return best, cands


def load_start_apps() -> list[App]:
    """The Start menu's app list (desktop shortcuts and Store apps)."""
    import json
    import subprocess

    cmd = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
           "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                           timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(r.stdout.decode("utf-8", "replace") or "[]")
    except Exception:
        return []
    if isinstance(data, dict):
        data = [data]
    return [App(str(a.get("Name", "")), str(a.get("AppID", ""))) for a in data if a.get("Name") and a.get("AppID")]
