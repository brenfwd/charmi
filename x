#!/bin/sh
# ./x -- Ergonomic, memory-safe developer & swarm CLI for Charmi (D-2480).
#
# A wrapper: resolves the repository root, prepends the user tool directories (~/.local/bin, ~/.bun/bin, ~/.cargo/bin)
# to PATH and runs the generic `x` core (tools/xcore, a pinned copy of the xcli repository) on this project: it loads
# .xcli/plugins/charmi_x.py, Charmi's commands (tools/xcli) and the idempotent charmi.slice 8G scope entry.
set -e

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH
XCLI_PROJECT=$ROOT exec python3 -I "$ROOT/tools/xcore/__main__.py" "$@"
