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
# The `charmc` stage: the port bookkeeping (check_port.py), the corpus
# (run_tests.py --compiler parity: check and run at -O0; the dump modes
# through harness.py), the examples (examples/check.py --compiler parity),
# the cli cases, the tools' goldens (tests/charmc/tooling.py), charmc's test blocks (`charmi0 test charmc`, 8c), std's tests (std.py, once `test` is ported), and the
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
    # charmc's own test blocks (8c's support goldens among them), -O0.
    # with the LLVM link words charmc-build uses (std.llvm, phase 8w)
    step timeout 900 uv run charmi0 test --leak-check charmc $(uv run python tools/llvm_config.py --link static)
    step uv run python tests/run_tests.py --compiler parity
    step uv run python tests/charmc/harness.py --suite corpus --mode tokens --mode ast --mode modules --mode cir -q
    step uv run python examples/check.py --compiler parity
    step uv run python tests/charmc/harness.py --suite cli -q
    step uv run python tests/charmc/std.py
    # charmc's tools (audit, fmt, bindgen, ...) against their goldens, no charmi0 (D-1400, D-1418)
    step uv run python tests/charmc/tooling.py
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
