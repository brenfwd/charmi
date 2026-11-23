#!/usr/bin/env python3
"""Entry point of the charmc test runner; the code is the package ``tests/corpus_runner`` (its docstring has the
test kinds, directives, flags and exit codes).  This module re-exports every name of the package, so callers that
import it (``import run_tests`` or ``from tests import run_tests``) keep working."""

from __future__ import annotations

import sys
from importlib import import_module

try:
    import corpus_runner
except ImportError:  # imported as tests.run_tests
    from tests import corpus_runner

MODULES = ("constants", "util", "stdloc", "expectations", "diagnostics", "cases", "process", "spec", "build", "judge",
           "execute", "shards", "args", "sampling", "cli")
for _name in MODULES:
    globals().update({k: v for k, v in vars(import_module(f"{corpus_runner.__name__}.{_name}")).items()
                      if not k.startswith("__")})

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
