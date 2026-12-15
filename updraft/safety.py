"""Where input is never sent.

1. Sensitive windows: password managers, banks, payment, security prompts.
2. Our own approval UI (panel tab, companion, overlay), so the model can never
   approve its own batch by clicking it or pressing keys into it.
3. Shells and the agent host: terminals, the Run dialog and Claude itself.
   The action vocabulary has no shell primitive, and typing into a terminal
   (or into Claude Code's own prompt) would be a back door around that.
"""
from __future__ import annotations

SENSITIVE_KEYWORDS = (
    "1password", "bitwarden", "keepass", "lastpass", "dashlane", "authenticator",
    "credential manager", "windows security",
    "bank hapoalim", "hapoalim", "leumi", "discount bank", "mizrahi", "tefahot",
    "בנק", "הפועלים", "לאומי", "דיסקונט", "מזרחי", "paypal", "paybox",
    "online banking", "banking",
    "private key", "seed phrase", "recovery phrase",
    "user account control",
)

OWN_UI_MARKERS = ("updraft",)

BLOCKED_PROCESSES = {
    "windowsterminal.exe", "openconsole.exe", "conhost.exe", "cmd.exe", "powershell.exe",
    "pwsh.exe", "powershell_ise.exe", "wt.exe", "mintty.exe", "alacritty.exe",
    "wezterm-gui.exe", "hyper.exe", "tabby.exe", "claude.exe", "consent.exe",
    "credentialuibroker.exe", "regedit.exe", "mmc.exe", "taskmgr.exe",
}

BLOCKED_CHORDS = {"win+r", "win+x", "ctrl+alt+delete", "ctrl+shift+escape"}


_INVISIBLE = {c: None for c in (0x200B, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
                                 0x2066, 0x2067, 0x2068, 0x2069, 0xFEFF)}


def check_window(title: str | None, process: str | None = None) -> str | None:
    """Return a refusal reason, or None when input there is allowed."""
    t = (title or "").translate(_INVISIBLE).lower()
    p = (process or "").lower()
    if any(m in t for m in OWN_UI_MARKERS):
        return "that is updraft's own approval UI; the model may never act on it"
    if p in BLOCKED_PROCESSES:
        return f"input to {process} is blocked (terminals, shells, system tools and Claude itself are off-limits)"
    if p == "explorer.exe" and t == "run":
        return "the Run dialog is a shell; input there is blocked"
    if any(k in t for k in SENSITIVE_KEYWORDS):
        return f"the window '{title}' looks sensitive (banking/passwords/security); the user must do this part"
    return None


def check_chord(chord: str) -> str | None:
    c = "+".join(p.strip() for p in chord.lower().split("+"))
    if c in BLOCKED_CHORDS:
        return f"the key chord {chord} opens a shell/system surface and is blocked"
    return None
