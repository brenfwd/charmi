#!/bin/sh
# The charmi0 test suite, in two tiers:
#
#   ./ci.sh            the FULL tier -- run it before every commit: the
#                      tests/run + tests/reject + tests/test corpus at -O0,
#                      every run/test case again at -O2, -Os, -g, -O2 -g and
#                      -Os -g, tests/unit, the standard library's tests at
#                      -O0 and at -O2 -g, the examples, the run programs
#                      cross-linked for aarch64 Linux / macOS (and run
#                      under qemu-user when it is installed), then the
#                      tooling tests (language server, VS Code extension),
#                      the Minecraft server's protocol tests (tests/minecraft),
#                      the static stage (executables against LLVM-libc, below);
#                      after all of those, the serial performance stage.
#   ./ci.sh --quick    the QUICK tier -- the inner loop (target: a minute):
#                      the corpus at -O0, tests/unit without the corpus-wide
#                      and performance tests (tests/procs.py's `corpus_wide`
#                      and `performance`, skipped under CHARMI_QUICK=1), and
#                      std's tests at -O0.  No variants, examples or tooling.
#                      It says so at its start and in its last line.
#
# Extra arguments go to tests/run_tests.py (e.g. ./ci.sh -k reject/ -v,
# ./ci.sh --quick -k run/).
#
# The corpus and its variants share one stage: each run/test case is
# compiled once with every flag set (`charmi0 build|test --variants`: one
# front end, a back end per set; tests/unit/test_variants.py checks that
# the back end leaves the front end's output unchanged), and the variants
# are reported as their own list with their own count after the corpus
# (tests/run_tests.py --also-variants).  The compiles are forked from a
# server process that already imported charmi0 and llvmlite
# (tests/forkserver.py), so each compile still runs in its own process.
# Two unit-test checks over the same programs are done inside those
# compiles instead of compiling the programs again (tests/corpus_hooks.py):
# that no flag set's back end changes the shared front end
# (--check-front-unchanged; tests/unit/test_variants.py's
# CodegenUnchangedTests, skipped with CHARMI_FRONT_DIGESTS=corpus), and the
# trap audit of the single-file run programs' -O0 IR (--trap-audit;
# tests/unit/test_trap_audit.py's test_every_program audits the other
# programs with CHARMI_TRAP_AUDIT=corpus).  When extra arguments narrow the
# corpus (-k) or rule those checks out (--no-shared-front-end, --compiler),
# tests/run_tests.py drops the variable and the unit test does its whole
# check again.
#
# The stages are independent, so they run concurrently, each with its output
# in its own log; the logs are printed whole, one stage after another in the
# fixed order below (each as soon as it and the stages before it are done),
# then a PASS/FAIL table.  The exit status is that of the first failing stage
# in that order (0 if every stage passed); every stage runs even if an
# earlier one fails.
#
# The performance tests (tests/procs.py's `performance`: CPU-time budgets
# and scaling bounds) are not run by the parallel tests/unit shards, where
# contention with the other stages made them fail spuriously: the full
# tier's unit stage runs with CHARMI_PERF=skip, and once every parallel
# stage has finished (and its log is printed), the last stage, "performance"
# (tests/run_tests.py --perf), runs only those tests, one process at a time,
# alone on the machine (about 160 s).  It is in the table and the exit status
# like any other stage.  The quick tier skips them (CHARMI_QUICK=1).
#
# The static stage (phase 7d, decisions D-453; tools/ci_static.sh) builds and
# runs `--static` executables (x86-64 natively, AArch64 under qemu) against
# LLVM-libc.  Building LLVM-libc (tools/llvm_libc_build.py: the pinned
# llvm-project main commit, D-500, with tools/llvm-libc-patches applied, `cmake`,
# `ninja` and PyYAML from uv wheels, the system clang, zig's lld and kernel
# headers) takes about 100 s for both architectures at -j16 and peaks at
# 5.9 GB in its memory-capped scope (measured 2026-11-03, D-455; with the
# patches 300 s at -j6 on a busy host, D-456); it is not part of the
# default run: with no cache in $CHARMI0_LLVM_LIBC_CACHE (default
# ~/.cache/charmi0/llvm-libc) the stage prints why it skipped and passes;
# CHARMI_STATIC_BUILD=1 builds it first, and CHARMI_CI=1 (CI mode) makes a
# missing cache a failure by building it.  Phase 7e (decisions D-459) adds OpenSSL
# to the stage: tools/openssl_build.py compiles libcrypto.a from the pinned 3.5.9
# tarball against each LLVM-libc entry (about 75 s per architecture at -j4, 150 MB;
# perl, the `gnumake` wheel and, once, the network for the 53 MB tarball), so
# `std.crypto` works in static builds; the stage runs every std.crypto program, the
# exit/thread/fiber programs, `charmi0 test std --static` (crypto modules included)
# and the Minecraft server and bots built `--static` (CHARMI_MC_STATIC=1).
# CHARMI_STATIC_BUILD=1 / CHARMI_CI=1 build the OpenSSL entries too (a missing
# tarball or perl is then a failing stage).  The test_static.py and
# test_static_pie.py unit tests that need no libc (command lists, D012, readers,
# the static-PIE entry's object; a fake libc) run in the unit stage; every static
# executable is a static-PIE unless `--no-pie` (phase 7f, D-503).
#
# CHARMI_CI_JOBS (default: the CPU count) scales the parallelism.  The full
# tier's job server (tests/jobserver.py) holds CHARMI_CI_JOBS tokens: every
# corpus case, tests/unit or tests/lsp shard, corpus-wide test item, cross
# build, example and the Minecraft server's build takes one while it runs, so
# that many jobs run at once across all the stages (the test shards and
# corpus-wide items, the long chains, first; the corpus, cross and example
# builds take the tokens no one waits for).  Each stage's own limit is only
# its most: the corpus (with its variants) CHARMI_CI_JOBS compiles at once
# (-j; a -j in the extra arguments wins), the tests/unit shards (which run
# alongside the corpus) and the tests/lsp shards CHARMI_CI_JOBS/2 processes
# each, at most 8 (CHARMI_UNIT_JOBS, CHARMI_LSP_JOBS), examples/check.py
# CHARMI_CI_JOBS/2 (CHARMI_EXAMPLES_JOBS) and the cross stage CHARMI_CI_JOBS/2
# builds (CHARMI_CROSS_PROCS), unless those are set; the corpus-wide unit
# tests use CHARMI_TEST_PROCS workers each (tests/procs.py, default 4; the LSP
# pipeline's corpus test runs as two shards, tests/run_tests.py
# SLICED_SHARDS).  CHARMI_CI_JOBS=1 runs one stage at a time, one job each,
# without the job server (set CHARMI_TEST_PROCS=1 too for a fully serial run).
# At the default on 16 cores the full tier peaks at about 5.5 GB of anonymous
# memory (the cgroup's memory.stat, sampled every 10 s, 2026-11-03), inside
# CLAUDE.md's 8 GB cap; it took 14 minutes on an idle host.
# CHARMI_SHARD_TIMES=FILE records every shard's, corpus case's, compile's,
# cross build's and example's seconds (the source of tests/run_tests.py's
# UNIT_WEIGHTS and tests/run_lsp.py's LSP_WEIGHTS).
#
# Tooling (docs/lsp.md): the language server tests, and the VS Code
# extension tests (grammar scope assertions and snapshots, grammar/lexer
# cross-check, type check, bundle, client tests) when Bun is installed.
# CHARMI_CI_SKIP_TOOLING=1 runs the compiler tests only.
cd "$(dirname "$0")" || exit 2

