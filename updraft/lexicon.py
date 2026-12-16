"""Put English terms back into English in what the speech recognizer heard.

Hebrew speech recognition writes English words in Hebrew letters: "אס קיו אל" for SQL,
"יו אר אל" for URL, "פייתון" for Python, "גיטהאב נקודה קום" for github.com. English
recognition has its own habits: "U R L", "sequel server". Both are turned back into the
spelling people mean before the text reaches the instant commands or Claude, so a
spoken "תפתח את הגיטהאב" or "תכתוב SQL" works like a typed one.

Guarded so ordinary Hebrew stays untouched: letter names that are also everyday words
("אם", "אל", "או", "די") only count inside a run that is clearly spelled out.
"""
from __future__ import annotations

import re
import unicodedata

HE = r"֐-׿"

# -------------------------------------------------------------------- spelled letters
LETTERS = {
    "איי": "A|I", "אי": "E|I", "בי": "B", "סי": "C", "די": "D", "אף": "F", "ג'י": "G", "אייץ'": "H", "אייצ'": "H",
    "הייץ'": "H", "ג'יי": "J", "קיי": "K", "אל": "L", "אם": "M", "אן": "N", "או": "O", "פי": "P", "קיו": "Q",
    "אר": "R", "ארר": "R", "אס": "S", "טי": "T", "יו": "U", "וי": "V", "דאבל יו": "W", "דבל יו": "W",
    "דאבליו": "W", "דבליו": "W", "אקס": "X", "איקס": "X", "וואי": "Y", "זי": "Z", "זד": "Z", "זט": "Z",
}
# "איי" is both A and I in Hebrew writing: pick the reading that is a known acronym
KNOWN = set("""AI API IP CI CD CICD UI UX IT HR AWS GCP SQL URL URI PDF HTML CSS JSON XML CSV TSV IDE SDK CLI GUI VPN DNS
SSH SSL TLS LLM GPT KPI ROI CRM ERP SEO BI DB PR QA VS MCP RAG USB CPU GPU RAM SSD HDD HTTP HTTPS FTP OS PC IO
NPM JS TS PHP CMS DAX ETL OKR CEO CTO CFO VP PM PO HDMI WIFI ID PIN OTP SMS MMS QR NFC AR VR ML NLP OCR TTS STT
ASAP FAQ PNG JPG JPEG GIF SVG MP3 MP4 S3 EC2 H264 4K ZIP EXE DLL MSI IIS AD SSO MFA IAM VM EC SQS SNS RDS EKS AKS GKE S3 OK""".split())


def _pick(options: list[list[str]]) -> str:
    combos = [""]
    for opts in options:
        combos = [c + o for c in combos for o in opts][:64]
    for c in combos:
        if c in KNOWN:
            return c
    return combos[0]


# letter names that are also common Hebrew words: never an acronym on their own
AMBIGUOUS = {"אל", "אם", "או", "אי", "אן", "אף", "די", "בי"}
PREFIX = "ובלהמשכ"
DIGITS = {"זירו": "0", "וואן": "1", "טו": "2", "תו": "2", "תרי": "3", "ת'רי": "3", "פור": "4", "פייב": "5",
          "סיקס": "6", "סבן": "7", "אייט": "8", "ניין": "9"}  # Hebrew one-letter prefixes: ה-SQL, ב-Python, ל-GitHub

