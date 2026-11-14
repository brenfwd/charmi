#!/usr/bin/env python3
"""Claude Code PreToolUse hook (Bash): refuse waiting in the shell.

CLAUDE.md: "Never wait in the shell".  A wait loop (`until grep ...; do sleep 10; done`) or a long `sleep` holds a
whole turn, and the usual pattern is a run of them: of the 1,349 Bash calls with a sleep since 2026-11-08, 75% were
waits on a job (64% loops, 11% single sleeps of 30 s or more) and 678 came in runs of three or more, each one a
turn that re-read the whole conversation to learn "not yet".

Refused: a loop (`until` / `while` / `for`) that sleeps, any `sleep` of WAIT_SECONDS or more, and a foreground
`./x wait` (the command that replaces such loops: it belongs in the background too).
Not refused: a shorter pause that lets a process settle (`kill $pid; sleep 1; ...`); a retry loop around `git push`
(CLAUDE.md asks for retries with backoff); a command the Bash tool runs in the background (`run_in_background`:
it holds no turn, and the agent is woken when it ends); text inside a heredoc (a script being written is not being
run); a
command carrying `# wait-ok: <reason>` (logged).  A loop inside `sh -c '...'` is a loop.  A Monitor call is let
through (see called_tool): it is where a wait loop belongs.

$CHARMI_SHELL_WAIT_HOOK = deny (default) | warn (allow, with the advice as context) | off.
Refusals, warnings and marker uses are appended to ~/.local/state/charmi-shell-wait-hook.log.
Reads the hook payload on stdin, prints the hook decision as JSON.  Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time

LOG = os.path.expanduser("~/.local/state/charmi-shell-wait-hook.log")
WAIT_SECONDS = 10
MARKER = re.compile(r"#\s*wait-ok:\s*(\S.*)")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n[ \t]*\2\b", re.DOTALL)
SHELL_DASH_C = re.compile(r"\b(?:ba|z|da)?sh\s+(?:-[a-z]+\s+)*-[a-z]*c\s+('[^']*'|\"(?:[^\"\\]|\\.)*\")")
QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
SLEEP = re.compile(r"(?:^|[;&|(){}]|\bdo\b|\bthen\b|\belse\b|\s)sleep\s+(?P<amount>[^\s;&|)]+)")
LOOP = re.compile(r"\b(?:until|while|for)\b(?P<head>.*?)\bdo\b(?P<body>.*?)\bdone\b", re.DOTALL)
X_WAIT = re.compile(r"(?:^|[;&|(]|\s)(?:\./|\S*/)x\s+wait\b")
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}

ADVICE = (
    "Waiting in the shell costs a full turn per look. Instead:\n"
    "  - a job you start: run it in the background (the Bash tool's run_in_background, e.g. with ./x q ...) and end "
    "your turn or do other work; you are woken when it exits, then read its log once;\n"
    "  - a condition you do not own (a log line, a gate verdict, a file, a process, master-ci): "
    "`./x wait FILE -k REGEX`, `./x wait --pid PID` or `./x wait --master-ci` with the Bash tool's "
    "run_in_background set (it watches, it does not poll; you are woken when it exits), or the Monitor tool;\n"
    "  - a process settling: a pause under 10 s is allowed.\n"
    "If none of these fits, add the comment `# wait-ok: <reason>` to the command (it is logged) and report the gap."
)


def seconds(amount: str) -> float | None:
    """The duration a `sleep` argument names, or None when it is not a literal (`$n`, `$((i*2))`)."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", amount.strip("'\""))
    return float(m.group(1)) * UNITS[m.group(2)] if m else None


def code_only(command: str) -> str:
    """The command without heredoc bodies and quoted strings: what the shell itself will run.  The script of a
    `sh -c '...'` is code too (`timeout 580 sh -c 'until ...; do sleep 5; done'`), so it is kept."""
    code = HEREDOC.sub("<<HEREDOC", command)
    scripts = [m.group(1)[1:-1] for m in SHELL_DASH_C.finditer(code)]
    return "\n".join([QUOTED.sub("''", code), *(QUOTED.sub("''", script) for script in scripts)])