# The tier options (--quick, --charmc-only, --charmc-full, --bootstrap) are
# taken from any position; every other argument passes through, in order, to
# tests/run_tests.py (or, under --bootstrap, to scripts/bootstrap.sh).
quick=""; charmc_only=""; charmc_full=""; bootstrap=""
n=$#
while [ "$n" -gt 0 ]; do
    a=$1
    shift
    n=$((n - 1))
    case $a in
        --quick) quick=1 ;;
        --charmc-only) charmc_only=1 ;;
        --charmc-full) charmc_full=1 ;;
        --bootstrap) bootstrap=1 ;;
        *) set -- "$@" "$a" ;;
    esac
done

# charmi0 is frozen at the tag charmi0-seed-1 (phase 8za, D-1366, D-1367):
# every commit since the tag that changes charmi0/ carries a `Seed-fix:`
# (or, for lsp/ and fmt/ only, `Tooling-fix:`) trailer, in every tier.
python3 -I tools/check_frozen.py || exit 1

# `--bootstrap` (phase 8z item 9, decisions D-1363): the self-hosting
# bootstrap at -O0 (scripts/bootstrap.sh: stage 1 from 8b's cache, stages 2
# and 3 built by charmc, which must be byte-identical), then the corpus
# (tests/run, tests/reject, tests/test) under the stage-2 charmc, whose
# failures must be exactly tests/known_failures.txt (D-1374).  A tier of
# its own: it runs nothing else.  Every stage of bootstrap.sh is memory-capped
# and has a timeout; the corpus run uses the job server like the full tier.
# `--bootstrap --charmc-full` (the nightly's second half, D-1365) adds the -O2
# pair and the -O0 -g pair (build/bootstrap-O2, build/bootstrap-g).  It is not
# folded into `--charmc-full` itself: the two together exceed the 8G cap (D-1362).
if [ -n "$bootstrap" ]; then
    t0=$(date +%s)
    # Stage 1 comes from the bootstrap chain (charmi0-seed-1's tree, then each
    # recorded link; D-1374): its HEAD charmc must equal stage 2.
    sh scripts/bootstrap_chain.sh > build/chain.log 2>&1
    brc=$?
    cat build/chain.log
    head_cc=$(sed -n 's/^chain: HEAD charmc //p' build/chain.log)
    if [ "$brc" -eq 0 ] && [ -n "$head_cc" ]; then
        sh scripts/bootstrap.sh --level O0 --stage1 "$head_cc" "$@"
        brc=$?
        if [ "$brc" -eq 0 ] && ! cmp -s "$head_cc" build/bootstrap/stage2/charmc; then
            echo "bootstrap: FAIL: the chain's HEAD charmc differs from stage 2"
            brc=1
        fi
    else
        brc=1
    fi
    crc=1
    if [ "$brc" -eq 0 ]; then
        uv run python tests/charmc/bootstrap_corpus.py build/bootstrap/stage2/charmc
        crc=$?
    fi
    echo
    cat build/bootstrap/report.txt 2>/dev/null
    if [ -n "$charmc_full" ] && [ "$brc" -eq 0 ]; then
        sh scripts/bootstrap.sh --level O2 --stage1 "$head_cc" --out build/bootstrap-O2 "$@" || brc=$?
        sh scripts/bootstrap.sh --level O0 -g --stage1 "$head_cc" --out build/bootstrap-g "$@" || brc=$?
        cat build/bootstrap-O2/report.txt build/bootstrap-g/report.txt 2>/dev/null
    fi
    if [ "$brc" -eq 0 ] && [ "$crc" -eq 0 ]; then
        echo "bootstrap: PASS ($(($(date +%s) - t0)) s)"
        exit 0
    fi
    echo "bootstrap: FAIL (bootstrap exit $brc, stage-2 corpus exit $crc; $(($(date +%s) - t0)) s)"
    exit 1