# ----------------------------------------------------------------------- known terms
# Only terms whose English spelling matters (names, languages, tools, formats, UI words).
# Words the instant commands and the app aliases already understand are left out on purpose.
TERMS = {
    # languages and runtimes
    "פייתון": "Python", "פיתון": "Python", "ג'אווה סקריפט": "JavaScript", "ג'אווהסקריפט": "JavaScript",
    "ג'אוה סקריפט": "JavaScript", "ג'אווה": "Java", "ג'אוה": "Java", "טייפ סקריפט": "TypeScript",
    "טייפסקריפט": "TypeScript", "סי שארפ": "C#", "סי פלוס פלוס": "C++", "ראסט": "Rust", "קוטלין": "Kotlin",
    "סוויפט": "Swift", "גולנג": "Go", "נוד ג'יי אס": "Node.js", "נוד": "Node.js", "פאוורשל": "PowerShell",
    "פאוור של": "PowerShell",
    # frameworks and libraries
    "ריאקט": "React", "ריאקט נייטיב": "React Native", "אנגולר": "Angular", "נקסט ג'יי אס": "Next.js",
    "נקסט": "Next", "טיילווינד": "Tailwind", "ג'נגו": "Django", "דג'נגו": "Django", "פלאסק": "Flask",
    "פאסט איי פי איי": "FastAPI", "פנדס": "pandas", "פנדאס": "pandas", "נאמפיי": "NumPy", "נאמפאי": "NumPy",
    "טנסורפלו": "TensorFlow", "טנסור פלו": "TensorFlow", "פייטורץ'": "PyTorch", "פאי טורץ'": "PyTorch",
    "לנגצ'יין": "LangChain", "לאנג צ'יין": "LangChain", "סטרימליט": "Streamlit", "פלוטלי": "Plotly",
    "מאטפלוטליב": "matplotlib", "ג'ופיטר": "Jupyter",
    # dev tools and platforms
    "גיטהאב": "GitHub", "גיט האב": "GitHub", "גיטלאב": "GitLab", "גיט לאב": "GitLab", "גיט": "git",
    "דוקר": "Docker", "קוברנטיס": "Kubernetes", "קוברנטס": "Kubernetes", "ג'נקינס": "Jenkins",
    "ג'ירה": "Jira", "קונפלואנס": "Confluence", "נוטיון": "Notion", "נושן": "Notion", "פיגמה": "Figma",
    "טרלו": "Trello", "מונדיי": "monday.com", "קרסר": "Cursor", "וי אס קוד": "VS Code", "פוסטמן": "Postman",
    "סטאק אוברפלו": "Stack Overflow", "סטאקאוברפלו": "Stack Overflow", "אן פי אם": "npm", "פיפ": "pip",
    "וורדפרס": "WordPress", "שופיפיי": "Shopify", "ויקס": "Wix", "ורסל": "Vercel", "נטליפיי": "Netlify",
    "קלאודפלר": "Cloudflare", "קלאוד פלר": "Cloudflare", "שרפוינט": "SharePoint", "שייר פוינט": "SharePoint",
    "לינוקס": "Linux", "אובונטו": "Ubuntu", "ווינדוס": "Windows", "אנדרואיד": "Android",
    # cloud and data
    "אז'ור": "Azure", "אזור קלאוד": "Azure", "גוגל קלאוד": "Google Cloud", "פיירבייס": "Firebase",
    "סופבייס": "Supabase", "פוסטגרס": "PostgreSQL", "פוסטגרס קיו אל": "PostgreSQL", "פוסטגרסקיואל": "PostgreSQL",
    "מאי סיקוול": "MySQL", "מיי סיקוול": "MySQL", "סיקוול סרבר": "SQL Server", "סיקוול": "SQL",
    "מונגו די בי": "MongoDB", "מונגו": "MongoDB", "רדיס": "Redis", "אורקל": "Oracle", "סנופלייק": "Snowflake",
    "דאטאבריקס": "Databricks", "דאטה בריקס": "Databricks", "ביג קוורי": "BigQuery", "ביגקוורי": "BigQuery",
    "טאבלו": "Tableau", "פאוור בי איי": "Power BI", "פאואר בי איי": "Power BI", "פאוור בי": "Power BI",
    "פאוור אוטומייט": "Power Automate", "פאוור אפס": "Power Apps", "פאוור פייג'ס": "Power Pages", "פאוור קוורי": "Power Query", "דאקס": "DAX", "פאבריק": "Fabric",
    "דאטאבייס": "database", "דאטה בייס": "database", "דאטהבייס": "database", "פיבוט טייבל": "pivot table",
    "פיבוט": "pivot", "וי לוקאפ": "VLOOKUP", "ויי לוקאפ": "VLOOKUP", "אקס לוקאפ": "XLOOKUP", "איקס לוקאפ": "XLOOKUP",
    "דשבורד": "dashboard",
    # AI
    "אנתרופיק": "Anthropic", "אופן איי איי": "OpenAI", "אופןאיי": "OpenAI", "ג'מיני": "Gemini",
    "קופיילוט": "Copilot", "קו פיילוט": "Copilot", "הגינג פייס": "Hugging Face",
    "מיסטרל": "Mistral", "פרומפט": "prompt", "אמבדינג": "embedding", "אמבדינגס": "embeddings",
    "קלוד קוד": "Claude Code",
    # formats
    "ג'ייסון": "JSON", "ג'יסון": "JSON", "יאמל": "YAML", "ימל": "YAML", "מארקדאון": "Markdown",
    "מרקדאון": "Markdown", "רג'קס": "regex", "רגקס": "regex", "רג'קס": "regex",
    # web and UI words people say in English
    "סייב": "Save", "סאבמיט": "Submit", "ריפרש": "Refresh", "לוג אין": "Log in", "לוגאין": "Log in",
    "לוג אאוט": "Log out", "סיין אין": "Sign in", "סיין אפ": "Sign up", "סיינאפ": "Sign up",
    "אנדו": "Undo", "רידו": "Redo", "דאונלואד": "Download", "אפלואד": "Upload", "סטינגס": "Settings",
    "דרופדאון": "dropdown", "צ'קבוקס": "checkbox", "פופאפ": "popup", "פופ אפ": "popup",
    "ג'ימייל": None,  # handled by the instant commands
}
TERMS = {k: v for k, v in TERMS.items() if v}

