"""./x wait: the core `x wait` (tools/xcore/wait.py: a file has a line, a process has exited; inotify and pidfds, no
polling) plus Charmi's `--master-ci [SHA]`: wake when master-ci has a verdict on a commit; exit 0 GREEN, 1 RED.

Run it in the background (the Bash tool's run_in_background) or under the Monitor tool: a foreground wait holds the
turn, and a Claude Code hook refuses it.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

from trunk import ORIGIN_TRUNK
from xcli.common import ROOT, dispatch
from xcore import wait as core
from xcore.wait import FileCondition, PidCondition, Watcher, wait_for  # noqa: F401  (the tests use them from here)

MASTER_CI = os.path.expanduser("~/.cache/charmi-tmp/master-ci/latest")


def master_ci_sha(text: str | None) -> str:
    if text:
        return text
    done = subprocess.run(["git", "-C", ROOT, "rev-parse", ORIGIN_TRUNK], capture_output=True, text=True, check=False)
    sha = done.stdout.strip()
    if not sha:
        sys.exit(f"x wait: cannot read {ORIGIN_TRUNK}; pass the commit: ./x wait --master-ci SHA")
    return sha


class MasterCi(core.Extension):
    """`--master-ci [SHA]`: the verdict file's line starts with the full commit id:
    `<sha> GREEN|RED <stages> [culprit <sha>]|INFRA <stages>` (T1, tools/master_ci.sh)."""
    usage = "--master-ci [SHA]"

    def __init__(self):
        self.verdict: FileCondition | None = None

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--master-ci", nargs="?", const="", metavar="SHA",
                            help=f"wait for master-ci's verdict on SHA (default: {ORIGIN_TRUNK}); exit 0 GREEN, 1 RED, 2 INFRA (out of time)")

    def conditions(self, args: argparse.Namespace) -> list:
        if args.master_ci is None:
            return []
        verdict_of = master_ci_sha(args.master_ci)
        if len(verdict_of) < 7:
            sys.exit("x wait: --master-ci needs at least 7 characters of the commit")
        self.verdict = FileCondition(MASTER_CI, re.compile("^" + re.escape(verdict_of)))
        return [self.verdict]

    def exit_code(self, args: argparse.Namespace, met: list) -> int | None:
        if self.verdict is None:
            return None
        found = self.verdict.found
        return 0 if " GREEN" in found else 2 if " INFRA" in found else 1


def add_wait(sub) -> None:
    core.add_wait(sub, (MasterCi(),))


ADDERS = {"wait": add_wait}


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS)
