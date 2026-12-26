#!/usr/bin/env python3
"""Shows the status of coding agents on the keyboard's OLED.

Only state codes and counts are stored or sent, never prompts, code, paths or
tool input. In hook mode nothing is printed and the exit code is always 0.
"""
import time

STARTED = time.time_ns()  # before the slower imports: this orders parallel hooks

import contextlib
import hashlib
import json
import os
import sys
import threading
from pathlib import Path

VENDOR_ID, PRODUCT_ID = 0x4653, 0x0001
USAGE_PAGE, USAGE = 0xFF60, 0x61

COMMAND, VERSION, ACK = 0x63, 1, 0xA5
REPORT_SIZE = 32
IDLE, WORKING, WAITING, DONE = range(4)
STATES = {"idle": IDLE, "working": WORKING, "waiting": WAITING, "done": DONE}
CLIENTS = {"claude": 0, "codex": 1}

SECOND = 1_000_000_000
SESSION_TIMEOUT = 60 * 60 * SECOND
DONE_TIMEOUT = 5 * 60 * SECOND
RESEND_AFTER = 10 * SECOND  # an unchanged status is not sent again before this
HOOK_DEADLINE = 1.0  # seconds, hard limit for one hook call
LOCK_TIMEOUT = 0.7

MAIN = "main"  # key of the main agent; subagents use their hashed agent_id

QUESTION_TOOLS = {"AskUserQuestion", "ExitPlanMode"}
WAITING_NOTIFICATIONS = {
    "permission_prompt",
    "agent_needs_input",
    "elicitation_dialog",
    "elicitation_url_dialog",
}


# --- Hook events -> actions ---------------------------------------------------


def has_running_subagent(payload):
    """Background shells such as dev servers do not count as work."""
    for task in payload.get("background_tasks") or []:
        if isinstance(task, dict) and "agent" in str(task.get("type", "")).lower():
            if task.get("status") in (None, "running", "pending"):
                return True
    return False


def action_for(payload):
    """Returns the action for a hook event, or None to ignore it.

    start    a turn begins
    active   an agent is running (its question, if any, was answered)
    waiting  an agent needs the user
    notify   like waiting, but only if the session is not waiting already
    done     the turn is finished
    end      interrupted or closed: forget the session
    """
    event = payload.get("hook_event_name")
    subagent = bool(payload.get("agent_id"))
    if event == "UserPromptSubmit":
        return "start"
    if event == "PermissionRequest":
        return "waiting"
    if event == "PreToolUse":
        return "waiting" if payload.get("tool_name") in QUESTION_TOOLS else None
    if event == "Notification":
        return "notify" if payload.get("notification_type") in WAITING_NOTIFICATIONS else None
    if event == "PostToolUseFailure" and payload.get("is_interrupt"):
        return None  # the Interrupt event handles this
    # PostToolBatch also fires after a denied call, PostToolUse does not.
    if event in ("PostToolUse", "PostToolUseFailure", "PostToolBatch", "ElicitationResult"):
        return "active"
    if event == "SubagentStop":
        return "active" if subagent else None  # only clears its own question
    if event in ("Stop", "StopFailure"):
        if subagent:
            return None
        return "active" if has_running_subagent(payload) else "done"
    if event in ("Interrupt", "SessionEnd"):
        return None if subagent else "end"
    return None


# --- Session state ------------------------------------------------------------


def apply(session, action, agent, now):
    """Returns the updated session, or the same object if the event is dropped.

    session: {"phase": working|done|ended, "since": ns, "agents": {key: [waiting, ns]}}
    """
    if session is None:
        session = {"phase": "new", "since": 0, "agents": {}}
    phase, agents = session["phase"], session["agents"]
    if now < session["since"]:
        return session

    if action in ("start", "done", "end"):
        phase = {"start": "working", "done": "done", "end": "ended"}[action]
        newer = {key: value for key, value in agents.items() if value[1] > now}
        return {**session, "phase": phase, "since": now, "agents": newer}

    if agent in agents and now < agents[agent][1]:
        return session
    if phase == "ended" or (phase == "done" and agent != MAIN):
        return session  # late events must not bring back a finished session
    if action == "notify" and is_waiting(session):
        return session
    agents = {**agents, agent: [action != "active", now]}
    return {**session, "phase": "working", "agents": agents}