# "גיטהאב נקודה קום" -> github.com
DOMAINS = {"קום": "com", "אורג": "org", "נט": "net", "איו": "io", "דב": "dev", "איי איי": "ai", "קו נקודה איל": "co.il",
           "קו דוט איל": "co.il", "קו איל": "co.il", "אדיו": "edu", "גוב": "gov"}
SITE_NAMES = {"גוגל": "google", "יוטיוב": "youtube", "ויקיפדיה": "wikipedia", "פייסבוק": "facebook",
              "גיטהאב": "github", "אמזון": "amazon", "לינקדאין": "linkedin", "נטפליקס": "netflix",
              "אינסטגרם": "instagram", "רדיט": "reddit", "ווינט": "ynet", "וואלה": "walla", "קלוד": "claude",
              "אנתרופיק": "anthropic", "ספוטיפיי": "spotify", "וויז": "waze", "טוויטר": "twitter",
              "מדיום": "medium", "ורסל": "vercel", "נוטיון": "notion"}
DOT = r"(?:נקודה|דוט|דאט)"

# English recognizer habits
EN_FIXES = [
    (r"\bmy ?sequel\b", "MySQL"), (r"\bpost ?gres(?:s)?(?: ?sequel| ?q ?l)?\b", "PostgreSQL"),
    (r"\bno ?sequel\b", "NoSQL"), (r"\bsequel server\b", "SQL Server"), (r"\bsequel\b(?= (?:query|queries|table|database))", "SQL"),
    (r"\bjason\b(?= (?:file|format|object|data))", "JSON"), (r"\bpie ?torch\b", "PyTorch"), (r"\bnum ?pie\b", "NumPy"),
    (r"\bget ?hub\b", "GitHub"), (r"\bgit ?hub\b", "GitHub"), (r"\bkuber ?net(?:t)?es\b", "Kubernetes"),
    (r"\bjava ?script\b", "JavaScript"), (r"\btype ?script\b", "TypeScript"), (r"\bc sharp\b", "C#"),
    (r"\bc plus plus\b", "C++"), (r"\bnode js\b", "Node.js"), (r"\bnext js\b", "Next.js"),
    (r"\bv ?s code\b", "VS Code"), (r"\bpower ?shell\b", "PowerShell"), (r"\bopen ?a ?i\b", "OpenAI"),
]


def _clean(text: str) -> str:
    t = unicodedata.normalize("NFKC", text)
    return t.replace("׳", "'").replace("’", "'").replace("`", "'").replace("״", '"')


def _sub_terms(t: str) -> str:
    keys = sorted(TERMS, key=len, reverse=True)
    pat = re.compile(rf"(?<![{HE}\w'])([{PREFIX}]{{0,2}}?)({'|'.join(re.escape(k) for k in keys)})(?![{HE}\w'])")

    def rep(m: re.Match) -> str:
        pre, word = m.group(1), m.group(2)
        return f"{pre}-{TERMS[word]}" if pre else TERMS[word]
    return pat.sub(rep, t)


