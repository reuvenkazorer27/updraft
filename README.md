<div align="center">

# Updraft

**Talk to your Windows PC. Claude, ChatGPT or Gemini does the clicking.**

A small floating orb for Windows. Click it, say what you want in **English or Hebrew**,
and the assistant you choose opens apps, clicks, types and scrolls for you.<br>
It runs on your own **Claude, ChatGPT or Google AI subscription**, so there's no API key and no per-token bill.

![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-5A2BFF?style=flat-square)
![Claude · ChatGPT · Gemini](https://img.shields.io/badge/Claude%20%C2%B7%20ChatGPT%20%C2%B7%20Gemini-your%20subscription-14C4FF?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%2B-5A2BFF?style=flat-square)
![English · Hebrew](https://img.shields.io/badge/English%20%C2%B7%20Hebrew-RTL%20ready-14C4FF?style=flat-square)
![License: MIT](https://img.shields.io/badge/License-MIT-DD0F6B?style=flat-square)

<img src="docs/orb-states.png" alt="The Updraft orb listening, working, answering and asking for approval" width="100%">

[Requirements](#requirements) · [Install](#install) · [Using the orb](#using-the-orb) · [How it works](#how-it-works) · [Safety](#safety) · [Dependencies](#dependencies)

</div>

---

## What it is

Updraft is a voice front end that lets a coding agent you already pay for use your Windows desktop: [Claude Code](https://claude.com/claude-code), OpenAI's [Codex CLI](https://github.com/openai/codex) (ChatGPT) or Google's [Antigravity CLI](https://antigravity.google/docs) (Gemini).

- 🎙️ **Just talk.** Click the orb or press `Ctrl+Space` and speak. When you pause, the request is sent. You don't need to type anything.
- ⚡ **It acts quickly.** Ordinary steps run right away, and a short caption beside the orb shows what it's doing.
- ✋ **It asks before anything that matters.** Sending, deleting, buying, publishing and paying always wait for you to hold the orb.
- 🌐 **It works in Hebrew.** Speech, answers, captions and the menu are all available in Hebrew and English, with proper right-to-left text. It also reads Hebrew button names in apps through Windows UI Automation.
- 🖱️ **You see where it acts.** Its own cursor travels on a soft arc to each spot before it clicks, with an Updraft name tag and the step it's about to do, then squishes and ripples on the click (pink for steps that need your OK). It's click-through and never appears in screenshots.
- 🗣️ **Say as much as you want.** It keeps listening until you've really finished talking (about 2 seconds of silence), or click the orb to send right away. After 30 seconds with nothing said, it stops listening by itself.
- 🔊 **It talks back.** Answers are read aloud in the language you spoke, in a male or female natural voice (pick it in the menu). Just start talking to interrupt it: it tells its own voice apart from yours, so it never cuts itself off. You can also click the orb, or turn spoken replies off from the menu.
- 🧠 **It remembers what you ask it to.** Say *"from now on..."* or *"remember that..."* and the rule is kept across restarts in `~/.updraft/memory.md`, a plain file you can read and edit. It saves only your own words, and shows every save on the orb.
- 🫧 **It stays small.** It's one 52 px orb that you can drag anywhere. It has no window and no dashboard, and it stays out of screenshots.

> *"Open Outlook and tell me what's urgent"* · *"Open WhatsApp"* · *"Scroll down a bit"* · *"Search Google for the weather in Tel Aviv"*

## Requirements

| You need | Why |
|---|---|
| **Windows 10 or 11** | Updraft drives the real Windows desktop: input, windows, UI Automation and the Start-menu app list. It isn't built for macOS or Linux. |
| **One brain, signed in with your plan** (see [Choose the brain](#choose-the-brain)) | **Claude** (Pro or Max) with [Claude Code](https://claude.com/claude-code), **ChatGPT** (Plus, Pro, Business) with the [Codex CLI](https://github.com/openai/codex), or **Google AI** (free, Pro or Ultra) with the [Antigravity CLI](https://antigravity.google/docs). Updraft starts that CLI, so the work runs on your plan. `updraft doctor` shows which ones it finds. |
| **Microsoft Edge** | Edge's built-in speech recognition powers the microphone, in Hebrew (`he-IL`) and English (`en-US`). Edge comes with Windows. |
| **Python 3.10+** | [python.org](https://www.python.org/downloads/windows/). Tick *"Add python.exe to PATH"* during setup. |
| **A microphone** | Any headset or built-in mic. |

## Install

```powershell
git clone https://github.com/reuvenkazorer27/updraft.git
cd updraft
python -m venv $HOME\.updraft\venv
& $HOME\.updraft\venv\Scripts\python.exe -m pip install .
```

This installs Updraft and its [dependencies](#dependencies) into its own virtual environment, so nothing else on your machine changes.

Check that the machine is ready, then start:

```powershell
& $HOME\.updraft\venv\Scripts\updraft.exe doctor
& $HOME\.updraft\venv\Scripts\updraft.exe live
```

The orb appears in the bottom corner of your screen. Click it and start talking.

> **Tip:** add `$HOME\.updraft\venv\Scripts` to your PATH so you can simply type `updraft live`.

## Using the orb

| Do this | What happens |
|---|---|
| **Click** or `Ctrl+Space` | Start or stop listening |
| **Talk, then pause** | Your request is sent |
| **Hold** the orb | Approve a step that's waiting for you |
| **Right-click** | Open the menu |
| **Drag** | Move it anywhere (it remembers where) |
| `Esc` `Esc`, or say *"stop"* | Stop everything right now |

<div align="center">
<img src="docs/menu.png" alt="The right-click menu" width="300">
</div>

From the menu you can switch between **English** and **Hebrew** with one tap, turn autopilot on or off, open the control room to type a task instead of saying it, or quit.

**What the orb shows**

| Look | Meaning |
|---|---|
| Slowly turning gradient ring | Ready |
| Cyan ring that moves with your voice | Listening |
| Spinning arc and dots, with a caption | Working |
| Magenta ring with a check mark | Waiting for your OK |
| A small bubble next to it | The answer |

### Hold to talk

In a shared room the open mic also hears other people. Turn on **Hold to talk** in the orb's menu: Updraft then listens only while you hold Ctrl+Space, and sends what you said the moment you let go, pauses included. Nobody else, and not Updraft's own voice, gets in while the keys are up. The setting is remembered.

### Choose the brain

Updraft works the same with three assistants. Pick one in the orb's menu (the ✦ row: **Claude · ChatGPT · Gemini**). The switch takes a second, keeps your remembered rules, and is remembered next time. Or choose at start with `updraft live --brain claude|chatgpt|gemini`.

| Brain | Install once | Sign in once (you do this, in your browser) |
|---|---|---|
| **Claude** (default) | [Claude Code](https://claude.com/claude-code) | `claude`, then log in |
| **ChatGPT** | `npm install -g @openai/codex` | `codex login`, *Sign in with ChatGPT* |
| **Gemini** | `irm https://antigravity.google/cli/install.ps1 \| iex` (PowerShell) | `agy login`, *Sign in with Google* |

Under the switch, the menu shows:

- **Model:** the model the brain uses. Click it to open the list and pick one (a check marks the current one). The list is what each CLI offers your account: Opus, Sonnet and Haiku for Claude, your ChatGPT plan's models for Codex, and the models `agy models` lists for Gemini. The choice is kept per brain.
- **Accounts, usage left:** each subscription, whether it is signed in, its plan, and how much is left of its limits (for example 60% of the 5-hour window and 89% of the week for Claude). A signed-out one has a **Sign in** button that opens that CLI's own sign-in in a terminal window; you sign in there yourself. Nothing here uses up a request: Claude reports its limits with each answer, Codex and Antigravity have their own usage commands.

Every brain gets the same Updraft tools, instructions and safety gate, and nothing else:

- **ChatGPT** runs `codex exec` per request and resumes the same thread, so follow-ups keep their context. Its shell, browser and computer-use tools are switched off, the sandbox is read-only, and your own `~/.codex/config.toml` is not loaded, so the Codex app's plugins and settings stay out of it.
- **Gemini** runs one `agy` session. Permission rules for that session only (never saved) allow Updraft's tools and deny shell commands, file writes and web or browser actions. It runs at low reasoning effort for quicker turns; pass `--model` to choose another model.
- Google moved personal and AI Pro / Ultra accounts from Gemini CLI to Antigravity CLI in June 2026, so Updraft uses `agy`.

Measured on the same machine with the same tasks (open an app, type, follow-up question): Claude about 8 s per request, ChatGPT 8 to 10 s, Gemini 5 to 14 s. Each brain uses your plan's own limits.

### Technical terms and app names

Speech recognition in one language often writes words from the other one phonetically. Updraft puts them back before anything acts on them:

| Heard | Becomes |
|---|---|
| spelled letters, e.g. "es kyu el" | `SQL` (also URL, API, PDF, CSS, MP4 and 100+ known acronyms) |
| "github dot com" | `github.com` |
| "my sequel", "java script", "U R L" | `MySQL`, `JavaScript`, `URL` |
| tool and product names | Python, Docker, Jira, Power BI, VLOOKUP and 150+ more |

Installed apps are also matched by how their name sounds, so apps that are not on any list still open. Everyday words are left alone.

Add your own words in `~/.updraft/terms.txt`, one per line, `heard = meant`. Changes apply on the next thing you say.

## How it works

```
 you ──voice──▶  Edge speech recognition (he-IL / en-US)
                        │
                        ▼
                  Updraft orb ──▶ instant commands (scroll, back, new tab, open app…) run locally in ~0.3 s
                        │
                        ▼
      claude -p  ·  codex exec  ·  agy   (the brain you chose, on your subscription)
                        │  MCP over local HTTP (127.0.0.1, secret token)
                        ▼
      Updraft tools: open_app · open_url · capture_screen · list_elements · act …
                        │
                        ▼
          safety gate ──▶ Windows input (SendInput, UI Automation)
```

- **Opening things is direct.** `open_app` finds installed apps by everyday name, in English or Hebrew ("Outlook", "WhatsApp", "Calculator", "Word") from the Start menu's own app list, then launches the app or brings it to the front if it's already open. `open_url` opens websites in your default browser. Neither goes through the Win key or the Start menu, which is a common reason other agents get stuck.
- **Common commands are instant.** Scroll, back, new tab, copy, zoom, "open X" and "again" are recognized locally and run in a fraction of a second, through the same safety gate. Everything else goes to the brain you chose.
- **Coordinates are accurate on any display.** Clicks map from the screenshot Claude sees back to real pixels, including at 150% scaling and on 4K.
- **One conversation.** The Claude session stays open while the orb runs, so follow-ups like *"now reply to the second one"* keep their context.

## Safety

Updraft is built so the agent **cannot approve its own actions**.

- **Autopilot** (on by default) runs ordinary steps immediately. Anything marked irreversible (send, submit, delete, buy, publish, pay) **always** waits for you to hold the orb. Only you can change this policy, from the menu. Claude can't change it. Use `updraft live --approve-each` to approve every single step.
- **STOP always wins.** `Esc Esc` (physical keys only), saying *"stop"*, or the menu stops everything. Touching the keyboard or mouse while it acts also pauses it.
- **Some things are off-limits:** password managers, banking and payment sites, security and UAC prompts, terminals, PowerShell, the Run dialog, Claude itself, and Updraft's own windows. Password fields are never typed into, and typing stops if the window in front changes mid-step.
- **Updraft can't see or approve itself.** Its windows are left out of every screenshot, and the orb ignores any input that Updraft generated.
- **Claude's tools are limited.** The live session can use only Updraft's tools. Shell, file-editing and web tools are disabled for it.
- **Your screen stays in your conversation.** Screenshots go only into your own Claude session. Speech recognition uses Edge's online service (Microsoft). Every step is logged locally in `~/.updraft/sessions/`.

## Dependencies

Installed automatically by `pip install .`:

| Package | Used for |
|---|---|
| [`mcp`](https://pypi.org/project/mcp/) ≥ 2.0 | The Model Context Protocol server that gives the brain (Claude Code, Codex or Antigravity) Updraft's tools |
| [`uvicorn`](https://pypi.org/project/uvicorn/) | Serves the MCP tools to the live Claude session over local HTTP |
| [`mss`](https://pypi.org/project/mss/) | Fast screenshots on every monitor |
| [`Pillow`](https://pypi.org/project/pillow/) | Image processing and drawing the orb, bubbles and menu |
| [`python-bidi`](https://pypi.org/project/python-bidi/) | Correct right-to-left rendering of Hebrew text |
| [`uiautomation`](https://pypi.org/project/uiautomation/) | Windows UI Automation: real names of buttons, fields and menus |

Everything else comes from the Python standard library and from Windows itself (`ctypes` calls into `user32`, `gdi32` and `kernel32` for input, windows and the layered orb). Outside Python, Updraft uses one brain CLI (**`claude`**, **`codex`** or **`agy`**) and **Microsoft Edge**. For development, add [`pytest`](https://pypi.org/project/pytest/) with `pip install -e ".[dev]"`.

## Other ways to use it

| Command | What it does |
|---|---|
| `updraft live` | The floating voice orb (main mode) |
| `updraft live --mock` | Try it on a virtual desktop without touching your real one |
| `updraft live --approve-each` | No autopilot: approve every step |
| `updraft go "task"` | Classic Claude Code in the terminal, with every step approved in a small window |
| `updraft install` | Register Updraft with Claude Code permanently (MCP server and `/updraft` skill). Preview with `--dry-run`; undo with `updraft uninstall` |
| `updraft autostart on` | Start the orb automatically when you sign in to Windows (`off` / `status` too) |
| `updraft doctor` | Check that this machine is ready |
| `updraft demo` | A scripted run on the virtual desktop, with frames saved to a folder |

<details>
<summary><b>MCP tools</b></summary>

| Tool | |
|---|---|
| `remember` · `forget` · `list_memory` | Standing rules you asked it to keep across sessions |
| `open_app` / `list_apps` | Open or find an installed app by name, in Hebrew or English |
| `open_url` | Open a website in the default browser |
| `screen_info` · `capture_screen` · `zoom` | See the screen |
| `list_windows` · `list_elements` | Windows, and UI Automation elements with their exact names |
| `act` | Preview and run a batch of steps under your policy |
| `preview_actions` · `execute_actions` | The same in two calls |
| `show_on_screen` | Draw markers on your screen for "show me how" |
| `user_input` | Read what you said or typed while it worked |

</details>

<details>
<summary><b>Troubleshooting</b></summary>

- **The orb doesn't hear me:** check that Edge has microphone permission and that the right mic is the Windows default. Switch the language from the right-click menu if it's listening for the other one.
- **"claude not found":** install Claude Code and sign in, then run `updraft doctor`.
- **"not signed in" for ChatGPT or Gemini:** run `codex login` or `agy login` once in a terminal and sign in with your account, then pick the brain again from the menu.
- **It paused by itself:** you touched the keyboard or mouse while it was acting. That's deliberate. Just ask again.
- **An app won't open by name:** say the name the Start menu shows for it, or ask *"what apps do I have with X"*.

</details>

## Development

```powershell
python -m pip install -e ".[dev]"
python -m pytest
```

Tests also run on GitHub Actions on Windows (Python 3.10 and 3.12) for every push and pull request.

There are 71 tests covering the approval gate, autopilot, safety rules, app resolution in Hebrew and English, instant commands, the live session protocol and the MCP server end to end.

---

## License

[MIT](LICENSE). The bundled fonts (Rubik, Heebo, Noto Sans Hebrew) are under the SIL Open Font License, and their license files are included next to them.

Updraft is an independent open-source project. It is not affiliated with, endorsed by or sponsored by Anthropic, OpenAI, Google or Microsoft. "Claude" and "Claude Code" are trademarks of Anthropic; "ChatGPT" and "Codex" of OpenAI; "Gemini" and "Antigravity" of Google. The floating-orb idea was inspired by [coucou](https://github.com/louis-cfm/coucou), and the instant-command idea by [freefall](https://github.com/walidboulanouar/freefall); no code was copied.
