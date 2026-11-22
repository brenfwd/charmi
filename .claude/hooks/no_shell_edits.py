#!/usr/bin/env python3
"""Claude Code PreToolUse hook (Bash): refuse unchecked shell edits of the repository's files.

`sed -i`, `perl -i` and `python3 - <<EOF ... open(p, "w")` (or a python script file no repository tracks, e.g. `python3 /tmp/split.py`) edit files with no check that the text was found: a miss
is silent.  Once `./x sub` and `./x py` exist in the worktree being edited, this hook rejects those forms for files
of that worktree and names the checked equivalent.  It does nothing for:

- a worktree whose `./x` has no `sub` (for sed/perl) or no `py` (for python): there is no replacement to point at;
- files outside a git worktree, ignored files (build/, scratch/) and paths it cannot resolve (shell variables);
- a command carrying the marker `# x-ok: <reason>` (logged), for the case where the tools cannot do the edit.

$CHARMI_SHELL_EDIT_HOOK = deny (default) | warn (allow, with the advice as context) | off.
Every refusal, warning and marker use is appended to ~/.local/state/charmi-shell-edit-hook.log.
Reads the hook payload on stdin, prints the hook decision as JSON.  Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hook_common  # noqa: E402

LOG = os.path.expanduser("~/.local/state/charmi-shell-edit-hook.log")
MARKER = re.compile(r"#\s*x-ok:\s*(\S.*)")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n[ \t]*\2\b", re.DOTALL)
SED_OR_PERL = re.compile(
    # a quoted script is one word even when it holds `;` (sed 's/a/b/; s/c/d/' FILE)
    r"(?:^|[;&|(]|\s)(?P<tool>sed|perl)\s+(?P<args>(?:'[^']*'|\"(?:[^\"\\]|\\.)*\"|\\[;&|]|[^;&|\n'\"])*)")
IN_PLACE = {"sed": re.compile(r"(?:^|\s)(?:-[A-Za-z]*i[A-Za-z]*\b|--in-place)"),
            "perl": re.compile(r"(?:^|\s)-[A-Za-z0-9]*i[A-Za-z0-9.]*\b")}
PYTHON_INLINE = re.compile(r"(?:^|[;&|(]|\s)(?:uv\s+run\s+)?python3?(?:\s+-[A-Za-z]+)*\s+-\s*<<-?\s*['\"]?(\w+)")
PYTHON_DASH_C = re.compile(r"(?:^|[;&|(]|\s)(?:uv\s+run\s+)?python3?(?:\s+-[A-Za-z]+)*\s+-c\s+(\"(?:[^\"\\]|\\.)*\"|'[^']*')",
                           re.DOTALL)
# `python3 FILE.py`, `uv run python FILE.py`, `uv run FILE.py`
PYTHON_SCRIPT_FILE = re.compile(
    r"(?:^|[;&|(]|\s)(?:uv\s+run\s+(?:--(?:group|with|project)[ =]\S+\s+|--?[\w-]+\s+)*(?:python3?\s+(?:-[A-Za-z]+\s+)*)?|python3?\s+(?:-[A-Za-z]+\s+)*)"
    r"(?P<script>[^\s;&|<>'\"-][^\s;&|<>'\"]*\.py)\b")
PY_WRITES = re.compile(r"open\([^)]*,\s*['\"][wa+]|\.write_text\(|\.write_bytes\(|\.write\(|shutil\.(?:copy|move)")
PY_WRITE_CALL = re.compile(r"open\(\s*(?P<arg>[^,)]+),\s*['\"][wa+]|(?:Path\()?(?P<recv>['\"][^'\"\n]+['\"]|\w+)\)?"
                           r"\.write_(?:text|bytes)\(")
STRING_LITERAL = re.compile(r"'([^'\n\\]{1,300})'|\"([^\"\n\\]{1,300})\"")
QUOTED_OR_WORD = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"|\S+")


git = hook_common.git
base_directory = hook_common.base_directory


def log(kind: str, message: str, command: str) -> None:
    hook_common.log(LOG, kind, message, command)


def worktree_of(path: str) -> str:
    """The git worktree that holds `path` ("" when none)."""
    directory = path if os.path.isdir(path) else os.path.dirname(path)
    while directory and not os.path.isdir(directory):
        directory = os.path.dirname(directory)
    code, top = git(directory or "/", "rev-parse", "--show-toplevel")
    return top if code == 0 else ""


def repo_file(path: str) -> str:
    """The worktree of `path` when it is a file the repository cares about: tracked, or present and not ignored."""
    if not os.path.isfile(path):
        return ""
    top = worktree_of(path)
    if not top:
        return ""
    if git(top, "ls-files", "--error-unmatch", "--", path)[0] == 0:
        return top
    return "" if git(top, "check-ignore", "-q", "--", path)[0] == 0 else top


def has_subcommand(top: str, name: str) -> bool:
    """Whether this worktree's ./x offers `name` (asked once per version of its dispatcher)."""
    script = os.path.join(top, "x")
    if not os.path.isfile(script):
        return False
    try:
        done = subprocess.run([script, "help"], capture_output=True, text=True, timeout=10, check=False,
                              env=dict(os.environ, CHARMI_X_NO_SLICE="1"))
    except (OSError, subprocess.TimeoutExpired):
        return False
    return re.search(rf"^\s*\./x {re.escape(name)}\b", done.stdout, re.MULTILINE) is not None