def _sub_domains(t: str) -> str:
    suffix = "|".join(re.escape(k) for k in sorted(DOMAINS, key=len, reverse=True))
    pat = re.compile(rf"(?<![{HE}\w])([{PREFIX}]??)([{HE}A-Za-z0-9\-]+)\s*{DOT}\s*({suffix})(?![{HE}\w])")

    def rep(m: re.Match) -> str:
        pre, name, suf = m.group(1), m.group(2), m.group(3)
        base = SITE_NAMES.get(name, SITE_NAMES.get(name[1:]) if name[:1] in PREFIX else None)
        if base and name not in SITE_NAMES:  # the prefix was glued to the site name
            pre = name[0]
        base = base or (name.lower() if re.fullmatch(r"[A-Za-z0-9\-]+", name) else None)
        if not base:
            return m.group(0)
        return f"{pre}-{base}.{DOMAINS[suf]}" if pre else f"{base}.{DOMAINS[suf]}"
    t = pat.sub(rep, t)
    # "www נקודה" / "נקודה קום" left alone; "סלאש" inside a spoken address
    return re.sub(rf"(?<=[a-z0-9])\s*(?:סלאש|סלש)\s*(?=[a-z0-9])", "/", t)


def _sub_letters(t: str) -> str:
    tokens = t.split(" ")
    out, i = [], 0
    names = sorted(LETTERS, key=lambda k: -len(k.split()))

    def letter_at(j: int, allow_prefix: bool):
        """(letter, tokens used, prefix, name) for a letter name starting at token j."""
        for name in names:
            parts = name.split()
            seg = tokens[j:j + len(parts)]
            if len(seg) < len(parts):
                continue
            first, rest = seg[0], seg[1:]
            if rest != parts[1:]:
                continue
            if first == parts[0]:
                return LETTERS[name], len(parts), "", name
            if allow_prefix and first[:1] in PREFIX and first[1:] == parts[0]:
                return LETTERS[name], len(parts), first[0], name
        return None

    while i < len(tokens):
        run, j, prefix = [], i, ""
        while j < len(tokens):
            hit = letter_at(j, allow_prefix=not run)
            if not hit:
                break
            if not run:
                prefix = hit[2]
            run.append(hit)
            j += hit[1]
        while run and j < len(tokens) and tokens[j] in DIGITS:  # MP4, S3, EC2
            run.append((DIGITS[tokens[j]], 1, "", tokens[j]))
            j += 1
        if len(run) >= 2:
            clear = sum(1 for h in run if h[3] not in AMBIGUOUS)
            letters_only = [h for h in run if h[3] not in DIGITS]
            known = _pick([h[0].split("|") for h in run]) in KNOWN
            # "או אם" (or if) stays Hebrew; "פי די אף" is PDF; "אל אל אם" only as the known LLM
            if letters_only and (clear >= 1 or (known and len(run) >= 3)):
                word = _pick([h[0].split("|") for h in run])
                out.append(f"{prefix}-{word}" if prefix else word)
                i = j
                continue
        out.append(tokens[i])
        i += 1
    return " ".join(out)


def _fix_english(t: str) -> str:
    # "U R L" / "u r l" -> "URL": three or more single letters in a row
    t = re.sub(r"\b(?:[A-Za-z] ){2,}[A-Za-z]\b", lambda m: m.group(0).replace(" ", "").upper(), t)
    t = re.sub(r"\b([a-z0-9\-]+) dot (com|org|net|io|dev|ai|co\.il|edu|gov)\b", r"\1.\2", t, flags=re.I)
    for pat, rep in EN_FIXES:  # never inside an address: github.com stays lower case
        t = re.sub(pat + r"(?![.\w])", rep, t, flags=re.I)
    return t


USER_FILE_NAME = "terms.txt"
_user_mtime: float | None = None


def load_user_terms(path) -> int:
    """Extra terms from ~/.updraft/terms.txt, one per line: "סיילספורס = Salesforce".
    Lines starting with # are notes. Reloaded when the file changes."""
    global _user_mtime
    try:
        m = path.stat().st_mtime
    except OSError:
        return 0
    if m == _user_mtime:
        return 0
    _user_mtime = m
    n = 0
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):
        return 0
    for line in lines:
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        heard, meant = (x.strip() for x in line.split("=", 1))
        if heard and meant and len(heard) <= 60 and len(meant) <= 80:
            TERMS[_clean(heard)] = meant
            n += 1
    return n


def normalize(text: str) -> str:
    """What the user meant, with English terms spelled in English. Safe to call on anything."""
    if not text:
        return text
    t = _clean(text)
    if re.search(f"[{HE}]", t):
        t = _sub_domains(t)
        t = _sub_terms(t)  # first, so "וי אס קוד" is VS Code and not "VS קוד"
        t = _sub_letters(t)
    t = _fix_english(t)
    return re.sub(r"[ \t]{2,}", " ", t).strip()
