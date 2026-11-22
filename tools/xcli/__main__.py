"""./x: the `x` script execs `python3 -I tools/xcore/__main__.py` (the generic core, pinned) with XCLI_PROJECT set to
the repository; the core loads .xcli/plugins/charmi_x.py, which registers xcli.registry's commands.

Running this file is the same as running ./x (the tests and old scripts do); its names are xcli.registry's."""

from __future__ import annotations

import os
import sys

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)  # tools/, for `import xcli` and `import xcore`

from xcli.registry import COMMANDS, help_text, lookup  # noqa: E402,F401  (COMMANDS and help_text: for the tests)


def main(argv: list[str]) -> int:
    from xcore import __main__ as core

    os.environ["XCLI_PROJECT"] = os.path.dirname(TOOLS)
    return core.main(argv)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)
