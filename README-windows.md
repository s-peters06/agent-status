# Windows PC with Codex

Same keyboard, firmware and script as on Linux. Nothing here has been tested on Windows yet.
Codex details are from https://learn.chatgpt.com/docs/hooks.md (December 2026).

## Before you start: ask IT

Clear these points first if this is a managed PC:

- running a Python script that Codex starts automatically
- installing the Python package `hidapi` (version 0.16.0, from PyPI)
- using personal Codex hooks: an admin can block them (`allow_managed_hooks_only = true`) or switch all hooks off

What to tell them: the script receives the hook data from Codex, which includes prompts and commands. It uses only
the event name, tool name, session ID and a few status fields. It stores hashed IDs, states, client names and
timestamps in `%LOCALAPPDATA%\agent-status`, and sends only a state code and counts to the keyboard over USB.
It makes no network connections and should not need admin rights.

## Install

Use a folder without spaces in its path. The example uses `C:\Tools\agent-status`.

1. Copy `agent_status.py`, `test_agent_status.py`, `requirements.txt` and `codex-hooks.json` to that folder.
   Do not copy `.venv`; it only works on Linux.
2. In PowerShell:

       cd C:\Tools\agent-status
       py -3 -m venv .venv
       .venv\Scripts\python.exe -m pip install -r requirements.txt
       .venv\Scripts\python.exe -m unittest

3. Plug USB into the **left** half and run:

       .venv\Scripts\python.exe agent_status.py list
       .venv\Scripts\python.exe agent_status.py test

   `test` should print `ACK` five times while the displays go through the states.

## Add the hooks

1. If `%USERPROFILE%\.codex\hooks.json` does not exist, copy `codex-hooks.json` there and name it `hooks.json`.
   If it exists, back it up and merge the entries under `hooks`.
2. If you use another folder, change every `commandWindows` path. In JSON, each `\` is written as `\\`.
3. Trust the hooks. Codex skips new or changed hooks until you do:
   - CLI: `/hooks`
   - App: Settings > Hooks

   Repeat this after every change to `hooks.json`.

| Codex event | Display |
|---|---|
| `UserPromptSubmit`, `PostToolUse` | WORKING |
| `PermissionRequest` | WAITING |
| `SubagentStop` | clears only that subagent's own request |
| `Stop` | DONE |
| `Interrupt`, `SessionEnd` | session removed |

`Interrupt` and `SessionEnd` allow a timeout of at most 3 seconds.

## Check these on the first day

- Normal prompt: WORKING, then DONE
- Permission request: approve one, deny one. The Codex docs do not say what fires after a denial, so check that
  WAITING clears.
- Interrupt a running turn: IDLE
- Subagents, if you use them: Codex may not mark their events as coming from a subagent. If one is still running
  after the main turn ends, the display can stay on WORKING until the next turn ends or 60 minutes pass.
- Unplug USB: Codex should show no errors or delays
- Speed: `Measure-Command { '{}' | .venv\Scripts\python.exe agent_status.py hook --client codex }`
  measures only the Python start. On Linux a full call takes 35-100 ms; virus scanners can make it slower.

`SessionEnd` can come late: Codex may send it only after 30 minutes without activity. DONE still disappears after
5 minutes.

## Problems

| Problem | Try |
|---|---|
| Nothing happens | Check that the hooks are trusted, then run `agent_status.py test` |
| `keyboard not found` | USB must be in the left half; run `agent_status.py list` |
| `No module named 'hid'` | Install `requirements.txt` into this folder's `.venv` |
| Vial behaves oddly | Run `agent_status.py pause` first and `resume` afterwards |

## Uninstall

Remove the entries from `%USERPROFILE%\.codex\hooks.json`, then delete `C:\Tools\agent-status` and
`%LOCALAPPDATA%\agent-status`.
