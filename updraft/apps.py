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
    "פאוור בי איי": "power bi", "פאוור בי": "power bi", "וי אס קוד": "visual studio code", "vs code": "visual studio code", "ויז'ואל סטודיו קוד": "visual studio code",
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
    n = re.sub(r"^(?:את )?[ובלהמשכ]{1,2}-", "", n)  # "ה-GitHub" from the lexicon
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


# ---------------------------------------------------------------- sound-alike matching
# Hebrew speech recognition writes English app names in Hebrew letters ("ספוטיפיי",
# "פיגמה", "נוטיון"). Reduce both scripts to a consonant skeleton so any installed app
# can be found by how its name sounds, not only through the alias table above.
_HE = {"א": "", "ב": "b", "ג": "g", "ד": "d", "ה": "", "ו": "", "ז": "s", "ח": "k", "ט": "t", "י": "", "כ": "k",
       "ך": "k", "ל": "l", "מ": "m", "ם": "m", "נ": "n", "ן": "n", "ס": "s", "ע": "", "פ": "p", "ף": "p", "צ": "ts",
       "ץ": "ts", "ק": "k", "ר": "r", "ש": "s", "ת": "t"}
_HE_GERESH = {"ג": "g", "צ": "ts", "ץ": "ts", "ז": "j", "ת": "t"}
HEBREW = re.compile(r"[\u0590-\u05ff]")


# letters spelled out in Hebrew: "וי אל סי" = VLC, "או בי אס" = OBS
_LETTER_NAMES = {"איי": "a", "אי": "e", "בי": "b", "סי": "c", "די": "d", "אף": "f", "ג'י": "g", "אייץ'": "h", "ג'יי": "j",
                 "קיי": "k", "אל": "l", "אם": "m", "אן": "n", "או": "o", "פי": "p", "קיו": "q", "אר": "r", "אס": "s",
                 "טי": "t", "יו": "u", "וי": "v", "אקס": "x", "וואי": "y", "זי": "z", "זד": "z"}


def _acronym(text: str) -> str:
    words = unicodedata.normalize("NFKC", text).replace("׳", "'").split()
    if len(words) >= 2 and all(w in _LETTER_NAMES for w in words):
        return "".join(_LETTER_NAMES[w] for w in words)
    return ""


def _skeleton(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).lower().replace("׳", "'").replace("’", "'")
    t = re.sub(r"[‎‏‪-‮⁦-⁩()\[\]{}.,:;!?\"`]", " ", t)
    out = []
    if HEBREW.search(t):
        t = t.replace("״", "").replace("׳", "'")
        for i, ch in enumerate(t):
            if ch in _HE:
                nxt = t[i + 1] if i + 1 < len(t) else ""
                out.append(_HE_GERESH.get(ch, _HE[ch]) if nxt == "'" else _HE[ch])
            elif ch.isdigit():
                out.append(ch)
    else:
        t = re.sub(r"tion", "sn", t)
        t = re.sub(r"ph", "p", t)
        t = re.sub(r"ck|q|c(?=[aou]|$|[^eiy])", "k", t)
        t = re.sub(r"c", "s", t)
        t = re.sub(r"x", "ks", t)
        t = re.sub(r"th", "t", t)
        t = re.sub(r"sh|ch", "s", t)
        for i, ch in enumerate(t):
            if ch == "v" and i > 0 and t[i - 1] != " ":
                out.append("b")  # Hebrew writes a middle v as ב: Canva = קאנבה
                continue
            if ch in "aeiouwyhv' -":
                continue
            out.append({"f": "p", "z": "s", "j": "g"}.get(ch, ch) if ch.isalnum() else "")
    sk = "".join(out)
    return re.sub(r"(.)\1+", r"\1", sk)  # double letters sound single


_CONFUSED = {frozenset(p) for p in ("ts", "kg", "bp", "dt")}  # sounds speech-to-text mixes up


def _sound_score(q: str, name: str) -> float:
    ac = _acronym(q)
    if ac:
        words = _norm(name).split()
        initials = "".join(w[0] for w in words if w)
        return 88 if (words and words[0] == ac) or initials == ac else 0
    a, b = _skeleton(q), _skeleton(name)
    if len(a) < 2 or not b:
        return 0
    if a == b:
        return 85
    words = [_skeleton(w) for w in name.split()]
    first = words[0] if words else ""
    if a == first:
        return 80
    if len(a) >= 4 and a in words:  # "אקרובט" = the Acrobat in "Adobe Acrobat"
        return 75
    if b.startswith(a) and len(a) >= 5:
        return 72
    if len(a) <= 4:  # short names: exact, or one middle sound off (Notion: נוטיון), never more
        for cand in (b, first):
            diff = [(x, y) for x, y in zip(a, cand) if x != y]
            if len(a) >= 3 and len(cand) == len(a) and len(diff) == 1 and frozenset(diff[0]) in _CONFUSED:
                return 55
        return 0
    r = max(difflib.SequenceMatcher(None, a, b).ratio(), difflib.SequenceMatcher(None, a, first).ratio() if first else 0)
    return r * 75 if r >= 0.8 else r * 40


def resolve(query: str, apps: list[App]) -> tuple[App | None, list[App]]:
    """Best match and up to five candidates."""
    qs = _queries(query)
    if not qs:
        return None, []
    spoken = [query] + [re.sub(r"^(?:את |ה(?=[א-ת]{3,}))", "", query.strip())]
    scored = []
    for a in apps:
        n = _norm(a.name)
        s = max(_score(q, n) for q in qs)
        if HEBREW.search(query) and not HEBREW.search(n):  # said in Hebrew letters, named in English
            s = max(s, max(_sound_score(q, a.name) for q in spoken))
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
