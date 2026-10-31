#!/bin/sh
# Full charmi0 test suite: tests/run + tests/reject + tests/test corpus,
# tests/unit and the standard library's tests, then the tooling tests.
# Extra arguments go to tests/run_tests.py (e.g. ./ci.sh -k reject/ -v).
#
# The stages are independent, so they run concurrently, each with its output
# in its own log; the logs are printed whole, one stage after another in the
# fixed order below (each as soon as it and the stages before it are done),
# then a PASS/FAIL table.  The exit status is that of the first failing stage
# in that order (0 if every stage passed); every stage runs even if an
# earlier one fails.
#
# CHARMI_CI_JOBS (default: the CPU count) scales the parallelism: the corpus
# and the variant runs get CHARMI_CI_JOBS/2 compiler jobs each (-j; a -j in
# the extra arguments wins), the tests/unit shards (which run alongside the
# corpus) and the tests/lsp shards CHARMI_CI_JOBS/2 processes each, at most
# 8 (CHARMI_UNIT_JOBS, CHARMI_LSP_JOBS), and examples/check.py
# CHARMI_CI_JOBS/4 (CHARMI_EXAMPLES_JOBS), unless those are set; the
# corpus-wide unit tests use CHARMI_TEST_PROCS workers each (tests/procs.py,
# default 4).  CHARMI_CI_JOBS=1 runs one stage at a time, one job each (set
# CHARMI_TEST_PROCS=1 too for a fully serial run).  At the default on 16
# cores the whole run peaks at about 3.3 GB of memory (measured 2026-10-31,
# against 1 GB for the old serial ci.sh), well inside CLAUDE.md's 8 GB cap.
#
# Tooling (docs/lsp.md): the language server tests, and the VS Code
# extension tests (grammar scope assertions and snapshots, grammar/lexer
# cross-check, type check, bundle, client tests) when Bun is installed.
# CHARMI_CI_SKIP_TOOLING=1 runs the compiler tests only.
cd "$(dirname "$0")" || exit 2

jobs=${CHARMI_CI_JOBS:-$(nproc 2>/dev/null || echo 4)}
case $jobs in
    ''|*[!0-9]*|0) echo "ci.sh: CHARMI_CI_JOBS must be a positive integer" >&2; exit 2 ;;
esac
half=$((jobs / 2)); [ "$half" -ge 1 ] || half=1
shards=$half; [ "$shards" -le 8 ] || shards=8
quarter=$((jobs / 4)); [ "$quarter" -ge 1 ] || quarter=1
: "${CHARMI_UNIT_JOBS:=$shards}" "${CHARMI_LSP_JOBS:=$shards}" "${CHARMI_EXAMPLES_JOBS:=$quarter}"
export CHARMI_UNIT_JOBS CHARMI_LSP_JOBS CHARMI_EXAMPLES_JOBS

logs=$(mktemp -d "${TMPDIR:-/tmp}/charmi-ci.XXXXXX") || exit 2
trap 'rm -rf "$logs"' EXIT
# The stages' temporary files go below the logs too, so that none stays
# behind when a stage is interrupted before it cleans up.
mkdir "$logs/tmp" || exit 2
TMPDIR=$logs/tmp
export TMPDIR

# On Ctrl-C or TERM, stop every stage and everything it started.  (The
# stages ignore SIGINT: a non-interactive shell's background jobs do.)
# When ci.sh leads its process group (run from an interactive shell) that
# is the whole group; otherwise the group is the caller's too, so ci.sh
# signals only its own descendants, frozen first so none starts more.
descendants() {
    for c in $(pgrep -P "$1" 2>/dev/null); do
        echo "$c"
        descendants "$c"
    done
}
stop_all() {
    trap '' INT TERM
    if [ "$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ')" = "$$" ]; then
        kill -TERM 0 2>/dev/null
    else
        tree=$(descendants $$)
        if [ -n "$tree" ]; then
            kill -STOP $tree 2>/dev/null
            kill -TERM $tree 2>/dev/null
            kill -CONT $tree 2>/dev/null
        fi
    fi
    exit "$1"
}
trap 'stop_all 130' INT
trap 'stop_all 143' TERM

# Create or update the environment once, before stages run `uv run` at once.
uv run python -c "" || exit 2

stages=""
# start NAME LABEL COMMAND...: run COMMAND in the background into NAME's log
# (one stage at a time when CHARMI_CI_JOBS=1).
start() {
    name=$1 label=$2
    shift 2
    stages="$stages $name"
    echo "$label" > "$logs/$name.label"
    (
        t0=$(date +%s)
        "$@" > "$logs/$name.log" 2>&1
        echo $? > "$logs/$name.rc"
        echo $(($(date +%s) - t0)) > "$logs/$name.secs"
    ) &
    eval "pid_$name=$!"
    if [ "$jobs" -eq 1 ]; then
        wait $!
    fi
}

start corpus "corpus + unit" uv run python tests/run_tests.py --unit -j "$half" "$@"
# Every run test again at -O2 and -Os and with DWARF (-g): each build must
# print exactly what the default -O0 build prints (decisions D-098).
start variants "run variants" \
    uv run python tests/run_tests.py -k run/ -k test/ --variants="-O2;-Os;-g;-O2 -g;-Os -g" -j "$half" "$@"
# The standard library's own `test` blocks (phase 5a, decisions D-217).
start std "std -O0" uv run charmi0 test std
start std_opt "std -O2 -g" uv run charmi0 test std -O2 -g
start examples "examples" uv run python examples/check.py

if [ -n "${CHARMI_CI_SKIP_TOOLING:-}" ]; then
    echo "ci.sh: CHARMI_CI_SKIP_TOOLING is set; skipping the tooling tests" >&2
else
    start lsp "lsp" uv run python tests/run_lsp.py
    if command -v bun >/dev/null 2>&1; then
        start vscode "vscode" sh -c 'cd editors/vscode && bun install --frozen-lockfile && bun run test'
    else
        echo "ci.sh: bun not found; skipping the VS Code extension tests" >&2
    fi
fi

status=0
for name in $stages; do
    eval "wait \$pid_$name"
    rc=$(cat "$logs/$name.rc" 2>/dev/null || echo 2)
    echo "==== ci.sh: $(cat "$logs/$name.label") ($(cat "$logs/$name.secs" 2>/dev/null || echo ?) s, exit $rc) ===="
    cat "$logs/$name.log"
    if [ "$rc" -ne 0 ] && [ "$status" -eq 0 ]; then
        status=$rc
    fi
done

echo
echo "ci.sh stage          result  seconds"
for name in $stages; do
    rc=$(cat "$logs/$name.rc" 2>/dev/null || echo 2)
    if [ "$rc" -eq 0 ]; then result=PASS; else result=FAIL; fi
    printf '  %-18s %-7s %s\n' "$(cat "$logs/$name.label")" "$result" "$(cat "$logs/$name.secs" 2>/dev/null || echo ?)"
done
exit "$status"