fi

# `--charmc-only` (Phase 8 lanes, 2026-11-07): for a change that touches only
# charmc/, tests/charmc/, docs/ and the charmc unit tests, every charmi0 stage
# would re-prove unchanged Python.  This tier runs the charmc stages, the
# charmc unit tests and fmt --check, and refuses (exit 2) when the branch or
# the working tree changes anything else: those changes need the full tier.
# master still gets a full run after each charmc push (the coordinator's).
if [ -n "$charmc_only" ]; then
    base=$(git merge-base HEAD origin/master 2>/dev/null) || { echo "ci.sh --charmc-only: no origin/master to diff against" >&2; exit 2; }
    outside=$( { git diff --name-only "$base"; git diff --name-only HEAD; git ls-files --others --exclude-standard; } \
        | sort -u | grep -v -E '^(charmc/|tests/charmc/|docs/|tests/unit/test_charmc_harness\.py$|tests/unit/test_dumps\.py$)' )
    if [ -n "$outside" ]; then
        echo "ci.sh --charmc-only: these changes are outside charmc/, tests/charmc/ and docs/; run the full ./ci.sh:" >&2
        echo "$outside" | sed 's/^/  /' >&2
        exit 2
    fi
    echo "ci.sh: CHARMC-ONLY TIER: charmc-build, charmc (vs charmi0), charmc unit tests, fmt --check"