def is_waiting(session):
    return session["phase"] == "working" and any(value[0] for value in session["agents"].values())


def last_event(session):
    return max([session["since"], *(value[1] for value in session["agents"].values())])


def is_expired(session, now):
    limit = DONE_TIMEOUT if session["phase"] == "done" else SESSION_TIMEOUT
    return now - last_event(session) >= limit


def summarize(sessions, now):
    """Returns (state, working count, waiting count)."""
    live = [s for s in sessions if s["phase"] != "ended" and not is_expired(s, now)]
    waiting = sum(is_waiting(s) for s in live)
    working = sum(s["phase"] == "working" for s in live) - waiting
    if waiting:
        state = WAITING
    elif working:
        state = WORKING
    else:
        state = DONE if live else IDLE
    return state, min(working, 255), min(waiting, 255)


# --- Files --------------------------------------------------------------------


def state_dir():
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        base = os.environ.get("XDG_RUNTIME_DIR") or Path.home() / ".cache"
    path = Path(base) / "agent-status"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def hashed(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@contextlib.contextmanager
def locked(directory, timeout=LOCK_TIMEOUT):
    """The operating system releases the lock if the process dies."""
    with open(directory / "lock", "a+b") as file:
        if os.name == "nt":
            import msvcrt

            def acquire():
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)

        else:
            import fcntl

            def acquire():
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)

        give_up = time.monotonic() + timeout
        while True:
            try:
                acquire()
                break
            except OSError:
                if time.monotonic() >= give_up:
                    raise TimeoutError("another call holds the lock") from None
                time.sleep(0.005)
        try:
            yield
        finally:
            if os.name == "nt":
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def load_sessions(directory, now):
    """Reads all sessions and deletes expired or broken files."""
    sessions = {}
    for path in directory.glob("*.json"):
        try:
            session = json.loads(path.read_text())
            keep = not is_expired(session, now)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            keep = False
        if keep:
            sessions[path.stem] = session
        else:
            path.unlink(missing_ok=True)
    return sessions


def save_session(directory, key, session):
    temporary = directory / f"{key}.tmp"
    temporary.write_text(json.dumps(session))
    os.replace(temporary, directory / f"{key}.json")


# --- Keyboard -----------------------------------------------------------------


def hid_module():
    if sys.platform == "linux":
        # hidapi's "hid" module may use libusb here, which would need other
        # permissions and take the interface away from the kernel.
        import hidraw

        return hidraw
    import hid

    return hid


def find_interfaces():
    return [
        info
        for info in hid_module().enumerate(VENDOR_ID, PRODUCT_ID)
        if info["usage_page"] == USAGE_PAGE and info["usage"] == USAGE
    ]


def build_report(state, working=0, waiting=0, client=0):
    data = bytes([COMMAND, VERSION, state, working, waiting, client])
    return data.ljust(REPORT_SIZE, b"\0")


@contextlib.contextmanager
def keyboard():
    interfaces = find_interfaces()
    if not interfaces:
        raise OSError("keyboard not found")
    device = hid_module().device()
    device.open_path(interfaces[0]["path"])
    try:
        yield device
    finally:
        device.close()


def write_report(device, report):
    if device.write(b"\0" + report) < 0:  # leading report ID
        raise OSError("write failed")


def wait_for_ack(device, report, timeout=0.5):
    """Skips replies meant for other programs, such as the Vial app."""
    end = time.monotonic() + timeout
    while (left := end - time.monotonic()) > 0:
        reply = bytes(device.read(REPORT_SIZE, max(1, int(left * 1000))))
        if reply == report[:-1] + bytes([ACK]):
            return True
    return False


def send(state, working=0, waiting=0, client=0):
    with keyboard() as device:
        write_report(device, build_report(state, working, waiting, client))


# --- Commands -----------------------------------------------------------------


