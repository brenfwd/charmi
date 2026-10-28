#!/bin/sh
# Full charmi0 test suite: tests/run + tests/reject corpus and tests/unit.
# Extra arguments go to tests/run_tests.py (e.g. ./ci.sh -k reject/ -v).
set -e
cd "$(dirname "$0")"
exec uv run python tests/run_tests.py --unit "$@"
