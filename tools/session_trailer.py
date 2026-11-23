"""The `Claude-Session:` commit-trailer rule: no Charmi commit carries one (user rule, 2026-11-23).

`./x queue add` and `./x preflight` call `offending_commits(root, base)`; the w23 history rewrite strips the trailer
from old commits (`strip_trailer`).  Standard library only.
"""

from __future__ import annotations

import re
import subprocess

TRAILER_RE = re.compile(r"^Claude-Session:.*(?:\n|$)", re.MULTILINE | re.IGNORECASE)
FIX_HINT = ("remove the trailer from your own commits (`git rebase -r origin/<trunk> --exec "
            "'git log -1 --format=%B | grep -v ^Claude-Session: | git commit --amend -q -F -'`) and push -f; "
            "commit without a Claude-Session trailer")


def strip_trailer(message: str) -> str:
    """The message without its `Claude-Session:` lines (blank lines left at the end are trimmed)."""
    return TRAILER_RE.sub("", message).rstrip("\n") + "\n"


def offending_commits(root: str, base: str, tip: str = "HEAD") -> list[str]:
    """Short shas of the commits in base..tip whose message has a `Claude-Session:` trailer line."""
    out = subprocess.run(["git", "log", "--format=%H%x00%B%x01", f"{base}..{tip}"], cwd=root,
                         capture_output=True, text=True).stdout
    found = []
    for record in out.split("\x01"):
        sha, _, body = record.strip("\n").partition("\x00")
        if sha and TRAILER_RE.search(body):
            found.append(sha[:9])
    return found


def refusal(shas: list[str]) -> str:
    return f"{len(shas)} commit(s) carry a Claude-Session trailer ({' '.join(shas[:5])}): {FIX_HINT}"
