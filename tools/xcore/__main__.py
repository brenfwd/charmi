"""`x`: find the project, load its plugins, run one command.  `python3 -I xcore/__main__.py` works without an
install (a project's wrapper script, such as Charmi's `./x`, runs a pinned copy that way)."""

from __future__ import annotations

import os
import sys

if __package__ in (None, ""):  # run as a script: import the package from its parent, not its modules as top-level
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import xcore  # noqa: E402
from xcore import project as projects  # noqa: E402
from xcore.registry import Registry, load_plugins  # noqa: E402


def build(start: str | None = None) -> Registry:
    """The registry of the project at `start` (or `$XCLI_PROJECT`, or the working directory): plugins, then core."""
    from xcore.builtin import add_core

    project = projects.load(start)
    xcore.PROJECT = project
    if project is not None:
        xcore.PROG = project.prog
    registry = Registry()
    if project is not None:
        load_plugins(registry, project)
    add_core(registry, project)
    return registry


def main(argv: list[str], registry: Registry | None = None) -> int:
    registry = registry or build()
    cmd = argv[0] if argv else "help"
    args = argv[1:]
    if cmd in ("help", "-h", "--help"):
        sys.stdout.write(registry.help_text())
        return 0
    if cmd == "--version":
        print(f"xcli {xcore.__version__}")
        return 0
    entry = registry.lookup(cmd)
    if entry is None:
        print(f"x: unknown subcommand '{cmd}' (run '{xcore.PROG} help' for usage)", file=sys.stderr)
        return 2
    for hook in registry.hooks:
        hook(entry, args)
    return entry.resolve()(entry.name, args)


def run() -> None:
    """The console-script entry point (`x` on PATH)."""
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)


if __name__ == "__main__":
    run()