fi

# `--charmc-full` (phase 8, nightly/optional; 8b owns the layout): the full
# tier plus the long Phase 8 checks.  So far (8a, D-479): the `llvm` stage's
# -O2 and fallback-21 tests, and a missing LLVM 22.1 fails instead of skipping;
# (8b, D-487) the `charmc` stage's hash-seed check over every case.
if [ -n "$charmc_full" ]; then
    CHARMI_REQUIRE_LLVM=1
    CHARMC_FULL=1
    export CHARMI_REQUIRE_LLVM CHARMC_FULL
fi
# Phase 8b (D-487; tools/ci_charmc.sh): the `charmc-build` and `charmc`
# stages run in the full tier unless CHARMI_CI_CHARMC=0, in the quick tier
# only with CHARMI_CI_CHARMC=1.  Their added wall time must stay within the
# `corpus` stage's (a WARN at the end otherwise).
charmc_stages=""
if [ -n "$charmc_only" ]; then
    charmc_stages=1
elif [ -n "$quick" ]; then
    [ "${CHARMI_CI_CHARMC:-}" = "1" ] && charmc_stages=1
else
    [ "${CHARMI_CI_CHARMC:-}" = "0" ] || charmc_stages=1
fi
if [ -n "$quick" ]; then
    echo "ci.sh: QUICK TIER (--quick): corpus at -O0, tests/unit without the corpus-wide and performance tests," \
        "std at -O0; run the full ./ci.sh before every commit"
    CHARMI_QUICK=1
    export CHARMI_QUICK
fi

jobs=${CHARMI_CI_JOBS:-$(nproc 2>/dev/null || echo 4)}
case $jobs in
    ''|*[!0-9]*|0) echo "ci.sh: CHARMI_CI_JOBS must be a positive integer" >&2; exit 2 ;;
esac
half=$((jobs / 2)); [ "$half" -ge 1 ] || half=1
shards=$half; [ "$shards" -le 8 ] || shards=8
: "${CHARMI_UNIT_JOBS:=$shards}" "${CHARMI_LSP_JOBS:=$shards}" "${CHARMI_EXAMPLES_JOBS:=$half}"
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
# The corpus and unit stages run with the `bindgen` dependency group (the
# libclang wheel `charmi0 bindgen` needs; phase 6b, decisions D-340): its
# tests (tests/unit/test_bindgen.py, the `// c-bindgen:` run tests) are
# skipped only when CHARMI_SKIP_BINDGEN=1 is set.
uv run --group bindgen python -c "" || exit 2