def verdict(command: str) -> tuple[str, str]:
    """("deny" | "marker" | "", what was found)."""
    code = code_only(command)
    found = "./x wait in the foreground" if X_WAIT.search(code) else ""
    for loop in () if found else LOOP.finditer(code):
        if SLEEP.search(loop.group("body")) and not re.search(r"\bgit\s+push\b", loop.group("body")):
            found = "a loop that sleeps"
            break
    if not found:
        longest = max((seconds(m.group("amount")) or 0 for m in SLEEP.finditer(code)), default=0)
        if longest >= WAIT_SECONDS:
            found = f"sleep {longest:g} s"
    if not found:
        return "", ""
    marker = MARKER.search(command)
    if marker:
        return "marker", f"{found}: {marker.group(1).strip()}"
    return "deny", found


def holds_the_turn(tool_input: dict) -> bool:
    """Whether this call, as the payload describes it, makes the agent wait for the command: a Bash call with
    run_in_background does not.  (A Monitor call does not either, but the payload cannot show that: see
    called_tool.)"""
    return not (tool_input.get("run_in_background") or "timeout_ms" in tool_input or "persistent" in tool_input)


TRANSCRIPT_TAIL = 600_000
RECENT_SECONDS = 120
LOOKUP_ATTEMPTS = 25
LOOKUP_PAUSE = 0.1


def transcript_candidates(payload: dict) -> list[str]:
    """The session's transcript, then its subagents' transcripts written in the last two minutes: a subagent's
    call is recorded in its own file."""
    main = payload.get("transcript_path") or ""
    found = [main] if os.path.isfile(main) else []
    folder = os.path.join(os.path.splitext(main)[0], "subagents") if main else ""
    if os.path.isdir(folder):
        now = time.time()
        recent = [os.path.join(folder, n) for n in os.listdir(folder) if n.endswith(".jsonl")]
        found += sorted((f for f in recent if now - os.path.getmtime(f) < RECENT_SECONDS), key=os.path.getmtime,
                        reverse=True)
    return found


def called_tool(payload: dict, pause=None) -> str:
    """The tool the model actually called, read from the transcript by the call's id ("" when not found).

    The harness may run the hook a moment before it writes the call to the transcript (seen 2026-11-14: the first
    call of a message was not there yet, a later one was), so a call that is not found is looked for again, up to
    LOOKUP_ATTEMPTS times with LOOKUP_PAUSE seconds between; any call that is found, Bash included, ends the wait.
    """
    for attempt in range(LOOKUP_ATTEMPTS):
        if attempt:
            (pause or time.sleep)(LOOKUP_PAUSE)
        name = recorded_tool(payload)
        if name:
            return name
    return ""


def recorded_tool(payload: dict) -> str:
    """One look for the call in the transcripts: its tool name, or "" when it is not recorded (yet).

    The harness runs this Bash hook for the Monitor tool too and describes the call as Bash with only `command`
    and `description` (captured 2026-11-14), which is exactly a foreground Bash call.  The transcript already holds
    the model's own tool_use block when the hook runs, with the real name."""
    call_id = payload.get("tool_use_id") or ""
    if not call_id:
        return ""
    for path in transcript_candidates(payload):
        try:
            with open(path, "rb") as f:
                f.seek(max(0, os.path.getsize(path) - TRANSCRIPT_TAIL))
                tail = f.read().decode("utf-8", errors="replace")
        except OSError:
            continue
        for line in reversed(tail.split("\n")):
            if call_id not in line:
                continue
            try:
                content = (json.loads(line).get("message") or {}).get("content") or []
            except ValueError:
                continue
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id") == call_id:
                    return str(block.get("name") or "")
    return ""


def log(kind: str, message: str, command: str) -> None:
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {kind} {message} | {command[:300]!r}\n")
    except OSError:
        pass


def main() -> int:
    mode = os.environ.get("CHARMI_SHELL_WAIT_HOOK", "deny")
    if mode == "off":
        return 0
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command") or ""
    if ("sleep" not in command and not X_WAIT.search(command)) or not holds_the_turn(tool_input):
        return 0
    kind, found = verdict(command)
    if not kind:
        return 0
    if kind == "marker":
        log("ALLOWED-BY-MARKER", found, command)
        return 0
    tool = called_tool(payload)
    if tool == "Monitor":
        return 0
    message = f"Refused: this command waits in the shell ({found}). {ADVICE}"
    if mode == "warn":
        log("WARNED", f"{found} [tool in transcript: {tool or 'not found'}]", command)
        out = {"hookEventName": "PreToolUse", "additionalContext": "Next time: " + message}
    else:
        log("DENIED", f"{found} [tool in transcript: {tool or 'not found'}]", command)
        out = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": message}
    print(json.dumps({"hookSpecificOutput": out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
