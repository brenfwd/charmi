"""Run the language server from any working directory:

    uv run --project <repo> python <repo>/charmi0/lsp/launch.py --stdio

``python -m charmi0.lsp`` needs the repository root on ``sys.path`` (the
project is not installed into the venv, so ``-m`` only finds ``charmi0`` when
the current directory is the repo).  This script puts the root there itself.
"""

import os
import sys

if __name__ == "__main__":
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if root not in sys.path:
        sys.path.insert(0, root)
    from charmi0.lsp.server import main, run_and_exit

    run_and_exit(main, sys.argv[1:])
