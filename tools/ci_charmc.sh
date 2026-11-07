#!/bin/sh
# ci.sh's Phase 8 stages (phase 8b, decisions D-487; docs/internals.md
# "charmc and the differential harness"):
#
#   tools/ci_charmc.sh build            the `charmc-build` stage: charmc built
#                                       by charmi0 into build/charmc/<hash>/
#                                       (tests/charmc/build.py; cached by the
#                                       hash of charmc/, std/, charmi0/)
#   tools/ci_charmc.sh check RCFILE     the `charmc` stage: waits for the
#                                       build stage's exit status in RCFILE,
#                                       then compares charmc with charmi0
#
# The `charmc` stage: the port bookkeeping (check_port.py), charmc's
# generated tables (gen_diag_tables.py --check, 8d) and unit tests (`charmi0
# test` in charmc/ until 8x's `charmc test charmc`), the corpus
# (run_tests.py --compiler charmc: check and run at -O0; the dump modes
# through harness.py), the examples (examples/check.py --compiler charmc),
# the cli cases, std's tests (std.py, once `test` is ported), and the
# PYTHONHASHSEED sample (hashseed.py; every case with --charmc-full, which
# sets CHARMC_FULL=1).  Each step prints its seconds; the stage fails if any
# step fails.
cd "$(dirname "$0")/.." || exit 2

case "${1:-}" in
build)
    exec uv run python tests/charmc/build.py
    ;;
check)
    rcfile=${2:-}
    if [ -z "$rcfile" ]; then
        echo "usage: tools/ci_charmc.sh check RCFILE" >&2
        exit 2
    fi
    waited=0
    while [ ! -s "$rcfile" ]; do
        if [ "$waited" -ge 3600 ]; then
            echo "charmc: FAIL: no charmc-build result after ${waited} s" >&2
            exit 1
        fi
        sleep 2
        waited=$((waited + 2))
    done
    if [ "$(cat "$rcfile")" != "0" ]; then
        echo "charmc: FAIL: the charmc-build stage failed; nothing to compare"
        exit 1
    fi
    status=0
    step() {
        t0=$(date +%s)
        echo "== charmc: $*"
        "$@" || status=1
        echo "== charmc: $(($(date +%s) - t0)) s"
    }
    step uv run python tests/charmc/check_port.py
    step uv run python tests/charmc/gen_diag_tables.py --check
    step sh -c 'cd charmc && exec uv run charmi0 test'
    step uv run python tests/run_tests.py --compiler charmc
    step uv run python tests/charmc/harness.py --suite corpus --mode tokens --mode ast --mode modules --mode cir -q
    step uv run python examples/check.py --compiler charmc
    step uv run python tests/charmc/harness.py --suite cli -q
    step uv run python tests/charmc/std.py
    if [ -n "${CHARMC_FULL:-}" ]; then
        step uv run python tests/charmc/hashseed.py --full
    else
        step uv run python tests/charmc/hashseed.py
    fi
    exit $status
    ;;
*)
    echo "usage: tools/ci_charmc.sh build | check RCFILE" >&2
    exit 2
    ;;
esac
