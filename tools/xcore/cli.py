"""Argument parsing shared by the commands: one parser per command, errors on one line with the command's flags."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable

import xcore


def flag_list(parser: argparse.ArgumentParser) -> str:
    """One line naming every flag of `parser` (hidden habit flags left out)."""
    names = []
    for action in parser._actions:
        if action.option_strings and action.help != argparse.SUPPRESS and action.dest != "help":
            names.append("/".join(action.option_strings) + (f" {action.metavar or action.dest.upper()}" if action.nargs != 0 else ""))
    return ", ".join(names)


class OneLineErrorParser(argparse.ArgumentParser):
    """A bad flag is one line ending with the flags the command takes, not argparse's usage block."""
    flag_list = ""

    def error(self, message: str):
        flags = f"; flags: {self.flag_list}" if self.flag_list else ""
        self.exit(2, f"{xcore.PROG}: {message}{flags}\n")


def dispatch(cmd: str, argv: list[str], adders: dict[str, Callable], validate: Callable | None = None) -> int:
    """Parse `argv` with only `cmd`'s parser (built by `adders[cmd](subparsers)`) and run its handler."""
    p = OneLineErrorParser(prog=xcore.PROG)
    sub = p.add_subparsers(dest="cmd", required=True)
    adders[cmd](sub)
    p.flag_list = flag_list(sub.choices[cmd])
    args = p.parse_args([cmd, *argv])
    if validate:
        validate(p, args)
    return args.run(args)


def exec_or_report(argv: list[str]) -> int:
    """Replace this process with `argv` (found on PATH); a program that is missing or not executable is an exit status
    (127, 126) with a message, as in sh, not a traceback.  Returns only on failure."""
    try:
        os.execvp(argv[0], argv)
    except FileNotFoundError:
        print(f"x: {argv[0]}: not found", file=sys.stderr)
        return 127
    except PermissionError:
        print(f"x: {argv[0]}: permission denied", file=sys.stderr)
        return 126
