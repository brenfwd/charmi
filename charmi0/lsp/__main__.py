"""``python -m charmi0.lsp [--stdio] [--log-file PATH]``: the Charmi language server."""

import sys

from .server import main, run_and_exit

if __name__ == "__main__":
    run_and_exit(main, sys.argv[1:])
