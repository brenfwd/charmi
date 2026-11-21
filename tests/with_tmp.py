"""``python tests/with_tmp.py PREFIX -m MODULE [ARGS...]``: run a test command with every temp file (this process's
and its children's) in a per-run dir under ~/.cache/charmi-tmp, removed at exit and on SIGTERM/SIGINT, never /tmp."""

import os
import runpy
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import compiler  # noqa: E402

if __name__ == "__main__":
    if len(sys.argv) < 4 or sys.argv[2] != "-m":
        sys.exit("usage: with_tmp.py PREFIX -m MODULE [ARGS...]")
    compiler.use_private_tmp(sys.argv[1] + "-")
    sys.argv = sys.argv[3:]
    sys.path.insert(0, os.getcwd())
    runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
