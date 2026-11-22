"""Finding the project (the nearest directory with a `.xcli/` in it) and reading `.xcli/config.toml`.

`config.toml` is read by a small parser for the subset xcli needs (tables, `key = "string" | true | false | integer
| ["string", ...]`, comments), so that every `x` call does not import `tomllib`; a file outside that subset is
handed to `tomllib`.
"""

from __future__ import annotations

import os
import re

MARKER = ".xcli"
CONFIG = "config.toml"
PLUGINS = "plugins"
PROJECT_ENV = "XCLI_PROJECT"  # set by a project's own wrapper script (Charmi's `./x`): the root, without a walk

_TABLE = re.compile(r"^\[([A-Za-z0-9_.-]+)\]$")
_PAIR = re.compile(r"^([A-Za-z0-9_-]+)\s*=\s*(.+)$")
_STRING = re.compile(r'^"((?:[^"\\]|\\.)*)"$')


class Project:
    """A project root, its configuration (`name`, `prog`, `[core]`...) and its plugin directory."""

    def __init__(self, root: str, config: dict):
        self.root = root
        self.config = config
        self.name = str(config.get("name") or os.path.basename(root))
        self.prog = str(config.get("prog") or "x")

    @property
    def plugin_dir(self) -> str:
        return os.path.join(self.root, MARKER, PLUGINS)

    def core_commands(self, available: list[str]) -> list[str]:
        """The core commands this project offers: `[core] commands = [...]` (default: all of them)."""
        wanted = self.config.get("core", {}).get("commands")
        return list(available) if wanted is None else [c for c in wanted if c in available]


def find_root(start: str) -> str | None:
    """The nearest directory at or above `start` holding a `.xcli/` directory."""
    here = os.path.abspath(start)
    while True:
        if os.path.isdir(os.path.join(here, MARKER)):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent


def _value(text: str):
    text = text.strip()
    if text in ("true", "false"):
        return text == "true"
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    string = _STRING.match(text)
    if string:
        return string.group(1).replace('\\"', '"').replace("\\\\", "\\")
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip().rstrip(",")
        items = [item.strip() for item in inner.split(",")] if inner else []
        values = [_STRING.match(item) for item in items]
        if all(values):
            return [v.group(1) for v in values]
    raise ValueError(text)


def _strip_comment(line: str) -> str:
    """The line without a `# comment` that is not inside a string."""
    quoted = False
    for i, ch in enumerate(line):
        if ch == '"' and (i == 0 or line[i - 1] != "\\"):
            quoted = not quoted
        elif ch == "#" and not quoted:
            return line[:i].strip()
    return line


def parse_config(text: str) -> dict:
    """The subset parser; anything it does not know goes to `tomllib`."""
    try:
        config: dict = {}
        table = config
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            line = _strip_comment(line)
            header = _TABLE.match(line)
            if header:
                table = config
                for part in header.group(1).split("."):
                    table = table.setdefault(part, {})
                continue
            pair = _PAIR.match(line)
            if not pair:
                raise ValueError(line)
            table[pair.group(1)] = _value(pair.group(2))
        return config
    except ValueError:
        import tomllib

        return tomllib.loads(text)


def load(start: str | None = None) -> Project | None:
    """The project of `$XCLI_PROJECT` (removed from the environment, so that commands run in another project find
    their own) or of the nearest `.xcli/` at or above `start` (default: the working directory)."""
    root = os.environ.pop(PROJECT_ENV, "") or find_root(start or os.getcwd())
    if not root:
        return None
    path = os.path.join(root, MARKER, CONFIG)
    try:
        with open(path, encoding="utf-8") as f:
            config = parse_config(f.read())
    except FileNotFoundError:
        config = {}
    return Project(root, config)
