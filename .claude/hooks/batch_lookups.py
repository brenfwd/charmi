#!/usr/bin/env python3
"""Claude Code PostToolUse hook (Bash): one line of advice after several lookups in a row.  It never blocks.

Every turn re-reads the whole conversation, and lookups come in runs: measured on lane agents on 2026-11-14,
48% of tool calls were read-only lookups and 31% of ALL calls were the second-or-later lookup of a consecutive
run (79 runs of eight or more).  After the FIRST_NUDGE-th read-only call in a row the agent is told to put what it
still needs into one call; after the SECOND_NUDGE-th, to hand the exploration to a cheap search agent or to write
down the question.  At most those two notes per run; any call that changes or runs something ends the run.

A run belongs to one agent in one worktree: the key is the session and the directory the command starts in (its
leading `cd DIR`, else the session's directory), since lanes of one session each work in their own worktree.

$CHARMI_LOOKUP_NUDGE = on (default) | off.  Each note is appended to ~/.local/state/charmi-lookup-nudge.log.
Reads the hook payload on stdin, prints the hook output as JSON.  Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time

STATE_DIR = os.path.expanduser("~/.cache/charmi-hooks/lookups")
LOG = os.path.expanduser("~/.local/state/charmi-lookup-nudge.log")
FIRST_NUDGE = 3
SECOND_NUDGE = 8
RUN_GAP_SECONDS = 600
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n[ \t]*\2\b", re.DOTALL)
QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
LEADING_CD = re.compile(r"^\s*cd\s+(\"[^\"]+\"|'[^']+'|[^\s;&|]+)\s*(?:&&|;)")
# A call that changes or runs something: it is work, not a lookup, and ends a run of lookups.
ACTION = re.compile(
    r"\./x\s+(?:sub|py|q|test|check|dev|try|fmt|preflight|regen|run|build|rebase|decision|gate|land|queue|seed-step|"
    r"clean-wave)\b"
    r"|\bgit\s+(?:add|commit|push|merge|checkout|switch|rebase|stash|worktree|reset|restore|cherry-pick|tag|rm|mv)\b"
    r"|\b(?:python3?|uv|sed\s+(?:-E\s+)?-i|perl|rm|mkdir|cp|mv|touch|chmod|ln|tee|kill|curl|make|sh|bash)\b"
    r"|(?<![0-9&])>{1,2}\s*[^&\s]"
    r"|<<H\b")
FIRST_NOTE = (
    "{count} lookups in a row.  Every turn re-reads the whole conversation: list what you still need and put it in "
    "ONE call, e.g. `./x at a.charmi:120 b.charmi:88-140; ./x sym foo; ./x sig bar; ./x grep 'x|y' charmc/src/sema`.")
SECOND_NOTE = (
    "{count} lookups in a row.  If you are still mapping this area, hand it to a smallest-tier search agent "
    "(skill charmi-delegate) and ask for file:line conclusions; otherwise write down the one question you are "
    "answering and make the next call the last lookup before you edit.")


def is_lookup(command: str) -> bool:
    """Whether the command only reads: nothing in it edits, builds, tests, commits or writes a file."""
    code = QUOTED.sub("''", HEREDOC.sub("<<H", command))
    return bool(code.strip()) and not ACTION.search(code)


def run_key(payload: dict) -> str:
    command = (payload.get("tool_input") or {}).get("command") or ""
    m = LEADING_CD.match(command)
    where = os.path.expanduser(m.group(1).strip("'\"")) if m else (payload.get("cwd") or "")
    agent = payload.get("agent_id") or ""
    raw = f"{payload.get('session_id') or ''}|{agent}|{os.path.normpath(where) if where else ''}"
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


def advance(state: dict, lookup: bool, now: float) -> tuple[dict, str]:
    """The run's next state and the note to give now ("" for none)."""
    if not lookup or now - state.get("last", 0) > RUN_GAP_SECONDS:
        count = 1 if lookup else 0
    else:
        count = state.get("count", 0) + 1
    note = ""
    if count == FIRST_NUDGE:
        note = FIRST_NOTE.format(count=count)
    elif count == SECOND_NUDGE:
        note = SECOND_NOTE.format(count=count)
    return {"count": count, "last": now}, note


def load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def main(now: float | None = None) -> int:
    if os.environ.get("CHARMI_LOOKUP_NUDGE", "on") == "off":
        return 0
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    path = os.path.join(STATE_DIR, run_key(payload) + ".json")
    state, note = advance(load(path), is_lookup(command), time.time() if now is None else now)
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except OSError:
        return 0
    if not note:
        return 0
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            f.write(f"{stamp} NUDGE {state['count']} {os.path.basename(path)[:8]} | {command[:160]!r}\n")
    except OSError:
        pass
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": note}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
