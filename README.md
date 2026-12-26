# Agent status on the Corne's OLEDs

Shows what Claude Code (and later Codex) is doing on the keyboard.

| State | Meaning | Left display | Right display |
|---|---|---|---|
| IDLE | No activity | `IDLE` | Pet sleeps |
| WORKING | An agent is running | `WORKING`, moving dots | Pet types |
| WAITING | An agent needs you | `WAITING`, blinking | Pet hops and waves |
| DONE | The last agent finished | `DONE` | Pet is happy |

The left display also shows the number of sessions and the current layer.
With several sessions, WAITING wins over WORKING, WORKING over DONE.

- DONE becomes IDLE after 5 minutes. Sessions without any event are dropped after 60 minutes.
- Both displays switch off after 60 seconds in IDLE or DONE. Any key wakes them.

## How it works

    Claude Code hook -> agent_status.py -> USB raw HID -> left half -> cable -> right half

There is no background service. Only state codes and counts reach the keyboard. The state files contain hashed
session IDs, states, client names and timestamps, and are deleted on reboot.

The paths below assume that this folder and `vial-qmk` are next to each other. `../backups/` and `../key-layouts/`
exist only on my PC.

| Part | Location |
|---|---|
| Script and tests | this folder |
| Firmware | `../vial-qmk/keyboards/crkbd/keymaps/sven/` (`agent_status.c`, `agent_pet.c`), branch `sven-corne` of [my vial-qmk fork](https://github.com/s-peters06/vial-qmk/tree/sven-corne) |
| Hooks | `~/.claude/settings.json`; the template is `claude-hooks.json` |
| Old firmware and layouts | `../backups/`, `../key-layouts/` |

## Commands

Run them with `.venv/bin/python agent_status.py ...`

| Command | Purpose |
|---|---|
| `test` | Show all states and check the keyboard's replies |
| `list` | Show the matching HID interface |
| `send working` | Show one state (`idle`, `working`, `waiting`, `done`) |
| `pause` / `resume` | Stop and restart sending |

The status works while the Vial app is open. If Vial ever behaves oddly, use `pause` while you work in it.

Unit tests, no keyboard needed: `.venv/bin/python -m unittest`

## Build the firmware

    cd ../vial-qmk
    source .venv/bin/activate
    qmk compile -c -j 8 -kb crkbd/rev1 -km sven -e CONVERT_TO=sparkfun_pm2040

The result is `crkbd_rev1_sven_sparkfun_pm2040.uf2` in the `vial-qmk` folder.

## Flash

**Never plug or unplug the cable between the halves while USB is connected.**

Every new build resets the Vial layout, so export it first.

1. Export the layout from Vial to a `.vil` file, and copy the current `.uf2` to `../backups/` before building.
2. Plug USB into the **right** half, press reset twice within half a second, copy the `.uf2` to the `RPI-RP2` drive.
3. Move USB to the **left** half and do the same with the same file.
4. Keep USB in the left half. Load the `.vil` file in Vial.

Both halves always need the same build.

## Install the script and hooks

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    .venv/bin/python agent_status.py test

Do not install the `hid` package in this environment. It uses the same module name as `hidapi`.
`/etc/udev/rules.d/50-qmk.rules` gives access to the keyboard.

Then back up `~/.claude/settings.json` and add the `hooks` section from `claude-hooks.json`. Replace
`/path/to/agent-status` with the absolute path of this folder, and change it again if the folder moves. After a system upgrade to a newer Python, delete `.venv` and create it again.

## Uninstall

1. Remove the entries that call `agent_status.py` from `hooks` in `~/.claude/settings.json`.
2. Delete this folder.
3. Optional: flash `../backups/crkbd_sven_working_2026-12-25.uf2` to both halves to get the old displays back,
   then load your `.vil` file.

## Known limits

- Claude Code sends no event when you approve a request. The display stays on WAITING until the approved command
  has finished.
- If the keyboard is reconnected, it shows IDLE until the next event.