# charmi0's build cache (phase 7c, decisions D-286, D-440) lives below
# $XDG_CACHE_HOME: this run gets an empty one of its own, shared by its
# stages and removed with the logs.  uv keeps its own cache, and the
# VS Code stage (Bun) runs with the caller's XDG_CACHE_HOME.
UV_CACHE_DIR=${UV_CACHE_DIR:-$(uv cache dir)}
export UV_CACHE_DIR
caller_xdg_cache=${XDG_CACHE_HOME-}
XDG_CACHE_HOME=$logs/cache
export XDG_CACHE_HOME
# zig (`zig cc`, the cross links of phase 6h) keeps the libc, compiler_rt
# and sanitizer runtimes it builds per target in its global cache, below
# XDG_CACHE_HOME by default -- rebuilt (about 100 CPU seconds, every cross
# link of the run waiting on its lock) by every run and every tests/unit
# process, which get empty caches of their own.  Its entries are keyed by
# their inputs, so the caller's cache serves every run.
if [ -z "${ZIG_GLOBAL_CACHE_DIR:-}" ]; then
    ZIG_GLOBAL_CACHE_DIR=${caller_xdg_cache:-$HOME/.cache}/zig
    export ZIG_GLOBAL_CACHE_DIR
fi

# The LLVM-libc cache (phase 7d): the compiler and the tests look in
# $CHARMI0_LLVM_LIBC_CACHE, which (like zig's) would otherwise be below this
# run's private XDG_CACHE_HOME and so always empty.
if [ -z "${CHARMI0_LLVM_LIBC_CACHE:-}" ]; then
    CHARMI0_LLVM_LIBC_CACHE=${caller_xdg_cache:-$HOME/.cache}/charmi0/llvm-libc
    export CHARMI0_LLVM_LIBC_CACHE
fi

# The full tier's job server (tests/jobserver.py): CHARMI_CI_JOBS tokens in
# a named pipe that this shell keeps open.  Every corpus case, test shard,
# corpus-wide item, cross build, example and the Minecraft server's build
# (tests/minecraft/_build.py) takes one while it runs, so
# CHARMI_CI_JOBS of them run at once across the stages (each stage's own
# limit above is only its most): the stages together keep every CPU busy,
# and no more compiles run at once than the memory cap has room for.
if [ -z "$quick" ] && [ "$jobs" -gt 1 ]; then
    mkfifo "$logs/jobs" || exit 2
    exec 9<>"$logs/jobs"
    head -c "$jobs" /dev/zero >&9
    CHARMI_JOBSERVER=$logs/jobs
    export CHARMI_JOBSERVER
fi

# fmt_check: `charmi0 fmt --check` over the formatted trees (phase 5.2,
# D-311), without the `// expect-compiler: charmc` files: charmi0's
# formatter is frozen at charmi0-seed-1 (phase 8za, D-1369).
FMT_TREES="std examples tests/run tests/reject tests/test tests/fmt charmc"
fmt_check() {
    # shellcheck disable=SC2086
    only=$(grep -rl --include='*.charmi' --exclude-dir='.*' --exclude-dir=node_modules \
        '^// expect-compiler: charmc' $FMT_TREES)
    if [ -z "$only" ]; then
        echo "fmt: 0 charmc-only files skipped"
        # shellcheck disable=SC2086
        uv run charmi0 fmt --check $FMT_TREES
        return
    fi
    echo "fmt: $(echo "$only" | wc -l) charmc-only files skipped"
    # shellcheck disable=SC2086
    grep -rL --include='*.charmi' --exclude-dir='.*' --exclude-dir=node_modules \
        '^// expect-compiler: charmc' $FMT_TREES | xargs uv run charmi0 fmt --check
}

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

# charmc is the compiler (D-1374): HEAD's charmc, built through the bootstrap
# chain (charmi0-seed-1's tree, then each recorded link; cached), before any
# stage that compiles Charmi.  tests/run_tests.py and the std stages use it.
if [ -z "$charmc_only" ]; then
    t0_chain=$(date +%s)
    if ! uv run python tests/charmc/build.py > "$logs/chain.log" 2>&1; then
        cat "$logs/chain.log"
        echo "ci.sh: FAIL: the bootstrap chain did not build charmc"
        exit 1
    fi
    CHARMC=$(uv run python tests/charmc/harness.py --print-binary)
    export CHARMC
    echo "ci.sh: charmc from the bootstrap chain ($(($(date +%s) - t0_chain)) s): $CHARMC"
fi

