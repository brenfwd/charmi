"""Charmi's commands for the `x` core: every entry of tools/xcli/registry.py (build, test, gate, queue, navigation of
Charmi sources, ...) with the core's navigation handlers (xcore.nav, xcore.docs, xcore.q), Charmi's language and
`q` settings, and the charmi.slice memory cap (CLAUDE.md "Memory safety") entered before each command whose
entry has `needs_slice`."""


def register(x):
    x.add_path("tools")  # the `xcli` package: Charmi's command modules
    from xcli.charmi_lang import CHARMI
    from xcli.charmi_setup import FAILURE_PATTERNS, KILLED, SLICE_NOTE, q_runner
    from xcli.registry import COMMANDS

    for c in COMMANDS:
        x.command(c.name, c.module if "." in c.module else "xcli." + c.module, usage=c.usage, help=c.help, group=c.group, aliases=c.aliases,
                  needs_slice=c.needs_slice)
    x.language(CHARMI)
    x.configure_q(q_runner, {KILLED: SLICE_NOTE}, FAILURE_PATTERNS)
    x.before_run(enter_slice)
    x.before_run(install_merge_drivers)


def install_merge_drivers(command, args):
    """Register the git merge drivers of the shared files (tools/coord/merge_drivers.py) once per clone."""
    import os
    import sys

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools", "coord"))
    import merge_drivers

    merge_drivers.install()


def enter_slice(command, args):
    """Re-exec `./x COMMAND ARGS` inside charmi.slice (8G) first; `./x run` without a command is a usage error first."""
    if command.meta.get("needs_slice") and not (command.name == "run" and args in ([], ["--"])):
        from xcli import scope

        scope.enter(command.name, args)
