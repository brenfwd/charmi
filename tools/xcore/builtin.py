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
        *navigation_commands(),
        Command("project", main_project, usage="project", group=CORE,
                help=f"The project {prog} found (nearest .xcli/ above the working directory), its config and plugins"),
    )
    names = [c.name for c in commands]
    wanted = project.core_commands(names) if project else names
    for c in commands:
        if c.name in wanted and not registry.lookup(c.name):
            registry.add(c)


NAV = "Navigation (small output, any language of the language table):"


def navigation_commands() -> list:
    """outline, at, map, grep, find, uses, sym, changed, doc and q: generic over the language table (xcore.lang)."""
    from xcore.registry import Command

    def nav(name, usage, help, module="xcore.nav"):
        return Command(name, module, usage=usage, help=help, group=NAV)

    return [
        nav("map", "map [DIR] [-k PAT]", "Files of DIR: line counts and header summaries"),
        nav("outline", "outline FILE [A-B] [-k PAT] [--rev REF]",
            "Declarations (or Markdown headings) of a file with line ranges; A-B: only those in those lines"),
        nav("at", "at FILE[@REV]:LINE|FILE[@REV]:A-B [...] [--rev REF]",
            "The declaration holding each line (whole if <= 80 lines, else signature + 25 lines around it);\n"
            "A-B: those lines (max 200, then the outline of the rest); @REV: the file as of that commit"),
        nav("sym", "sym NAME [paths...] [--sigs]",
            "Where NAME is defined; prints the body when there is one definition (--sigs: and what it calls)"),
        nav("uses", "uses NAME [paths...]", "Every use of NAME, each with the declaration it is in"),
        nav("grep", "grep [-i] [-F] [-w] [-l|-c] [-m N] [-k PAT] [--rev REF] [--at [N]] REGEX|-e RE [-e RE...] [paths...]",
            "Regex search grouped by file, each hit with its declaration, capped at ~60 hits; -l/-c list files;\n"
            "-k keeps hits whose line or declaration matches PAT; --at [N]: then the first N declarations hit;\n"
            "-e repeated: one block per pattern; --rev REF: another branch or commit"),
        nav("find", "find NAME [NAME...] [paths...]",
            "Per name in one call: definition range + signature/doc + uses grouped by declaration (max 20)"),
        nav("changed", "changed [BASE] [paths] [--diff [-k PAT]]",
            "Files changed since BASE (default: merge-base with the base ref): +/- and declarations;\n"
            "--diff: the diff grouped by declaration"),
        nav("doc", "doc NAME [heading... | -k REGEX]",
            "One section of DOCDIR/NAME.md; no heading lists them", module="xcore.docs"),
        nav("q", "q [-t SECS] <cmd...>",
            "Run a command with output in a log (build/q/*.log); print only exit status, failure lines and the tail",
            module="xcore.q"),
    ]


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