# The charmc stages: started first (t=0) in the charmc-only and quick tiers,
# where they run beside little else.  In the full tier they run after the
# parallel stages, one after the other (M3b, D-1362): beside the corpus shards
# their charmi0 build of charmc (6.2 GB) does not fit the 8G cap.
charmc_later=""
if [ -n "$charmc_stages" ]; then
    if [ -n "$charmc_only" ] || [ -n "$quick" ]; then
        start charmc_build "charmc-build" sh tools/ci_charmc.sh build
        start charmc "charmc (vs charmi0)" sh tools/ci_charmc.sh check "$logs/charmc_build.rc"
    else
        charmc_later=1
    fi
fi
if [ -n "$charmc_only" ]; then
    start charmc_unit "charmc unit tests" uv run python -m unittest tests.unit.test_charmc_harness tests.unit.test_dumps
    start fmt "fmt --check" fmt_check
elif [ -n "$quick" ]; then
    start corpus "corpus + unit (quick)" uv run --group bindgen python tests/run_tests.py --unit -j "$jobs" "$@"
    start std "std -O0" "$CHARMC" test std
    # Phase 8a (D-479): only whether the pinned LLVM is there (a skip passes).
    start llvm "llvm --check" sh tools/ci_llvm.sh --quick
else
    # Every run/test case is also built at -O2 and -Os and with DWARF (-g):
    # each build must print exactly what the default -O0 build prints
    # (decisions D-098); from the same front end as that build.
    # The variants' compiles also check that no flag set's back end changes
    # the front end they share (--check-front-unchanged, tests/front_digest.py):
    # what tests/unit/test_variants.py's CodegenUnchangedTests checks over the
    # same cases and flag sets, which CHARMI_FRONT_DIGESTS=corpus skips; and
    # the -O0 builds of the single-file run programs trap-audit their IR
    # (--trap-audit, tests/trap_audit_hook.py), which tests/unit/test_trap_audit.py's
    # test_every_program then leaves out (CHARMI_TRAP_AUDIT=corpus).
    start corpus "corpus + variants + unit" env CHARMI_PERF=skip CHARMI_CROSS=skip CHARMI_STATIC=skip \
        CHARMI_FRONT_DIGESTS=corpus \
        CHARMI_TRAP_AUDIT=corpus uv run --group bindgen python tests/run_tests.py --unit \
        --also-variants="-O2;-Os;-g;-O2 -g;-Os -g" --check-front-unchanged --trap-audit -j "$jobs" "$@"
    # Phase 7c (decisions D-440): every run, reject and test case judged twice, the
    # second build from the build cache (spec 8.7), at -O0 (plus one run case with
    # -g): a hit must report exactly what a miss reports.
    start cache_twice "build cache (--cache-twice)" uv run python tests/run_tests.py --cache-twice -j "$jobs"
    # Phase 6h (decisions D-386): every run program linked for aarch64 Linux
    # and aarch64 macOS by `zig cc`, and the aarch64 Linux ones run under
    # qemu-user (each part skipped, saying so, when its tool is missing).
    start cross "cross (aarch64 Linux + macOS)" env CHARMI_TEST_PROCS="${CHARMI_CROSS_PROCS:-$half}" \
        uv run python -m unittest tests.unit.test_cross.CorpusTests
    # The standard library's own `test` blocks (phase 5a, decisions D-217).
    # Phase 7d (decisions D-453): static executables against LLVM-libc; skips,
    # saying so, until tools/llvm_libc_build.py has filled the cache.  The unit
    # stage skips the tests that need it (CHARMI_STATIC=skip).
    start static "static (LLVM-libc)" sh tools/ci_static.sh
    start std "std -O0" "$CHARMC" test std
    start std_opt "std -O2 -g" "$CHARMC" test std -O2 -g
    start examples "examples" uv run python examples/check.py
    # Phase 6.1 (decisions D-409, D-422): examples/minecraft driven by its
    # independent Python client and fuzzer (tests/minecraft); the server is
    # built once (-O2 --leak-check, about 15 s), the tests take about 55 s.
    # The load test (10 bots for 20 s, the bots built the same way) runs
    # beside them as a stage of its own.
    start minecraft "minecraft" uv run python -m unittest discover -s tests/minecraft -p 'test_[!l]*.py'
    start minecraft_load "minecraft load" uv run python -m unittest discover -s tests/minecraft -p test_load.py
    # The canonical layout (phase 5.2, decisions D-311, D-316): std, the
    # examples, the test corpus and the formatter's goldens are fixed
    # points.  Explicit trees only, so scratch directories (tests/review/,
    # tests/out/) are never walked.
    start fmt "fmt --check" fmt_check
    # Phase 8a (D-479): std.llvm against the pinned LLVM 22.1 (skipped, and
    # passing, without it; tools/ci_llvm.sh).
    start llvm "llvm (std.llvm)" sh tools/ci_llvm.sh ${charmc_full:+--full}
