#!/bin/sh
# ./x -- Ergonomic, memory-safe developer & swarm CLI for Charmi (D-2480).
#
# A wrapper: resolves the repository root, prepends the user tool directories (~/.local/bin, ~/.bun/bin, ~/.cargo/bin)
# to PATH and runs the Python package tools/xcli (registry, routing, the idempotent charmi.slice 8G scope entry).
set -e

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH
exec python3 -I "$ROOT/tools/xcli/__main__.py" "$@"
