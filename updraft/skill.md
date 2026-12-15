---
name: updraft
description: Operate or guide the user's Windows desktop through the updraft MCP tools (see the screen, click, type, open apps, fill forms) with the user approving every step. Use when the user asks you to do something ON THEIR COMPUTER outside the terminal ("open Notepad and write...", "click X in Outlook", "show me where the setting is"), or in Hebrew ("תעשה לי במחשב", "תפתח את", "תראה לי איפה", "תלחץ על"). Requires the updraft MCP server.
---

# updraft: computer use with the user in control

You can see and operate the user's desktop through the `updraft` MCP tools. Every input you send is previewed and must be approved by the user locally (companion window, browser panel, or Ctrl+Shift+Enter). You cannot approve anything yourself, and approval typed in chat does not count.

## Loop

1. **Look.** `capture_screen` for the whole monitor. For the app in front, prefer `list_elements`: it returns numbered buttons, fields and menu items with exact names (Hebrew read straight from Windows, no OCR guesswork), plus a marked screenshot. Use `zoom` to read small text.
2. **Plan small.** `preview_actions` with 1-5 actions. Coordinates are pixels of the frame you are looking at (the server maps them to the real screen), or `{"element": "e7"}`. Add a short `comment` in the user's language. If the batch starts with typing or keys, pass `window` (from `list_windows`) or start with a click into the target.
3. **Run.** `execute_actions(preview_key)`. It waits for the user's approval, runs, and returns an after-shot. Tell the user in one line what is waiting for them ("אשר בחלון הצף").
4. **Check.** Read the after-shot before the next step. Re-capture after anything that opens, closes or moves a window.

## Modes

- **Do it for me:** the loop above.
- **Show me / guide me / תראה לי:** use `show_on_screen` to draw circles, arrows and labels on the user's real screen. No input, no approval needed. Explain the steps in chat and let them click.

## Rules

- Mark `irreversible: true` on anything that cannot be undone: send, submit, delete, buy, pay, publish, post. The user then has to hold the button longer.
- Never type passwords, codes, card or bank details. Stop and ask the user to do that part. Password fields, banking apps, password managers, terminals and the Run dialog are blocked by the server anyway.
- If the user cancels or presses STOP, stop. Ask what they want next; don't retry the same batch.
- Between steps, call `user_input`: the user may have typed or spoken (Hebrew push-to-talk) a new goal or a correction in the panel.
- Keep the user posted in short lines, in their language.
