"""What Charmi tells the xcore core: its language (charmi_lang) and its `q` settings.  The `.xcli` plugin hands these to
the core's API (`x.language`, `x.configure_q`); `install()` does the same directly, for code that imports the command
modules without running `./x` (the unit tests)."""

from __future__ import annotations

import os

from xcli.charmi_lang import CHARMI

SLICE_NOTE = " (killed for memory: see ~/.local/state/charmi-rss-guard.log)"
KILLED = 137
# Log lines that are failures in Charmi's tools, besides the core's: `RED` verdicts, `x test` refusing a target
# (TestModuleError: runs nothing), formatter and golden mismatches.
FAILURE_PATTERNS = (r"\bRED\b", r"\bmismatch\b", "would reformat",
                    r"^x test: (?:no |not a |-k needs |\S+ is ambiguous)")


def q_runner(command: list[str]) -> list[str]:
    """`./x q CMD...`: the build and coordination subcommands run as they are, anything else through `./x run --`
    (the charmi.slice scope)."""
    from xcli.common import ROOT
    from xcli.registry import COMMANDS

    x_commands = {c.name for c in COMMANDS if c.module in ("build", "coord") and c.name != "run"}
    wrapper = os.path.join(ROOT, "x")
    return [wrapper, *command] if command[0] in x_commands else [wrapper, "run", "--", *command]


def install() -> None:
    from xcore import lang, q

    lang.register(CHARMI)
    q.configure(q_runner, {KILLED: SLICE_NOTE}, FAILURE_PATTERNS)
