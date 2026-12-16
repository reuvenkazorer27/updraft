"""The speech page's echo filter, run in Node against what the mic really heard."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

EAR = Path(__file__).resolve().parents[1] / "updraft" / "web" / "ear.html"

REPLY_HE = ('JSON הוא פורמט טקסט פשוט לשמירת נתונים ולהעברתם, שבנוי מזוגות של מפתח וערך. API הוא ממשק שמגדיר '
            'איך תוכנה אחת מבקשת מידע או פעולה מתוכנה אחרת. בהרבה מקרים התשובה שה-API מחזיר כתובה בפורמט JSON. '
            '37 כפול 12 שווה 444.')
REPLY_EN = ("Done. I opened Calculator, typed 245 times 0.18 and pressed equals. The answer is 44.1, "
            "and it is still showing on the screen in case you want to copy it.")


def run_node(cases):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    html = EAR.read_text(encoding="utf-8")
    block = html[html.index("const FINALS"):html.index("function resetEar")]
    stop = re.search(r"const STOP_WORDS = .*;", html).group(0)
    js = (stop + "\nlet spokenGrams = new Set(), spokenText = ' ';\n" + block +
          "\nconst cases = " + json.dumps(cases, ensure_ascii=False) + ";\n"
          "console.log(JSON.stringify(cases.map(([reply, heard]) => { spokenGrams = grams(reply); "
          "spokenText = ' ' + reply.split(/\\s+/).map(letters).join(' ') + ' '; "
          "return [isEcho(heard), stripEcho(heard)]; })));")
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_own_voice_is_recognized_as_echo():
    echoes = [
        (REPLY_HE, "סין פורמטקסט פשוט לשמירת נת"),         # recorded live: glued, cut off, JSON -> סין
        (REPLY_HE, "הוא ממשק שמגדיר איך תוכנה אחת מבקשת"),
        (REPLY_HE, "ובהרבה מקרים התשובה שהאיי פי איי מחזיר"),  # prefix + sound-spelled API
        (REPLY_HE, "שלושים ושבע כפול 12 שווה 444"),
        (REPLY_EN, "I opened calculator typed 245 times"),
        (REPLY_EN, "it is still showing on the screen"),
        (REPLY_HE, "פשוט"),                                  # a lone word never interrupts
    ]
    assert all(echo for echo, _ in run_node(echoes))


def test_real_interruption_still_gets_through():
    real = [
        (REPLY_HE, "רגע תעצור ותפתח לי את הוואטסאפ"),
        (REPLY_HE, "עזוב את זה תשלח מייל לדני על הפגישה מחר"),
        (REPLY_EN, "wait no open Spotify instead please"),
        (REPLY_HE, "עצור"),                                  # stop words always count
    ]
    assert not any(echo for echo, _ in run_node(real))


def test_echo_glued_before_the_users_words_is_stripped():
    [(_, rest)] = run_node([(REPLY_HE, "שווה 444 תפתח לי את הוואטסאפ")])
    assert rest == "תפתח לי את הוואטסאפ"


def test_voice_choice_finds_hebrew_spelled_voice_names():
    """Edge names its Hebrew voices in Hebrew ("Microsoft אברי Online"). Recorded from a real Edge."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    html = EAR.read_text(encoding="utf-8")
    block = html[html.index("const VOICE_NAMES"):html.index("// Tell Updraft which voices")]
    voices = [("Microsoft Asaf - Hebrew (Israel)", "he-IL"),
              ("Microsoft הילה Online (Natural) - Hebrew (Israel)", "he-IL"),
              ("Microsoft אברי Online (Natural) - Hebrew (Israel)", "he-IL"),
              ("Microsoft Zira - English (United States)", "en-US"),
              ("Microsoft Aria Online (Natural) - English (United States)", "en-US"),
              ("Microsoft Guy Online (Natural) - English (United States)", "en-US")]
    js = ("const speechSynthesis = {getVoices: () => " + json.dumps([{"name": n, "lang": l} for n, l in voices],
                                                                   ensure_ascii=False) + "};\n" + block +
          "\nconsole.log(JSON.stringify([['he','male'],['he','female'],['en','male'],['en','female']]"
          ".map(([c, g]) => pickVoice(c, g).name)));")
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    he_m, he_f, en_m, en_f = json.loads(out.stdout)
    assert "אברי" in he_m and "הילה" in he_f and "Guy" in en_m and "Aria" in en_f
