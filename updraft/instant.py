"""Instant commands: short, unambiguous phrases (Hebrew or English) that run
locally in a few milliseconds instead of a model round trip: scrolling, tabs,
back/forward, clipboard, a key press, typing a short text, opening an app.

Anything that sounds like a task ("...and then...", several clauses, a
recipient) is left to Claude. Instant commands go through the same gate and
safety checks as everything else; they never send, delete or pay.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

_TASKY = re.compile(r"(\s(and|then|after|before|but)\s|\sו?אז\s|\sואחר\s|\sאחרי\s|[,;:?])", re.I)

_KEYS: list[tuple[re.Pattern, str, dict]] = []


def _k(pattern: str, key: str, he: str, en: str) -> None:
    _KEYS.append((re.compile(rf"^(?:{pattern})[.!]?$", re.I), key, {"he": he, "en": en}))


_k(r"(טאב|לשונית) (הבא|הבאה)|next tab", "ctrl+tab", "הטאב הבא", "Next tab")
_k(r"(טאב|לשונית) (הקודם|הקודמת)|previous tab|prev tab", "ctrl+shift+tab", "הטאב הקודם", "Previous tab")
_k(r"(תפתח |פתח )?(טאב|לשונית) (חדש|חדשה)|new tab", "ctrl+t", "טאב חדש", "New tab")
_k(r"(תסגור|סגור) (את )?(ה)?(טאב|לשונית)|close (the )?tab", "ctrl+w", "סגרתי את הטאב", "Closed the tab")
_k(r"(תחזור|חזור) (אחורה|לדף הקודם)|go back|back", "alt+left", "חזרה אחורה", "Back")
_k(r"(תתקדם|קדימה)|go forward|forward", "alt+right", "קדימה", "Forward")
_k(r"(תעתיק|העתק)|copy( that| it)?", "ctrl+c", "הועתק", "Copied")
_k(r"(תדביק|הדבק)|paste( it)?", "ctrl+v", "הודבק", "Pasted")
_k(r"(תבטל|בטל) (את )?(זה|הפעולה)|undo( that)?", "ctrl+z", "בוטל", "Undone")
_k(r"(תשמור|שמור)( את זה)?|save( it| this)?", "ctrl+s", "נשמר", "Saved")
_k(r"(תסמן|סמן) (את )?הכל|select all", "ctrl+a", "סומן הכל", "Selected all")
_k(r"(תרענן|רענן)( את הדף)?|refresh|reload", "f5", "רענון", "Refreshed")
_k(r"(תלחץ |לחץ )?(אנטר|enter)|press enter", "enter", "אנטר", "Enter")
_k(r"(תלחץ |לחץ )?(אסקייפ|escape|esc)|press escape", "escape", "Escape", "Escape")
_k(r"(תראה|הצג) (לי )?(את )?שולחן (ה)?עבודה|show (the )?desktop", "win+d", "שולחן העבודה", "Desktop")
_k(r"(תגדיל|הגדל)( את)?( זה)?|zoom in", "ctrl+plus", "הגדלה", "Zoomed in")
_k(r"(תקטין|הקטן)( את)?( זה)?|zoom out", "ctrl+minus", "הקטנה", "Zoomed out")

_SCROLL = re.compile(r"^(?:ת?גלול|לגלול|scroll|go|move|ת?רד|לרדת|ת?עלה|לעלות)\s*(למטה|למעלה|down|up)?"
                     r"(?:\s*(עוד|more|a bit|a little|קצת|עוד קצת|הרבה|a lot))?[.!]?$", re.I)
_POLITE = re.compile(r"^(?:(?:אתה |את )?(?:יכול|יכולה|תוכל|תוכלי)\s+(?:בבקשה\s+)?|בבקשה\s+|please\s+|(?:can|could|would) you\s+(?:please\s+)?)", re.I)
_POLITE_END = re.compile(r"\s+(?:בבקשה|please|for me|לי)$", re.I)
# infinitive / imperative forms that people use after "can you"
_INF = {"לגלול": "גלול", "לרדת": "רד", "לעלות": "עלה", "לפתוח": "פתח", "להקליד": "הקלד", "להעתיק": "העתק",
        "להדביק": "הדבק", "לשמור": "שמור", "לסגור": "סגור", "לחזור": "חזור", "לרענן": "רענן", "לבטל": "בטל"}
_AGAIN = re.compile(r"^(?:עוד|עוד קצת|שוב|again|more|a little more|keep (going|scrolling))[.!]?$", re.I)
_TYPE = re.compile(r"^(?:תקליד|הקלד|type)\s+(.{1,80})$", re.I)
_OPEN = re.compile(r"^(?:ת?פתח(?: לי)?(?: את)?|open)\s+(.{2,40})$", re.I)

REPEAT_WINDOW_S = 15.0

WEB = [
    (r"(וו?ואטסאפ|וו?וצאפ|whats ?app) ?(ווב|web)", "web.whatsapp.com"),
    (r"(ג'?ימייל|גימייל|gmail)", "mail.google.com"),
    (r"(יוטיוב|youtube)", "www.youtube.com"),
    (r"(צ'?אט ?ג'?י ?פי ?טי|chat ?gpt)", "chatgpt.com"),
    (r"(גוגל דרייב|google drive|דרייב)", "drive.google.com"),
    (r"(גוגל|google)$", "www.google.com"),
    (r"(פייסבוק|facebook)", "www.facebook.com"),
    (r"(לינקדאין|linkedin)", "www.linkedin.com"),
    (r"(ווינט|ynet)", "www.ynet.co.il"),
]


@dataclass
class Plan:
    kind: str                 # key | scroll | type | open
    key: str = ""
    dy: int = 0
    text: str = ""
    say: dict | None = None


class Instant:
    def __init__(self) -> None:
        self.last: tuple[float, Plan] | None = None

    def match(self, text: str) -> Plan | None:
        t = " ".join(text.strip().split()).rstrip(".!")
        t = _POLITE_END.sub("", _POLITE.sub("", t))
        first, _, rest = t.partition(" ")
        if first in _INF:
            t = (_INF[first] + " " + rest).strip()
        if not t or len(t) > 90:
            return None
        if _AGAIN.match(t) and self.last and time.monotonic() - self.last[0] < REPEAT_WINDOW_S \
                and self.last[1].kind == "scroll":
            return self._remember(self.last[1])
        m = _SCROLL.match(t)
        if m:
            verb = t.split()[0]
            up = (m.group(1) or "").lower() in ("למעלה", "up") or verb in ("עלה", "תעלה", "לעלות")
            if not m.group(1) and verb in ("go", "move"):
                return None
            amt = (m.group(2) or "").lower()
            notches = 3 if amt in ("קצת", "a bit", "a little") else 10 if amt in ("הרבה", "a lot") else 8 if amt else 5
            return self._remember(Plan("scroll", dy=notches if up else -notches,
                                       say={"he": "גלילה", "en": "Scrolling"}))
        for pat, key, say in _KEYS:
            if pat.match(t):
                return self._remember(Plan("key", key=key, say=say))
        if _TASKY.search(" " + t + " "):
            return None  # sounds like a task: let Claude plan it
        m = _TYPE.match(t)
        if m:
            return self._remember(Plan("type", text=m.group(1).strip(), say={"he": "הוקלד", "en": "Typed"}))
        m = _OPEN.match(t)
        if m:
            name = m.group(1).strip().strip("\"'")
            words = name.split()
            # "open the calendar and move..." is a task; Hebrew joins clauses with a ו prefix
            if len(words) > 3 or any(w.startswith("ו") and len(w) > 3 for w in words[1:]):
                return None
            if re.search(r"(מייל|הודעה|email|message|file|קובץ|תיקייה|folder)", name, re.I):
                return None  # opening a specific item needs looking at the screen
            for pat, url in WEB:
                if re.search(pat, name, re.I):
                    return self._remember(Plan("open", text=url, say={"he": f"פותח את {name}", "en": f"Opening {name}"}))
            if re.search(r"(^|\s)ה?(ווב|web|אתר|site|דף|page)(\s|$)", name, re.I):
                return None  # some website: let Claude find the address
            return self._remember(Plan("open", text=name, say={"he": f"פותח את {name}", "en": f"Opening {name}"}))
        return None

    def _remember(self, p: Plan) -> Plan:
        self.last = (time.monotonic(), p)
        return p


def run(session, plan: Plan) -> str:
    """Execute through the normal preview → gate → execute path. Returns the
    session's result text."""
    from .session import UpdraftError

    session.capture()
    fg = session.desktop.foreground()
    if plan.kind == "open":
        try:
            if re.search(r"\.[a-z]{2,}(/|$)", plan.text, re.I) and " " not in plan.text:
                out = session.open_url(plan.text, comment=(plan.say or {}).get(session.hub.lang, ""))
            else:
                out = session.open_app(plan.text, comment=(plan.say or {}).get(session.hub.lang, ""))
        except UpdraftError as e:
            return f"refused: {e}"
        text = str(out[0]) if out else ""
        return text.replace("done:", "executed 1 - done:") if text.startswith("done:") else text
    if plan.kind == "scroll":
        f = session._frame(None)
        if fg and fg.rect:
            l, t, r, b = fg.rect
            x, y = f.to_image((l + r) // 2, (t + b) // 2)
        else:
            x, y = f.width // 2, f.height // 2
        acts = [{"type": "scroll", "x": int(x), "y": int(y), "dy": plan.dy}]
        window = None
    elif plan.kind == "type":
        acts = [{"type": "type", "text": plan.text}]
        window = fg.id if fg else None
    else:
        acts = [{"type": "key", "key": plan.key}]
        window = fg.id if fg else None
    try:
        out = session.act(acts, comment=(plan.say or {}).get(session.hub.lang, ""), window=window, wait_seconds=60)
    except UpdraftError as e:
        return f"refused: {e}"
    return str(out[0]) if out else ""