fi

if [ -n "$quick" ] || [ -n "$charmc_only" ]; then
    :
elif [ -n "${CHARMI_CI_SKIP_TOOLING:-}" ]; then
    echo "ci.sh: CHARMI_CI_SKIP_TOOLING is set; skipping the tooling tests" >&2
else
    start lsp "lsp" uv run python tests/run_lsp.py
    if command -v bun >/dev/null 2>&1; then
        start vscode "vscode" env XDG_CACHE_HOME="$caller_xdg_cache" \
            sh -c '[ -n "$XDG_CACHE_HOME" ] || unset XDG_CACHE_HOME; cd editors/vscode && bun install --frozen-lockfile && bun run test'
    else
        echo "ci.sh: bun not found; skipping the VS Code extension tests" >&2
    fi
fi

status=0
# report NAME: wait for stage NAME, print its header and log, note its status.
report() {
    eval "wait \$pid_$1"
    rc=$(cat "$logs/$1.rc" 2>/dev/null || echo 2)
    echo "==== ci.sh: $(cat "$logs/$1.label") ($(cat "$logs/$1.secs" 2>/dev/null || echo ?) s, exit $rc) ===="
    cat "$logs/$1.log"
    if [ "$rc" -ne 0 ] && [ "$status" -eq 0 ]; then
        status=$rc
    fi
}
for name in $stages; do
    report "$name"
done

if [ -n "$charmc_later" ]; then
    start charmc_build "charmc-build" sh tools/ci_charmc.sh build
    report charmc_build
    start charmc "charmc (vs charmi0)" sh tools/ci_charmc.sh check "$logs/charmc_build.rc"
    report charmc
fi

if [ -z "$quick" ] && [ -z "$charmc_only" ]; then
    # Serial, after everything above: nothing else competes for the CPU
    # the performance tests time.
    start performance "performance (serial)" uv run --group bindgen python tests/run_tests.py --perf
    report performance
fi

echo
echo "ci.sh stage                result  seconds"
for name in $stages; do
    rc=$(cat "$logs/$name.rc" 2>/dev/null || echo 2)
    if [ "$rc" -eq 0 ]; then result=PASS; else result=FAIL; fi
    printf '  %-24s %-7s %s\n' "$(cat "$logs/$name.label")" "$result" "$(cat "$logs/$name.secs" 2>/dev/null || echo ?)"
done
if [ -n "$charmc_stages" ] && [ -z "$charmc_later" ] && [ -s "$logs/corpus.secs" ] && [ -s "$logs/charmc.secs" ]; then
    # The budget (D-487): the charmc stages may add no more wall time than the
    # corpus stage takes.  They run beside it, so what they add is how far
    # the later of them ends after the corpus stage.
    over=$(($(cat "$logs/charmc.secs") - $(cat "$logs/corpus.secs")))
    if [ "$over" -gt 0 ]; then
        echo "ci.sh: WARN: the charmc stages ended ${over} s after the corpus stage (budget D-487)"
    fi
fi
if [ -n "$quick" ]; then
    echo "ci.sh: that was the QUICK tier; the full ./ci.sh (variants, corpus-wide and performance tests, examples," \
        "tooling) runs before every commit"
fi
exit "$status"
