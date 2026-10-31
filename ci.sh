#!/bin/sh
# Full charmi0 test suite: tests/run + tests/reject + tests/test corpus,
# tests/unit and the standard library's tests.
# Extra arguments go to tests/run_tests.py (e.g. ./ci.sh -k reject/ -v).
set -e
cd "$(dirname "$0")"
uv run python tests/run_tests.py --unit "$@"
# Every run test again at -O2 and -Os and with DWARF (-g): each build must
# print exactly what the default -O0 build prints (decisions D-098).
uv run python tests/run_tests.py -k run/ -k test/ --variants="-O2;-Os;-g;-O2 -g;-Os -g" "$@"
# The standard library's own `test` blocks (phase 5a, decisions D-217).
uv run charmi0 test std
uv run charmi0 test std -O2 -g
uv run python examples/check.py

# Tooling (docs/lsp.md): the language server tests, then the VS Code extension
# tests (grammar scope assertions and snapshots, grammar/lexer cross-check,
# type check, bundle, client tests) when Bun is installed.
# CHARMI_CI_SKIP_TOOLING=1 runs the compiler tests only.
if [ -n "${CHARMI_CI_SKIP_TOOLING:-}" ]; then
    echo "ci.sh: CHARMI_CI_SKIP_TOOLING is set; skipping the tooling tests" >&2
    exit 0
fi
uv run python -m unittest discover -s tests/lsp -t .
if command -v bun >/dev/null 2>&1; then
    (cd editors/vscode && bun install --frozen-lockfile && bun run test)
else
    echo "ci.sh: bun not found; skipping the VS Code extension tests" >&2
fi
