"""The command registry: the core's commands and the ones the project's plugins add (docs/plugins.md).

A handler is imported only when its command runs, so `x help` and cheap commands do not pay for heavy ones.
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Callable

import xcore

HELP_COLUMN = 25


class Command:
    """One command.  `handler` is `callable(name, args) -> int`, or a module path (`"pkg.mod"`: its `main(name, args)`;
    `"pkg.mod:func"`: `func(name, args)`), imported when the command runs.  `meta` is free for the plugin."""

    def __init__(self, name: str, handler: Callable | str, *, usage: str = "", help: str = "", group: str = "Commands:",
                 aliases: tuple[str, ...] = (), **meta):
        self.name = name
        self.handler = handler
        self.usage = usage or name  # what follows `x ` in the help
        self.help = help  # the right column; a newline continues on the next line
        self.group = group
        self.aliases = tuple(aliases)
        self.meta = meta

    def resolve(self) -> Callable:
        if callable(self.handler):
            return self.handler
        module, _, func = self.handler.partition(":")
        return getattr(importlib.import_module(module), func or "main")


class Api:
    """What a plugin's `register(x)` receives."""

    def __init__(self, registry: Registry, project):
        self._registry = registry
        self.project = project  # xcore.project.Project: .root, .name, .prog, .config

    def command(self, name: str, handler: Callable | str, **kwargs) -> Command:
        """Add a command (same arguments as `Command`); a name already taken is an error."""
        command = Command(name, handler, **kwargs)
        self._registry.add(command)
        return command

    def before_run(self, hook: Callable) -> None:
        """`hook(command, args)` runs before every command's handler (Charmi: enter the memory-capped scope when
        `command.meta` asks for it).  It may replace the process (`os.execvp`) or return to let the handler run."""
        self._registry.hooks.append(hook)

    def language(self, language) -> None:
        """Add a language (xcore.lang.Language) to the table that outline, at, grep, sym, find, changed and map read:
        its declarations, definition keywords and signature printers."""
        from xcore import lang

        lang.register(language)

    def configure_q(self, runner=None, notes=None, failure_patterns=()) -> None:
        """Tune `x q` (xcore.q.configure): `runner(command) -> argv` says how a command line is run, `notes` maps an
        exit code to text for the status line, `failure_patterns` are regexes of failure lines in your tools' logs."""
        from xcore import q

        q.configure(runner, notes, tuple(failure_patterns))

    def add_path(self, path: str) -> None:
        """Put a directory of the project on `sys.path` (relative paths are from the project root)."""
        full = os.path.join(self.project.root, path)
        if full not in sys.path:
            sys.path.insert(0, full)


class Registry:
    def __init__(self):
        self.commands: list[Command] = []
        self.hooks: list[Callable] = []

    def add(self, command: Command) -> None:
        for name in (command.name, *command.aliases):
            if self.lookup(name):
                raise ValueError(f"x: command '{name}' is registered twice")
        self.commands.append(command)

    def lookup(self, name: str) -> Command | None:
        return next((c for c in self.commands if name == c.name or name in c.aliases), None)

    def help_text(self) -> str:
        prefix = f"  {xcore.PROG} "
        lines = [f"Usage: {xcore.PROG} <command> [args...]"]
        group = None
        for c in self.commands:
            if c.group != group:
                group = c.group
                lines += ["", group]
            pad = c.usage.ljust(HELP_COLUMN) if len(c.usage) < HELP_COLUMN else c.usage + "  "
            text = c.help.replace("\n", "\n" + " " * (len(prefix) + HELP_COLUMN))
            lines.append(f"{prefix}{pad}{text}")
        return "\n".join(lines) + "\n"


def load_plugins(registry: Registry, project) -> None:
    """Import every `.xcli/plugins/*.py` (and package) in name order and call its `register(x)`; `_NAME.py` are
    helper modules, imported only by a handler that needs them.  The plugin directory is put on `sys.path`, so plugin
    modules share the import namespace: give them distinct names."""
    folder = project.plugin_dir
    try:
        names = sorted(os.listdir(folder))
    except FileNotFoundError:
        return
    modules = [n[:-3] for n in names if n.endswith(".py") and not n.startswith("_")]
    modules += [n for n in names if os.path.isfile(os.path.join(folder, n, "__init__.py"))]
    if modules and folder not in sys.path:
        sys.path.insert(0, folder)
    api = Api(registry, project)
    for name in sorted(modules):
        plugin = importlib.import_module(name)
        if not callable(getattr(plugin, "register", None)):
            raise SystemExit(f"x: plugin {os.path.join(folder, name)} has no register(x) (name helper modules _NAME.py)")
        plugin.register(api)