def handle_event(payload, client, now, send=send):
    action = action_for(payload)
    session_id = payload.get("session_id")
    if action is None or not session_id:
        return
    agent = hashed(str(payload["agent_id"])) if payload.get("agent_id") else MAIN
    key = hashed(f"{client}:{session_id}")
    directory = state_dir()
    # Keep the lock while sending, so that reports arrive in the right order.
    with locked(directory):
        sessions = load_sessions(directory, now)
        session = apply(sessions.get(key), action, agent, now)
        session["client"] = client
        sessions[key] = session
        save_session(directory, key, session)
        if not (directory / "paused").exists():
            send_if_needed(directory, [*summarize(sessions.values(), now), CLIENTS[client]], now, send)


def send_if_needed(directory, values, now, send):
    """Opening the keyboard is the slow part, so skip it if nothing changed."""
    record = directory / "last-sent"
    try:
        sent_values, sent_at = json.loads(record.read_text())
        if sent_values == values and 0 <= now - sent_at < RESEND_AFTER:
            return
    except (OSError, ValueError, TypeError):
        pass
    record.unlink(missing_ok=True)  # stays away if sending fails
    send(*values)
    record.write_text(json.dumps([values, now]))


def forget_last_sent():
    (state_dir() / "last-sent").unlink(missing_ok=True)


def run_hook(arguments):
    # HID writes have no timeout of their own.
    watchdog = threading.Timer(HOOK_DEADLINE, os._exit, [0])
    watchdog.daemon = True
    watchdog.start()
    try:
        client = arguments[arguments.index("--client") + 1]
        if client in CLIENTS:
            handle_event(json.loads(sys.stdin.buffer.read()), client, STARTED)
    except BaseException:  # an agent must never notice a problem here
        pass
    os._exit(0)


def send_current():
    directory = state_dir()
    with locked(directory):
        now = time.time_ns()
        forget_last_sent()
        send(*summarize(load_sessions(directory, now).values(), now))


def run_test(seconds):
    steps = [
        ("WORKING, 1 working", WORKING, 1, 0),
        ("WORKING, 2 working", WORKING, 2, 0),
        ("WAITING, 2 working / 1 waiting", WAITING, 2, 1),
        ("DONE", DONE, 0, 0),
        ("IDLE", IDLE, 0, 0),
    ]
    failed = 0
    with keyboard() as device:
        for text, *values in steps:
            report = build_report(*values)
            write_report(device, report)
            ok = wait_for_ack(device, report)
            failed += not ok
            print(f"{'ACK   ' if ok else 'NO ACK'}  {text}", flush=True)
            time.sleep(seconds)
    send_current()
    return 1 if failed else 0


def main():
    if sys.argv[1:2] == ["hook"]:
        run_hook(sys.argv[2:])

    import argparse

    parser = argparse.ArgumentParser(description="Show agent status on the keyboard's OLED.")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("send", help="show a state (manual test)")
    command.add_argument("state", choices=STATES)
    command = commands.add_parser("hook", help="read a hook event from stdin")
    command.add_argument("--client", choices=CLIENTS, required=True)
    command = commands.add_parser("test", help="show all states and check the replies")
    command.add_argument("--seconds", type=float, default=4, help="time per state")
    commands.add_parser("list", help="show matching HID interfaces")
    commands.add_parser("pause", help="stop sending, e.g. while using the Vial app")
    commands.add_parser("resume", help="send again and show the current state")
    options = parser.parse_args()

    try:
        if options.command == "send":
            state = STATES[options.state]
            forget_last_sent()
            send(state, int(state == WORKING), int(state == WAITING))
        elif options.command == "test":
            return run_test(options.seconds)
        elif options.command == "list":
            print(f"HID module: {hid_module().__name__}")
            for info in find_interfaces():
                print(f"{info['path'].decode()}  {info['manufacturer_string']} {info['product_string']}")
        elif options.command == "pause":
            (state_dir() / "paused").touch()
        elif options.command == "resume":
            (state_dir() / "paused").unlink(missing_ok=True)
            send_current()
    except (OSError, ImportError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
