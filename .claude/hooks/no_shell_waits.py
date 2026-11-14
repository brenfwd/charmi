#!/usr/bin/env python3
"""Claude Code PreToolUse hook (Bash): refuse waiting in the shell.

CLAUDE.md: "Never wait in the shell".  A wait loop (`until grep ...; do sleep 10; done`) or a long `sleep` holds a
whole turn, and the usual pattern is a run of them: of the 1,349 Bash calls with a sleep since 2026-11-08, 75% were
waits on a job (64% loops, 11% single sleeps of 30 s or more) and 678 came in runs of three or more, each one a
turn that re-read the whole conversation to learn "not yet".

Refused: a loop (`until` / `while` / `for`) that sleeps, and any `sleep` of WAIT_SECONDS or more.
Not refused: a shorter pause that lets a process settle (`kill $pid; sleep 1; ...`); a retry loop around `git push`
(CLAUDE.md asks for retries with backoff); a command the Bash tool runs in the background (`run_in_background`:
it holds no turn, and the agent is woken when it ends); text inside a heredoc (a script being written is not being
run); a
command carrying `# wait-ok: <reason>` (logged).  A loop inside `sh -c '...'` is a loop.  A Monitor call is let
through (see holds_the_turn): it is where a wait loop belongs.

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
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}

ADVICE = (
    "Waiting in the shell costs a full turn per look. Instead:\n"
    "  - a job you start: run it in the background (the Bash tool's run_in_background, e.g. with ./x q ...) and end "
    "your turn or do other work; you are woken when it exits, then read its log once;\n"
    "  - a condition you do not own (a log line, a gate verdict, a file): this same loop with the Bash tool's "
    "run_in_background set (you are woken when it ends), or the Monitor tool;\n"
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
    found = ""
    for loop in LOOP.finditer(code):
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
    """Whether this call makes the agent wait for the command.  A Bash call with run_in_background does not, and
    neither does a Monitor call: the harness sends Monitor through this same Bash hook (its refusals read
    "PreToolUse:Monitor hook error"), with the tool name "Bash" and Monitor's own input, which has `timeout_ms`
    where Bash has `timeout`."""
    return not (tool_input.get("run_in_background") or "timeout_ms" in tool_input or "persistent" in tool_input)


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
    if "sleep" not in command or not holds_the_turn(tool_input):
        return 0
    kind, found = verdict(command)
    if not kind:
        return 0
    if kind == "marker":
        log("ALLOWED-BY-MARKER", found, command)
        return 0
    message = f"Refused: this command waits in the shell ({found}). {ADVICE}"
    if mode == "warn":
        log("WARNED", found, command)
        out = {"hookEventName": "PreToolUse", "additionalContext": "Next time: " + message}
    else:
        log("DENIED", f"{found} [input keys: {','.join(sorted(tool_input))}]", command)
        out = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": message}
    print(json.dumps({"hookSpecificOutput": out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
