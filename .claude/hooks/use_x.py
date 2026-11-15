#!/usr/bin/env python3
"""Claude Code hook (Bash, PreToolUse and PostToolUse): raw shell where `./x` does the job.

PreToolUse refuses the one raw command that cannot work: a hand-run `charmc test` on a charmc source file fails to
link LLVM, and lanes concluded "cannot link" from it (2026-11-14); `./x q test charmc/src/X.charmi` links it.

PostToolUse gives advice, never a refusal, with the exact replacement where it can be built, for the habits the
transcript reviews kept finding after the `./x` tools existed:

  sed -n 'A,Bp' FILE on a repository file     -> ./x at FILE:A-B
  grep -rn / grep -n / git grep -n on sources -> ./x grep (or ./x find NAME)
  cat / head / tail of docs and checklists    -> ./x doc, ./x todo
  a hand-run compiler or systemd-run wrapper  -> ./x try, ./x check, ./x q test

Each kind is mentioned at most once per QUIET_CALLS Bash calls of an agent (the key is the session and the
directory the command starts in), so a lane is told once and not nagged.  Files outside the repository, ignored
files, logs and pipes are left alone.

$CHARMI_USE_X_HOOK = on (default) | off.  `# x-ok: <reason>` lets a refused command through (logged).
Notes and refusals are appended to ~/.local/state/charmi-use-x.log.  Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time

STATE_DIR = os.path.expanduser("~/.cache/charmi-hooks/use-x")
LOG = os.path.expanduser("~/.local/state/charmi-use-x.log")
QUIET_CALLS = 12
MARKER = re.compile(r"#\s*x-ok:\s*(\S.*)")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n[ \t]*\2\b", re.DOTALL)
QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
LEADING_CD = re.compile(r"^\s*cd\s+(\"[^\"]+\"|'[^']+'|[^\s;&|]+)\s*(?:&&|;)")
COMPILER = r"(?:\S*/)?(?:charmc|charmi)\b|\"?\$\{?(?:CC|C|CHARMC|STAGE1|cc)\}?\"?"
HAND_TEST = re.compile(rf"(?:^|[;&|(]|\s)(?:{COMPILER})\s+test\s+(?P<file>\S*charmc/src/\S+\.charmi)")
HAND_COMPILER = re.compile(
    rf"systemd-run\b[^\n;|]*--\s+\S*(?:charmc|charmi)\b|(?:^|[;&|(]|\s)(?:{COMPILER})\s+(?:run|check|build)\s+\S")
SED_RANGE = re.compile(r"\bsed\s+-n\s+['\"]?(?P<a>\d+),(?P<b>\d+)p['\"]?\s+(?P<file>[^\s;&|]+)")
GREP = re.compile(r"(?:^|[;&(]|&&|\|\|)\s*(?:git\s+grep|grep|rg)\s+(?P<rest>[^|;&\n]*)")
GREP_ON_PIPE = re.compile(r"\|\s*(?:git\s+grep|grep|rg)\b")
READ_DOC = re.compile(r"(?:^|[;&|(]|\s)(?:cat|head|tail)\s+(?:-\S+\s+)*(?P<file>\S*(?:docs/[\w./-]+\.md|CLAUDE\.md))")
SOURCE_DIRS = re.compile(r"(?:^|\s|/)(?:charmc|std|tests|tools|examples|docs)(?:/|\s|$)")


def git_ok(directory: str, *argv: str) -> bool:
    try:
        return subprocess.run(["git", "-C", directory, *argv], capture_output=True, timeout=5,
                              check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def base_directory(command: str, cwd: str) -> str:
    m = LEADING_CD.match(command)
    if not m:
        return cwd
    target = os.path.expanduser(m.group(1).strip("'\""))
    return target if os.path.isabs(target) else os.path.join(cwd, target)


def tracked(word: str, base: str) -> str:
    """The path as the agent wrote it when it names a tracked file of a repository, else ""."""
    word = word.strip("'\"")
    if not word or re.search(r"[$`*?\[\]{}]", word):
        return ""
    path = os.path.expanduser(word)
    path = os.path.normpath(path if os.path.isabs(path) else os.path.join(base, path))
    if not os.path.isfile(path):
        return ""
    return word if git_ok(os.path.dirname(path), "ls-files", "--error-unmatch", "--", path) else ""


def refusal(command: str) -> str:
    """Why this command is refused before it runs ("" when it is not)."""
    code = HEREDOC.sub("<<H", command)
    if "./x" in code.split("test")[0][-12:]:
        return ""
    m = HAND_TEST.search(code)
    if not m or re.search(r"\./x\s+(?:q\s+)?(?:-t\s+\d+\s+)?test\b", code[: m.end()]):
        return ""
    file = m.group("file").strip("'\"")
    file = file[file.index("charmc/src/"):]
    return (f"A hand-run `charmc test {file}` cannot link LLVM; this is not a build problem. Run "
            f"`./x q test {file}` (it links for you). Other files' test blocks: `./x q test std.NAME`.")


def advice(command: str, base: str) -> list[tuple[str, str]]:
    """(kind, one line of advice) for each raw habit in a command that has already run."""
    code = HEREDOC.sub("<<H", command)
    found: list[tuple[str, str]] = []
    targets = []
    for m in SED_RANGE.finditer(code):
        file = tracked(m.group("file"), base)
        if file:
            targets.append(f"{file}:{m.group('a')}-{m.group('b')}")
    if targets:
        found.append(("sed -n", "`sed -n` paging: next time `./x at " + " ".join(targets[:4])
                      + "` (one call, capped, with the declarations named; `./x at FILE:LINE` for a whole "
                        "declaration)."))
    doc = READ_DOC.search(code)
    if doc and tracked(doc.group("file"), base):
        name = os.path.splitext(os.path.basename(doc.group("file")))[0]
        found.append(("cat doc", (f"Reading a doc whole: next time `./x doc {name} \"heading\"` (or `--items`; "
                                 "a checklist: `./x todo FILE -k LANE`).")))
    unquoted = QUOTED.sub("'q'", code)  # a `|` inside the pattern is not a pipe
    if not GREP_ON_PIPE.search(unquoted) or GREP.search(unquoted):
        for m in GREP.finditer(unquoted):
            rest = m.group("rest")
            if SOURCE_DIRS.search(rest) and not re.search(r"\.log\b|\.out\b|/tmp/|build/q", rest):
                found.append(("grep", ("Raw grep on the repository: next time `./x grep REGEX [paths] --at` (hits "
                                      "with their declaration and range; `-e A -e B` for several patterns), or "
                                      "`./x find NAME` for a name.")))
                break
    if HAND_COMPILER.search(code) and not HAND_TEST.search(code):
        found.append(("compiler", ("A hand-run compiler: next time `./x try [run|check|test] FILE` (or stdin), "
                                  "`./x check FILE.charmi`, `./x q check`; they add the memory cap, the stdlib "
                                  "path and a timeout.")))
    return found


def run_key(payload: dict, base: str) -> str:
    raw = f"{payload.get('session_id') or ''}|{payload.get('agent_id') or ''}|{os.path.normpath(base) if base else ''}"
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


def due(state: dict, kinds: list[str]) -> tuple[dict, list[str]]:
    """Count this call and pick the kinds not mentioned in the last QUIET_CALLS calls."""
    n = state.get("n", 0) + 1
    last = dict(state.get("last") or {})
    fresh = [k for k in kinds if n - last.get(k, -QUIET_CALLS) >= QUIET_CALLS]
    for k in fresh:
        last[k] = n
    return {"n": n, "last": last}, fresh


def log(kind: str, message: str, command: str) -> None:
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {kind} {message} | {command[:200]!r}\n")
    except OSError:
        pass


def main() -> int:
    if os.environ.get("CHARMI_USE_X_HOOK", "on") == "off":
        return 0
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    event = payload.get("hook_event_name") or "PreToolUse"
    if event == "PreToolUse":
        reason = refusal(command) if "test" in command else ""
        if not reason:
            return 0
        marker = MARKER.search(command)
        if marker:
            log("ALLOWED-BY-MARKER", marker.group(1).strip(), command)
            return 0
        log("DENIED", "hand-run charmc test", command)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
        return 0
    if not re.search(r"\bsed\b|\bgrep\b|\brg\b|\bcat\b|\bhead\b|\btail\b|charm|\$", command):
        return 0
    base = base_directory(command, payload.get("cwd") or os.getcwd())
    found = advice(command, base)
    path = os.path.join(STATE_DIR, run_key(payload, base) + ".json")
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    state, fresh = due(state if isinstance(state, dict) else {}, [k for k, _ in found])
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except OSError:
        return 0
    notes = [text for kind, text in found if kind in fresh]
    if not notes:
        return 0
    log("NOTE", ",".join(fresh), command)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": " ".join(notes)}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
