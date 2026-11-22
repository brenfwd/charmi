"""The core commands: the ones that need nothing from a project (docs/design.md "Core and plugins")."""

from __future__ import annotations

import os

import xcore

CORE = "Core (any directory):"


def add_core(registry, project) -> None:
    """Register the core commands the project wants (`[core] commands`; default all) that no plugin defined."""
    from xcore.registry import Command

    prog = xcore.PROG
    commands = (
        Command("sub", "xcore.edit", usage="sub [-a] FILE OLD NEW [...]", group=CORE,
                help="Checked literal replace: each OLD must occur once (-a: all); all pairs match or nothing is written;\n"
                     "`<<<<<<<`/`=======`/`>>>>>>>` blocks on stdin; `-f FILE` repeats for several files"),
        Command("wait", "xcore.wait", usage="wait FILE... [-k REGEX] | --pid PID", group=CORE,
                help="Wake when a file has a matching line or a process has exited\n"
                     "(inotify and pidfd, no polling; exit 124 on a timeout); run it in the background"),
        Command("project", main_project, usage="project", group=CORE,
                help=f"The project {prog} found (nearest .xcli/ above the working directory), its config and plugins"),
    )
    names = [c.name for c in commands]
    wanted = project.core_commands(names) if project else names
    for c in commands:
        if c.name in wanted and not registry.lookup(c.name):
            registry.add(c)


def main_project(cmd: str, argv: list[str]) -> int:
    from xcore import project as projects

    found = xcore.PROJECT
    if found is None:
        print(f"no project: no {projects.MARKER}/ directory at or above {os.getcwd()}; only the core commands")
        return 0
    print(f"project {found.name} at {found.root} (prog {found.prog})")
    try:
        plugins = sorted(n for n in os.listdir(found.plugin_dir) if not n.startswith(("_", ".")))
    except FileNotFoundError:
        plugins = []
    print("plugins: " + (", ".join(plugins) or "none"))
    return 0
