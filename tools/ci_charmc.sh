#!/bin/sh
# ci.sh's charmc stages:
#
#   tools/ci_charmc.sh build            the `charmc-build` stage: HEAD's charmc
#                                       from the wasm route (
# tests/charmc/wasm_build.py)
#   tools/ci_charmc.sh check RCFILE     the `charmc` stage: waits for the
#                                       build stage's exit status in RCFILE
#
# The `charmc` stage: charmc's test blocks (`charmc test charmc`), the corpus
# (run_tests.py), the readable dump goldens (tests/charmc/golden.py), the examples
# (examples/check.py), the tools' goldens (tests/charmc/tooling.py) and the
# build cache (tests/charmc/test_buildcache.py).  Each step prints its seconds;
# the stage fails if any step fails.
set -eu
cd "$(dirname "$0")/.." || exit 2
# scaled N: a wall-clock hang timeout of N seconds times CHARMI_TIMEOUT_SCALE (at least 1)
scaled() { awk -v s="${CHARMI_TIMEOUT_SCALE:-1}" -v n="$1" 'BEGIN { if (s + 0 < 1) s = 1; print int(n * s) }'; }

case "${1:-}" in
build)
    exec uv run python tests/charmc/wasm_build.py
    ;;
check)
    rcfile=${2:-}
    if [ -z "$rcfile" ]; then
        echo "usage: tools/ci_charmc.sh check RCFILE" >&2
        exit 2
    fi
    waited=0
    while [ ! -s "$rcfile" ]; do
        if [ "$waited" -ge "$(scaled 3600)" ]; then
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
    charmc=$(uv run python tests/compiler.py)
    # charmc's own test blocks, -O0, with the LLVM link words charmc-build uses (std.llvm)
    # (with 2 of ./ci.sh's job tokens while it runs: one compile of about 2.8 GB, the memory of two or three jobs,
    # beside the other stages,; tests/jobserver.py does nothing without the job server)
    # (the 900 s hang timeout scaled by CHARMI_TIMEOUT_SCALE,: beside the other stages on a busy host it
    # took 883 s, measured 2026-11-11)
    step python3 -I tests/jobserver.py 2 timeout "$(scaled 900)" "$charmc" test \
        --leak-check charmc $(uv run python tools/llvm_config.py --link static)
    # The corpus and the examples: in the full tier the parallel `corpus` and `examples` stages already ran them
    # with this charmc (CHARMI_CHARMC_FULL_TIER=1), so only the charmc-only tier runs them here.
    [ -n "${CHARMI_CHARMC_FULL_TIER:-}" ] || step uv run python tests/run_tests.py
    # the readable token / AST / module / CIR dumps of about 40 chosen cases against tests/charmc/goldens/dumps/
    step uv run python tests/charmc/golden.py
    [ -n "${CHARMI_CHARMC_FULL_TIER:-}" ] || step uv run python examples/check.py
    # charmc's tools (audit, fmt, bindgen, ...) against their goldens
    step uv run python tests/charmc/tooling.py
    # the build cache's command-line contract (spec 8.7): hits, misses, replayed errors, --no-cache,
    # corrupt entries, eviction, `charmc cache` (a charmc that stores no entry fails here instead of skipping)
    step env CHARMI_BUILDCACHE_REQUIRED=1 uv run python -m unittest tests.charmc.test_buildcache
    # the `charmi` command: new / init, help, --version, target/, edition, in temporary directories
    step uv run python -m unittest tests.charmc.test_charmi_cmd
    # `charmi doc` and doc examples: the site, escaping, links, search, `charmi test` running examples
    step uv run python -m unittest tests.charmc.test_charmi_doc
    # the built-in lint rules: each fixture of tests/fmt_builtin against its findings and --fix goldens
    step env CHARMC="$charmc" uv run python -m unittest tests.charmc.test_builtin_lints
    exit $status
    ;;
*)
    echo "usage: tools/ci_charmc.sh build | check RCFILE" >&2
    exit 2
    ;;
esac