def resolve(word: str, base: str) -> str:
    """An absolute path for a shell word, or "" when it holds a variable, a glob or a substitution."""
    word = word.strip("'\"")
    if not word or re.search(r"[$`*?\[\]{}]", word):
        return ""
    word = os.path.expanduser(word)
    return os.path.normpath(word if os.path.isabs(word) else os.path.join(base, word))


def sed_perl_targets(command: str, base: str) -> list[tuple[str, str]]:
    """(tool, file) for each file an in-place sed or perl names."""
    found = []
    for m in SED_OR_PERL.finditer(HEREDOC.sub("<<HEREDOC", command)):
        tool, args = m.group("tool"), m.group("args")
        if not IN_PLACE[tool].search(args):
            continue
        words = QUOTED_OR_WORD.findall(args)
        for word in words:
            if word.startswith("-") or word.startswith(("'", '"')) and not os.path.exists(resolve(word, base)):
                continue
            path = resolve(word, base)
            if path and os.path.isfile(path):
                found.append((tool, path))
    return found


def untracked_script_bodies(command: str, base: str) -> list[tuple[str, str]]:
    """(path, text) of each python script file the command runs that no repository tracks (a /tmp helper, a
    scratch/ file): such a script can rewrite repository files as freely as an inline one."""
    found = []
    for m in PYTHON_SCRIPT_FILE.finditer(HEREDOC.sub("<<HEREDOC", command)):
        path = resolve(m.group("script"), base)
        if not path or not os.path.isfile(path):
            continue
        top = worktree_of(path)
        if top and git(top, "ls-files", "--error-unmatch", "--", path)[0] == 0:
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                found.append((path, f.read()))
        except OSError:
            continue
    return found


def command_file_words(command: str, base: str) -> list[str]:
    """The existing files the command's words name (a script given the file to rewrite as an argument)."""
    words = (resolve(w, base) for w in QUOTED_OR_WORD.findall(HEREDOC.sub("<<HEREDOC", command)))
    return [w for w in words if w and os.path.isfile(w)]


