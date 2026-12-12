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
# build cache and every other tests/charmc/test_*.py (discovered; ci_skip.txt lists the exceptions).  Each step prints its seconds;
# the stage fails if any step fails.
set -eu
cd "$(dirname "$0")/.." || exit 2
# scaled N: a wall-clock hang timeout of N seconds times CHARMI_TIMEOUT_SCALE (at least 1)
scaled() { awk -v s="${CHARMI_TIMEOUT_SCALE:-1}" -v n="$1" 'BEGIN { if (s + 0 < 1) s = 1; print int(n * s) }'; }

# The tests/charmc modules `check` runs: every test_*.py not named in ci_skip.txt.
unit_modules() {
    for f in tests/charmc/test_*.py; do
        mod=$(basename "$f" .py)
        grep -q "^$mod " tests/charmc/ci_skip.txt || echo "$mod"
    done
}

# The slowest modules (about 60-215 s each, measured 2026-12-12) first, then the rest: the parallel run's tail.
SLOW_MODULES="test_charmi_cmd test_charmi_doc test_buildcache test_package_bins_build test_generate test_cli_man
test_packages_toolchain"
unit_modules_longest_first() {
    all=$(unit_modules)
    for mod in $SLOW_MODULES; do
        echo "$all" | grep -qx "$mod" && echo "$mod"
    done
    echo "$all" | grep -vxF "$(echo "$SLOW_MODULES" | tr ' ' '\n')"
}

case "${1:-}" in
list)
    unit_modules
    ;;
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
    # every tests/charmc/test_*.py module, discovered (a new module runs with no edit here), except the
    # ones in tests/charmc/ci_skip.txt (each with its reason; tests/unit/test_ci_discover.py enforces this).
    # test_buildcache's contract (spec 8.7) must be exercised, not skipped: a charmc that stores no entry fails.
    # The modules run CHARMI_CHARMC_JOBS at a time (default: half of CHARMI_CI_JOBS or of the CPUs), each with one
    # job token, the longest first; each module's log is printed whole, in that order, after all have finished.
    # (One after another they took 1,250 s of the stage's 1,488 s, measured 2026-12-12.)
    jobs=${CHARMI_CHARMC_JOBS:-$(( ${CHARMI_CI_JOBS:-$(nproc 2>/dev/null || echo 4)} / 2 ))}
    [ "$jobs" -ge 1 ] || jobs=1
    out=$(mktemp -d "${TMPDIR:-/tmp}/ci-charmc-XXXXXX")
    t0=$(date +%s)
    echo "== charmc: tests/charmc modules, $jobs at a time"
    unit_modules_longest_first | CHARMC="$charmc" CHARMI_BUILDCACHE_REQUIRED=1 xargs -P "$jobs" -I{} sh -c '
        t0=$(date +%s)
        python3 -I tests/jobserver.py 1 uv run python -m unittest "tests.charmc.$1" >"$2/$1.log" 2>&1
        echo $? >"$2/$1.rc"
        echo $(($(date +%s) - t0)) >"$2/$1.s"' _ {} "$out" || true
    for mod in $(unit_modules_longest_first); do
        echo "== charmc: uv run python -m unittest tests.charmc.$mod"
        cat "$out/$mod.log" 2>/dev/null || true
        [ "$(cat "$out/$mod.rc" 2>/dev/null)" = "0" ] || status=1
        echo "== charmc: $(cat "$out/$mod.s" 2>/dev/null || echo '?') s"
    done
    rm -rf "$out"
    echo "== charmc: tests/charmc modules: $(($(date +%s) - t0)) s"
    exit $status
    ;;
*)
    echo "usage: tools/ci_charmc.sh build | check RCFILE | list" >&2
    exit 2
    ;;
esac
