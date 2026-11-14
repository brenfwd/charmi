"""./x: `x` (a POSIX sh wrapper) execs `python3 -I tools/xcli/__main__.py`; the registry is xcli.registry."""

from __future__ import annotations

import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # tools/, for `import xcli`

from xcli.registry import COMMANDS, help_text, lookup  # noqa: E402,F401  (COMMANDS and help_text: for the tests)


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "help"
    args = argv[1:]
    if cmd in ("help", "-h", "--help"):
        sys.stdout.write(help_text())
        return 0
    entry = lookup(cmd)
    if entry is None:
        print(f"x: unknown subcommand '{cmd}' (run './x help' for usage)", file=sys.stderr)
        return 2
    if entry.needs_slice and not (entry.name == "run" and args in ([], ["--"])):  # `./x run`: usage error first
        from xcli import scope

        scope.enter(cmd, args)
    handler = importlib.import_module("xcli." + entry.module)
    return handler.main(entry.name, args)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)