def python_targets(command: str, base: str) -> list[str]:
    """Files named by string literals in a python script that writes files: an inline one, or a script file no
    repository tracks (which also writes the files its command line names)."""
    bodies = [m.group(3) for m in HEREDOC.finditer(command)
              if PYTHON_INLINE.search(command[max(0, m.start() - 80):m.start() + len(m.group(0).split("\n")[0])])]
    bodies += [m.group(1)[1:-1] for m in PYTHON_DASH_C.finditer(command)]
    found = []
    for path, text in untracked_script_bodies(command, base):
        if PY_WRITES.search(text):
            found += [w for w in command_file_words(command, base) if w != path and w not in found]
            bodies.append(text)
    for body in bodies:
        if not PY_WRITES.search(body):
            continue
        # When every write names its file by a literal, only those files are written; a variable target could be
        # any path the script mentions.
        written = [(m.group("arg") or m.group("recv") or "").strip() for m in PY_WRITE_CALL.finditer(body)]
        literal_targets = [w.strip("'\"") for w in written if w[:1] in ("'", '"')]
        candidates = literal_targets if written and len(literal_targets) == len(written) else [
            a or b for a, b in STRING_LITERAL.findall(body)]
        for literal in candidates:
            if "/" not in literal and "." not in literal:
                continue
            path = resolve(literal, base)
            if path and os.path.isfile(path) and path not in found:
                found.append(path)
    return found


def verdict(command: str, cwd: str) -> tuple[str, str]:
    """("deny" | "marker" | "", message)."""
    base = base_directory(command, cwd)
    problems = []
    for tool, path in sed_perl_targets(command, base):
        top = repo_file(path)
        if top and has_subcommand(top, "sub"):
            problems.append((f"{tool} -i", path, top))
    for path in python_targets(command, base):
        top = repo_file(path)
        if top and has_subcommand(top, "py"):
            problems.append(("inline python", path, top))
    if not problems:
        return "", ""
    marker = MARKER.search(command)
    files = sorted({os.path.relpath(path, top) for _, path, top in problems})
    kinds = sorted({kind for kind, _, _ in problems})
    if marker:
        return "marker", f"{', '.join(kinds)} on {', '.join(files)}: {marker.group(1).strip()}"
    advice = []
    if any(kind != "inline python" for kind in kinds):
        advice.append("./x sub FILE 'old text' 'new text'   (literal, must match exactly once; -a for every "
                      "occurrence)")
    if any(has_subcommand(top, "py") for top in {top for _, _, top in problems}):
        advice.append("./x py <<'EOF'   with sub(p, old, new), resub(p, regex, repl), insert_after(p, anchor, text), "
                      "replace_decl(p, name, text), ...   (./x py --help lists them; nothing is written unless all "
                      "succeed)")
        advice.append("  a line range: replace_lines(p, start, end, text, expect='text on the first line')")
        advice.append("  checklist boxes: sub(p, '- [ ] 3.', '- [x] 3.') once per item")
    return "deny", (
        f"Unchecked shell edit ({', '.join(kinds)}) of {', '.join(files[:6])}"
        + (f" and {len(files) - 6} more" if len(files) > 6 else "")
        + ": a miss would be silent. Use a checked edit instead:\n  " + "\n  ".join(advice)
        + "\nThe rest of this command did not run; re-send it with the edit replaced. If the tools cannot express "
          "the edit, add the comment `# x-ok: <reason>` to the command (it is logged) and report the gap."
    )


def main() -> int:
    mode = os.environ.get("CHARMI_SHELL_EDIT_HOOK", "deny")
    if mode == "off":
        return 0
    payload = hook_common.read_payload(LOG)
    if payload is None:
        return 0
    if payload.get("tool_name") != "Bash":
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    if not re.search(r"\bsed\b|\bperl\b|\bpython3?\b|\.py\b", command):
        return 0
    kind, message = verdict(command, payload.get("cwd") or os.getcwd())
    if not kind:
        return 0
    if kind == "marker":
        log("ALLOWED-BY-MARKER", message, command)
        return 0
    if mode == "warn":
        log("WARNED", message, command)
        out = {"hookEventName": "PreToolUse", "additionalContext": "Next time: " + message}
    else:
        log("DENIED", message, command)
        out = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": message}
    print(json.dumps({"hookSpecificOutput": out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
