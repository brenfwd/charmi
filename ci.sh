#!/bin/sh
# The charmc test suite, in two tiers:
#
#   ./ci.sh            the FULL tier -- run it before every commit: the
#                      tests/run + tests/reject + tests/test corpus at -O0,
#                      every run/test case again at -O2, -Os, -g, -O2 -g and
#                      -Os -g, tests/unit, the standard library's tests at
#                      -O0 and at -O2 -g, the examples, the run programs
#                      cross-linked for aarch64 Linux / macOS (and run
#                      under qemu-user when it is installed), then the
#                      tooling tests (language server, VS Code extension),
#                      the game-server example's protocol tests (tests/minecraft),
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
# compiled once with every flag set (`charmc build|test --variants`: one
# front end, a back end per set; tests/unit/test_variants.py checks that
# the back end leaves the front end's output unchanged), and the variants
# are reported as their own list with their own count after the corpus
# (tests/run_tests.py --also-variants).  The compiles are forked from a
# process per compile.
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
# llvm-project main commit, D-500, with third_party/patches/llvm-libc applied, `cmake`,
# `ninja` and PyYAML from uv wheels, the system clang, zig's lld and kernel
# headers) takes about 100 s for both architectures at -j16 and peaks at
# 5.9 GB in its memory-capped scope (measured 2026-11-03, D-455; with the
# patches 300 s at -j6 on a busy host, D-456); it is not part of the
# default run: with no cache in $CHARMI_LLVM_LIBC_CACHE (default
# ~/.cache/charmc/llvm-libc) the stage prints why it skipped and passes;
# CHARMI_STATIC_BUILD=1 builds it first, and CHARMI_CI=1 (CI mode) makes a
# missing cache a failure by building it.  The stage also builds aws-lc: tools/awslc_build.py compiles libcrypto.a from the
# pinned source against each LLVM-libc entry (cmake, ninja and, once, the network), so
# `std.crypto` works in static builds; the stage runs every std.crypto program, the
# exit/thread/fiber programs, `charmc test std --static` (crypto modules included)
# and the game-server example and bots built `--static` (CHARMI_MC_STATIC=1).
# CHARMI_STATIC_BUILD=1 / CHARMI_CI=1 build the aws-lc entries too (a missing
# tool is then a failing stage).  The test_static.py and
# test_static_pie.py unit tests that need no libc (command lists, F0202, readers,
# the static-PIE entry's object; a fake libc) run in the unit stage; every static
# executable is a static-PIE unless `--no-pie` (phase 7f, D-503).
#
# CHARMI_CI_JOBS (default: the CPU count) scales the parallelism.  The full
# tier's job server (tests/jobserver.py) holds CHARMI_CI_JOBS tokens: every
# corpus case, tests/unit or tests/lsp shard, corpus-wide test item, cross
# build, example and the game-server example's build takes one while it runs, so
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
# `--remote=HOST:STAGE,...` (or CHARMI_CI_REMOTE=HOST:STAGE,...; the full tier
# only) runs those stages on another machine, beside the local ones
# (tools/ci_remote.sh: HEAD is pushed over ssh to HOST:charmi-ci/repo.git and
# tools/ci_remote_host.sh builds charmc there and runs `./ci.sh --only=...`);
# their logs and rows come back into this run's, the row marked @HOST.  Only
# host-independent stages go (REMOTE_OK below); a stage the remote does not
# run (no connection, the host refused -- on battery, busy for
# CHARMI_CI_REMOTE_WAIT s --, its chain build failed, the timeout) runs here
# afterwards, with a WARN in its log: never a silent skip.  A tree with
# uncommitted changes runs everything here (the remote gets the commit).
# CHARMI_SHARD_TIMES=FILE records every shard's, corpus case's, compile's,
# cross build's and example's seconds (the source of tests/run_tests.py's
# UNIT_WEIGHTS and tests/run_lsp.py's LSP_WEIGHTS).
#
# Tooling (docs/lsp.md): the language server tests, and the VS Code
# extension tests (grammar scope assertions and snapshots, grammar/lexer
# cross-check, type check, bundle, client tests) when Bun is installed.
# CHARMI_CI_SKIP_TOOLING=1 runs the compiler tests only.
cd "$(dirname "$0")" || exit 2
ORIGIN_TRUNK=origin/$(cat tools/TRUNK)  # the trunk (tools/TRUNK)
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH
export CHARMI_OFFLOAD=0  # the gate runs its tests here (tools/xcli/remote.py maybe_offload)

# The tier options (--quick, --charmc-only, --charmc-full, --bootstrap,
# --affected [BASE], --no-preflight, --cache-smoke) are taken from any
# position; every other argument passes through, in order, to tests/run_tests.py
# (or, under --bootstrap, to bootstrap/verify.sh).
quick=""; charmc_only=""; charmc_full=""; bootstrap=""; affected=""; affected_base=""; smoke=""; only=""
no_preflight=""; cache_smoke=""; sample_seed=""; cache_rotate=""; no_variants=""
remote=${CHARMI_CI_REMOTE:-}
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
        --no-preflight) no_preflight=1 ;;
        --no-variants) no_variants=1 ;;
        --cache-smoke) cache_smoke=1 ;;
        --cache-rotate) cache_rotate=1 ;;
        --sample) sample_seed=$(git rev-parse 'HEAD^{tree}') ;;
        --sample=*) sample_seed=${a#--sample=} ;;
        --affected=*) affected=1; affected_base=${a#--affected=} ;;
        --smoke) smoke=1; quick=1 ;;
        --only=*) only=$(echo "${a#--only=}" | tr ',' ' ') ;;
        --remote=*) remote=${a#--remote=} ;;
        --affected)
            affected=1
            # an optional BASE: the next argument when it names a commit
            if [ "$n" -gt 0 ] && [ "${1#-}" = "$1" ] && git rev-parse -q --verify "$1^{commit}" > /dev/null 2>&1; then
                affected_base=$1
                shift
                n=$((n - 1))
            fi
            ;;
        *) set -- "$@" "$a" ;;
    esac
done

# `--affected [BASE]` (decisions D-1479): the pre-push gate's tier.  The stages
# a change can affect run; the others print `SKIP (not affected)` in the table.
# tools/affected.py maps the changed paths (against BASE, default the
# merge-base with origin/<trunk>; committed, uncommitted and untracked) to
# stages, conservatively: a path it does not know, and any change to ci.sh,
# tools/ or the test harness, runs everything.  The cross and static
# stages narrow further by the IR-hash oracle (tools/irhash.py): with the keys
# of a post-push master run of BASE (or an ancestor) in
# ${CHARMI_IRHASH_DIR:-~/.cache/charmi-ci/irhash}/<sha>.json, a cross item whose
# program emits the same IR as when master passed it is not built again, and
# the static stage is skipped when no program's IR changed; without them every
# item runs.  `--bootstrap --affected` builds stage 2 (it must equal the wasm
# route's HEAD charmc) and skips stage 3 and the stage-2 corpus, which that equality
# and a deterministic charmc imply; it skips everything for a change that
# cannot reach charmc's build.  The post-push master run
# (tools/master_ci.sh) runs every tier in full on each new origin/<trunk>: what
# a skipped stage would have caught is found there, after landing.
# `--sample[=SEED]` (the train's gate; tools/coord/gate.sh): the corpus stage builds each case with one of the
# variant flag sets (every 8th case with all five) and --cache-smoke picks its cases by SEED, so the stage costs
# about a third as much; SEED defaults to HEAD's tree hash, so a RED reproduces with the same tree or
# `--sample=SEED` (printed below).  Unsampled runs (tools/master_ci.sh, a plain ./ci.sh) cover every case and
# variant: what the sample skipped is found there, after landing.
# `--smoke` (D-1480): the quick tier plus fmt --check, charmc's dump and tools
# goldens, the VS Code tests and the lane's own tests (GATE_TESTS="tests.unit.test_x
# NAME std.x ...": `./x test` targets, split per runner); with
# --affected, each only when the change can affect it.  It is gate.sh smoke's
# tier.  `--only=STAGE,...` (master-ci's bisect) runs just those stages.
affected_stages=""
if [ -n "$only" ]; then
    affected=1
    affected_base=HEAD
    affected_stages=$only
    echo "ci.sh: ONLY the stages $only"
elif [ -n "$affected" ]; then
    if [ -n "$charmc_only" ]; then
        echo "ci.sh: --affected goes with the full, quick or smoke tier or --bootstrap, not --charmc-only" >&2
        exit 2
    fi
    if [ -z "$affected_base" ]; then
        affected_base=$(git merge-base HEAD $ORIGIN_TRUNK 2>/dev/null) || {
            echo "ci.sh --affected: no $ORIGIN_TRUNK to diff against" >&2; exit 2; }
    fi
    affected_stages=$(python3 -I tools/affected.py --base "$affected_base" --explain 2> "${TMPDIR:-/tmp}/charmi-affected.$$") || \
        affected_stages=$(python3 -I tools/affected.py corpus/unknown)
    echo "ci.sh: AFFECTED TIER against $(git rev-parse --short "$affected_base" 2>/dev/null || echo "$affected_base"):" \
        "${affected_stages:-no stage}"
    sed -n '1,40p' "${TMPDIR:-/tmp}/charmi-affected.$$"
    rm -f "${TMPDIR:-/tmp}/charmi-affected.$$"
fi
sample_args=""
if [ -n "$sample_seed" ]; then
    sample_args="--sample-seed=$sample_seed"
    echo "ci.sh: SAMPLED (variants and cache cases chosen by seed $sample_seed; reproduce: ./ci.sh --sample=$sample_seed)"
fi
# The vendored static libraries (LLVM-libc, aws-lc, SQLite, libc++, zlib/zstd) are built once, before any stage: after
# a cache-key change a fresh host would otherwise fail most stages with F0202.  Idempotent and locked
# (tools/vendored.py, tools/cache_entry.py); the same command as `make vendored`.
echo "ci.sh: vendored libraries (host + wasm32)"
for vtargets in host wasm32-wasi; do
    uv run --group libcbuild python tools/vendored.py --targets "$vtargets" || { echo "ci.sh: vendored libraries failed" >&2; exit 2; }
done
# want NAME: whether stage NAME runs (every stage, unless --affected left it out).
want() {
    [ -z "$affected" ] && return 0
    case " $affected_stages " in *" $1 "*) return 0 ;; esac
    return 1
}

# `--bootstrap` (phase 8z item 9, decisions D-1363): the self-hosting
# bootstrap at -O2, the level of the HEAD charmc that the tests use
# (D-1872; bootstrap/verify.sh: stage 1 is the wasm route's HEAD charmc,
# D-1951, built from the checked-in wasm seed's cached stage 1; stages 2 and 3 built
# by charmc, which must be byte-identical, binaries and IR), then the corpus
# (tests/run, tests/reject, tests/test) under the stage-2 charmc, whose
# failures must be exactly tests/known_failures.txt (D-1374).  A tier of
# its own: it runs nothing else.  Every stage of bootstrap.sh is memory-capped
# and has a timeout; the corpus run uses the job server like the full tier.
# `--bootstrap --charmc-full` (the nightly's second half, D-1365) adds the -O0
# pair and the -O0 -g pair (build/bootstrap-O0, build/bootstrap-g).  It is not
# folded into `--charmc-full` itself: the two together exceed the 8G cap (D-1362).
if [ -n "$bootstrap" ]; then
    t0=$(date +%s)
    if [ -n "$affected" ] && ! want bootstrap && ! want bootstrap_full; then
        echo "bootstrap: SKIP (not affected: nothing that builds charmc changed)"
        exit 0
    fi
    stage2_only=""
    if [ -n "$affected" ] && ! want bootstrap_full && [ -z "$charmc_full" ]; then
        stage2_only=--stage2-only
    fi
    mkdir -p build
    # Stage 1 is HEAD's charmc from the wasm route (D-1951: the checked-in seed's
    # stage 1, cached host-wide, builds this tree; tests/charmc/wasm_build.py, the
    # charmc the tests use): stage 2, HEAD built by HEAD, must equal it.
    uv run python tests/charmc/wasm_build.py > build/wasm-head.log 2>&1
    brc=$?
    cat build/wasm-head.log
    head_cc=$(sed -n 's/^wasm: HEAD charmc //p' build/wasm-head.log | tail -1)
    if [ "$brc" -eq 0 ] && [ -n "$head_cc" ]; then
        sh bootstrap/verify.sh --level O2 --stage1 "$head_cc" $stage2_only "$@"
        brc=$?
        if [ "$brc" -eq 0 ] && ! cmp -s "$head_cc" build/bootstrap/stage2/charmc; then
            # The wasm route's HEAD charmc is HEAD's source compiled by the seed's codegen, stage 2
            # the same source compiled by HEAD's: they differ whenever a change since the seed's
            # commit alters the code charmc makes of itself (D-3320).  The fixed point is still
            # checked: stage 2 == stage 3 (both HEAD's codegen), so stage 3 and the stage-2 corpus
            # are no longer implied and run here; the next seed refresh restores the equality
            # (decision bootstrap-codegen-shift).
            echo "bootstrap: NOTE: HEAD's charmc from the wasm route differs from stage 2: charmc's code for" \
                "itself changed since the seed's commit; stage 2 == stage 3 and the stage-2 corpus decide;" \
                "refresh the seed (skill charmi-seed)"
            if [ -n "$stage2_only" ]; then
                stage2_only=""
                sh bootstrap/verify.sh --level O2 --stage1 "$head_cc" "$@"
                brc=$?
            fi
        fi
    else
        brc=1
    fi
    crc="not run"  # the stage-2 corpus runs only after a good bootstrap
    if [ "$brc" -eq 0 ] && [ -n "$stage2_only" ]; then
        # stage 2 == the wasm route's HEAD charmc, so stage 3 (stage 2 building the same
        # sources) is that build again, and the stage-2 corpus is the full tier's
        # corpus stage, run with the same binary (D-1479); the master run does both.
        echo "bootstrap: stage 2 == the wasm route's HEAD charmc; stage 3 and the stage-2 corpus: SKIP (implied;" \
            "the post-push master run builds them)"
        crc=0
    elif [ "$brc" -eq 0 ]; then
        uv run python tests/charmc/bootstrap_corpus.py build/bootstrap/stage2/charmc
        crc=$?
    fi
    echo
    cat build/bootstrap/report.txt 2>/dev/null
    if [ -n "$charmc_full" ] && [ "$brc" -eq 0 ]; then
        sh bootstrap/verify.sh --level O0 --stage1 "$head_cc" --out build/bootstrap-O0 "$@" || brc=$?
        sh bootstrap/verify.sh --level O0 -g --stage1 "$head_cc" --out build/bootstrap-g "$@" || brc=$?
        cat build/bootstrap-O0/report.txt build/bootstrap-g/report.txt 2>/dev/null
    fi
    if [ "$brc" -eq 0 ] && [ "$crc" = 0 ]; then
        echo "bootstrap: PASS ($(($(date +%s) - t0)) s)"
        exit 0
    fi
    echo "bootstrap: FAIL (bootstrap exit $brc, stage-2 corpus exit $crc; $(($(date +%s) - t0)) s)"
    exit 1
fi

# `--charmc-only` (Phase 8 lanes, 2026-11-07): for a change that touches only
# charmc/, tests/charmc/, docs/ and the charmc unit tests, every stage that
# only exercises the seed and std would re-prove unchanged code.  This tier runs the charmc stages, the
# charmc unit tests and fmt --check, and refuses (exit 2) when the branch or
# the working tree changes anything else: those changes need the full tier.
# master still gets a full run after each charmc push (the coordinator's).
if [ -n "$charmc_only" ]; then
    base=$(git merge-base HEAD $ORIGIN_TRUNK 2>/dev/null) || { echo "ci.sh --charmc-only: no $ORIGIN_TRUNK to diff against" >&2; exit 2; }
    outside=$( { git diff --name-only "$base"; git diff --name-only HEAD; git ls-files --others --exclude-standard; } \
        | sort -u | grep -v -E '^(charmc/|tests/charmc/|docs/)' )
    if [ -n "$outside" ]; then
        echo "ci.sh --charmc-only: these changes are outside charmc/, tests/charmc/ and docs/; run the full ./ci.sh:" >&2
        echo "$outside" | sed 's/^/  /' >&2
        exit 2
    fi
    echo "ci.sh: CHARMC-ONLY TIER: charmc-build, charmc, charmc unit tests, fmt --check"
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
elif [ -n "$smoke" ]; then
    :  # its own `charmc goldens` stage
elif [ -n "$quick" ]; then
    [ "${CHARMI_CI_CHARMC:-}" = "1" ] && charmc_stages=1
else
    [ "${CHARMI_CI_CHARMC:-}" = "0" ] || charmc_stages=1
fi
if [ -n "$smoke" ]; then
    echo "ci.sh: SMOKE TIER (--smoke): the quick tier, fmt --check, charmc's goldens, vscode and GATE_TESTS" \
        "(D-1480); the full tier runs on master after the push"
    CHARMI_QUICK=1
    export CHARMI_QUICK
elif [ -n "$quick" ]; then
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
remote_pid=""
# (an early exit stops the remote run's driver and its ssh, which ends the remote side's output)
trap '[ -z "$remote_pid" ] || kill $(descendants "$remote_pid") "$remote_pid" 2>/dev/null; rm -rf "$logs"' EXIT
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
# unfinished_report: on an interrupt (the gate's `timeout` sends TERM), name each
# stage still running, with the end of its log and its processes, before the
# logs are removed: otherwise a hung stage leaves no trace (queue train
# ffe52282e, 2026-11-23: an hour idle, then full=124 and nothing to read).
unfinished_report() {
    for name in $stages; do
        [ ! -s "$logs/$name.rc" ] || continue
        echo "==== ci.sh: UNFINISHED $(cat "$logs/$name.label" 2>/dev/null) (stopped; the end of its log) ===="
        tail -n 40 "$logs/$name.log" 2>/dev/null
        eval "pid=\${pid_$name:-}"
        [ -n "$pid" ] || continue
        # shellcheck disable=SC2046
        ps -o pid=,stat=,etime=,time=,rss=,wchan:20=,args= -p "$(echo "$pid" $(descendants "$pid") | tr ' ' ',')" \
            2>/dev/null | cut -c1-240
    done
}
stop_all() {
    trap '' INT TERM
    unfinished_report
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
# libclang wheel `charmc bindgen` needs; phase 6b, decisions D-340): its
# tests (tests/unit/test_bindgen.py, the `// c-bindgen:` run tests) are
# skipped only when CHARMI_SKIP_BINDGEN=1 is set.
uv run --group bindgen python -c "" || exit 2

# charmc's build cache (phase 7c, decisions D-286, D-440) lives below
# $XDG_CACHE_HOME: this run gets an empty one of its own, shared by its
# stages and removed with the logs.  uv keeps its own cache, and the
# VS Code stage (Bun) runs with the caller's XDG_CACHE_HOME.
UV_CACHE_DIR=${UV_CACHE_DIR:-$(uv cache dir)}
export UV_CACHE_DIR
caller_xdg_cache=${XDG_CACHE_HOME-}
# The WASI SDK is installed below the caller's cache (tools/wasi_sdk.py); found by $XDG_CACHE_HOME it vanished with the
# override below, and the cross stage's wasm corpus skipped silently in every gate and master run (2026-11-15).
if [ -z "${CHARMI_WASI_SDK:-}" ] && [ -x "${caller_xdg_cache:-$HOME/.cache}/charmc/wasi-sdk/bin/clang" ]; then
    CHARMI_WASI_SDK=${caller_xdg_cache:-$HOME/.cache}/charmc/wasi-sdk
    export CHARMI_WASI_SDK
fi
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

# The wasm route's stage 1 and HEAD builds (D-1951): the host's shared
# directories (~/.cache/charmi-chain keeps its historical name), which (like
# zig's cache) would otherwise be below this run's private XDG_CACHE_HOME and so
# rebuilt by every run (D-1480).
if [ -z "${CHARMI_WASM_STAGE1_CACHE:-}" ]; then
    CHARMI_WASM_STAGE1_CACHE=${caller_xdg_cache:-$HOME/.cache}/charmi-chain/wasm-stage1
    export CHARMI_WASM_STAGE1_CACHE
fi
if [ -z "${CHARMI_WASM_HEAD:-}" ]; then
    CHARMI_WASM_HEAD=${caller_xdg_cache:-$HOME/.cache}/charmi-chain/wasm-head
    export CHARMI_WASM_HEAD
fi

# The LLVM-libc cache (phase 7d): the compiler and the tests look in
# $CHARMI_LLVM_LIBC_CACHE, which (like zig's) would otherwise be below this
# run's private XDG_CACHE_HOME and so always empty.
if [ -z "${CHARMI_LLVM_LIBC_CACHE:-}" ]; then
    CHARMI_LLVM_LIBC_CACHE=${caller_xdg_cache:-$HOME/.cache}/charmc/llvm-libc
    export CHARMI_LLVM_LIBC_CACHE
fi

# The full tier's job server (tests/jobserver.py): CHARMI_CI_JOBS tokens in
# a named pipe that this shell keeps open.  Every corpus case, test shard,
# corpus-wide item, cross build, example and the game-server example's build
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

# scaled N: a wall-clock hang timeout of N seconds times CHARMI_TIMEOUT_SCALE (at least 1; D-1478)
scaled() { awk -v s="${CHARMI_TIMEOUT_SCALE:-1}" -v n="$1" 'BEGIN { if (s + 0 < 1) s = 1; print int(n * s) }'; }

# fmt_check: `charmc fmt --check` over the formatted trees (phase 5.2,
# D-311; charmc's formatter since D-1418, the charmc-only files included).
FMT_TREES="std pkg examples tests/run tests/reject tests/test tests/fmt charmc docs/by-example"
fmt_check() {
    # charmc's formatter (D-1418): HEAD's charmc, the wasm route's ($CHARMC) or, in the
    # charmc-only tier, the charmc-build stage's once it has finished.
    if [ -z "${CHARMC:-}" ]; then
        waited=0
        while [ ! -s "$logs/charmc_build.rc" ] && [ "$waited" -lt "$(scaled 3600)" ]; do sleep 2; waited=$((waited + 2)); done
        if [ "$(cat "$logs/charmc_build.rc" 2>/dev/null)" != "0" ]; then
            echo "fmt: FAIL: no charmc to format with (the charmc-build stage failed)"
            return 1
        fi
        CHARMC=$(uv run python tests/compiler.py)
    fi
    # shellcheck disable=SC2086
    "$CHARMC" fmt --check $FMT_TREES
}

# lane_tests: GATE_TESTS with `./x test`'s splitter (tools/xcli/build.py split_test_targets): charmc in-file test
# files, std modules, unittest modules and corpus names (tests/run_tests.py -k NAME) each with their runner, against
# the gate's $CHARMC; a target that selects no test fails the stage.
lane_tests() {
    # shellcheck disable=SC2086
    ./x test $GATE_TESTS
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
        secs=$(($(date +%s) - t0))
        [ ! -s "$logs/$name.rsecs" ] || secs=$(cat "$logs/$name.rsecs")  # a remote stage's own (remote_stage)
        echo "$secs" > "$logs/$name.secs"
    ) &
    eval "pid_$name=$!"
    if [ "$jobs" -eq 1 ]; then
        wait $!
    fi
}

# maybe_start NAME LABEL COMMAND...: `start`, or, when --affected leaves the
# stage out, a row `SKIP (not affected)` in the table.
maybe_start() {
    case " $remote_stages " in
        *" $1 "*) start "$1" "$2" remote_stage "$@"; return ;;
    esac
    if want "$1"; then
        start "$@"
        return
    fi
    stages="$stages $1"
    echo "$2" > "$logs/$1.label"
    echo "not affected" > "$logs/$1.skip"
    echo "SKIP (not affected by the change against $affected_base)" > "$logs/$1.log"
    echo 0 > "$logs/$1.rc"
    echo 0 > "$logs/$1.secs"
}

# The remote stages (--remote, above): started first, so the remote's own chain
# build overlaps this one.
REMOTE_OK="corpus cache_twice std std_opt examples game_server game_server_load fmt lsp vscode performance"
remote_host=""; remote_stages=""
if [ -n "$remote" ] && [ -z "$quick" ] && [ -z "$charmc_only" ]; then
    remote_host=${remote%%:*}
    for s in $(echo "${remote#*:}" | tr ',' ' '); do
        case " $REMOTE_OK " in
            *" $s "*) want "$s" && remote_stages="$remote_stages $s" ;;
            *) echo "ci.sh: --remote: $s is not offloaded (only $REMOTE_OK run remotely)" ;;
        esac
    done
    if [ -n "$remote_stages" ] && [ -n "$(git status --porcelain --untracked-files=no)" ]; then
        echo "ci.sh: --remote: uncommitted changes; every stage runs here (the remote gets HEAD's commit)"
        remote_stages=""
    fi
    if [ -n "$remote_stages" ]; then
        CHARMI_CI_REMOTE_TIMEOUT=${CHARMI_CI_REMOTE_TIMEOUT:-$(( $(scaled 3600) + 600 ))}
        export CHARMI_CI_REMOTE_TIMEOUT
        echo "ci.sh: REMOTE:$remote_stages on $remote_host (tools/ci_remote.sh)"
        sh tools/ci_remote.sh "$remote_host" "$(echo $remote_stages | tr ' ' ',')" "$logs/remote" &
        remote_pid=$!
    fi
fi
# remote_stage NAME LABEL COMMAND...: stage NAME's log and status from the remote run; COMMAND (here) when the
# remote did not run it.
remote_stage() {
    waited=0
    # (the driver writes done in every case; this bound only covers a driver that died: its connect, push and run)
    while [ ! -e "$logs/remote/done" ] && [ "$waited" -lt "$((CHARMI_CI_REMOTE_TIMEOUT + 1200))" ]; do
        sleep 5; waited=$((waited + 5))
    done
    hdr=$(grep -m1 -F "==== ci.sh: $2 (" "$logs/remote/out" 2>/dev/null)
    awk -v h="==== ci.sh: $2 (" 'index($0, h) == 1 { on = 1; next }
        on && (/^==== ci.sh: / || /^ci.sh stage /) { exit } on' "$logs/remote/out" > "$logs/$1.rlog" 2>/dev/null
    # (a stage the remote's --only left out has a SKIP row of its own: not run there)
    if [ -n "$hdr" ] && ! grep -q '^SKIP (not affected' "$logs/$1.rlog"; then
        echo "ci-remote: run on $remote_host"
        cat "$logs/$1.rlog"
        echo "$hdr" | sed -n 's/.*(\([0-9]*\) s, exit [0-9]*) ====$/\1/p' > "$logs/$1.rsecs"
        echo "@$remote_host" > "$logs/$1.where"
        return "$(echo "$hdr" | sed -n 's/.* s, exit \([0-9]*\)) ====$/\1/p')"
    fi
    echo "ci-remote: WARN: $remote_host did not run this stage" \
        "($(cat "$logs/remote/status" 2>/dev/null || echo "no answer after $waited s")); running it here"
    sed 's/^/ci-remote: | /' "$logs/remote/out" 2>/dev/null | tail -15
    echo "(here: $remote_host did not run it)" > "$logs/$1.where"
    shift 2
    "$@"
}

# Fail-fast preflight (tools/preflight.py, D-2481): tracked scratch/* files,
# fmt --check with an already-cached compiler, and $STAGE1 check when charmc/ or
# std/ changed without refreshing the wasm seed -- before spending
# minutes on wasm_build.py or parallel stages.
if [ -z "$no_preflight" ] && [ -z "$only" ]; then
    if ! python3 -I tools/preflight.py ${affected_base:+--base "$affected_base"}; then
        echo "ci.sh: FAIL: preflight failed (pass --no-preflight to bypass)"
        exit 1
    fi
fi

# charmc is the compiler (D-1374): HEAD's charmc from the wasm route (D-1951:
# the checked-in wasm seed's stage 1, cached host-wide, builds this tree; the
# result is cached host-wide by the tree's hash), before any stage that
# compiles Charmi.  tests/run_tests.py and the std stages use it.
if [ -z "$charmc_only" ]; then
    t0_chain=$(date +%s)
    if ! uv run python tests/charmc/wasm_build.py > "$logs/chain.log" 2>&1; then
        cat "$logs/chain.log"
        echo "ci.sh: FAIL: the wasm route did not build charmc"
        exit 1
    fi
    CHARMC=$(uv run python tests/compiler.py)
    export CHARMC
    echo "ci.sh: charmc from the wasm route ($(($(date +%s) - t0_chain)) s): $CHARMC"
fi

# A $CHARMC that is not an executable would fail every stage on its own, one by one: fail once, here.
if [ -n "${CHARMC:-}" ] && [ ! -x "$CHARMC" ]; then
    echo "ci.sh: FAIL: no charmc at $CHARMC: set CHARMC or run ./x dev"
    exit 1
fi


# The IR-hash oracle (tools/irhash.py, D-1479).  Under --affected, with a
# master run's published keys for BASE or an ancestor, this tree's keys are
# computed beside the stages (one host -O0 compile per program, with job
# tokens); the cross stage then builds only the items whose key changed (or
# that master did not pass) and the static stage runs only when some
# program's key changed.  CHARMI_IRHASH_PUBLISH=FILE (tools/master_ci.sh's
# full run) computes the keys too and, at the end, writes them with this
# run's cross and static results to FILE.
irhash_master=""
irhash_keys=""
if [ -z "$quick" ] && [ -z "$charmc_only" ]; then
    if [ -n "$affected" ] && [ -z "$only" ] && { want cross || want static; }; then
        irhash_master=$(python3 -I tools/irhash.py find "$affected_base" 2>/dev/null)
        if [ -n "$irhash_master" ]; then
            echo "ci.sh: IR-hash oracle: master's keys $irhash_master"
        else
            echo "ci.sh: IR-hash oracle: no published master keys for $affected_base or its ancestors;" \
                "the cross and static stages run in full"
        fi
    fi
    if [ -n "$irhash_master" ] || [ -n "${CHARMI_IRHASH_PUBLISH:-}" ]; then
        irhash_keys=$logs/irkeys.json
        ( uv run python tools/irhash.py keys --out "$irhash_keys" > "$logs/irkeys.log" 2>&1 \
            || touch "$irhash_keys.failed" ) &
    fi
fi

# static_stage: tools/ci_static.sh, unless the oracle finds no program whose
# IR changed since master's run passed the stage.
static_stage() {
    if [ -n "$irhash_master" ] && python3 -I tools/irhash.py static-verdict --master "$irhash_master" \
            --keys "$irhash_keys"; then
        echo "CI-SKIP: IR unchanged vs master (tools/irhash.py)"
        return 0
    fi
    sh tools/ci_static.sh
}

# The cross stage first (D-1479): its items (every run program built for
# three targets) take job tokens at the shards' priority, so it is no longer
# the tail it was when it only took the tokens nobody waited for.
# Phase 6h (decisions D-386): every run program linked for aarch64 Linux
# and aarch64 macOS by `zig cc`, and the aarch64 Linux ones run under
# qemu-user (each part skipped, saying so, when its tool is missing); and
# every run program built for wasm32-wasi and run under a WASI runtime
# (tests/unit/test_wasm.py, D-1947; skipped without the WASI SDK).  Then, in
# the same process (one at a time, so its 3 GB never adds to the corpus's),
# SeedStackTests: P0202's bound of the wasm seed's entry against STACK_BUDGET,
# which regrew unseen while no stage ran it (D-3230).
if [ -z "$quick" ] && [ -z "$charmc_only" ]; then
    maybe_start cross "cross (aarch64 Linux + macOS, wasm32-wasi)" env CHARMI_TEST_PROCS="${CHARMI_CROSS_PROCS:-$half}" \
        ${irhash_master:+CHARMI_IRHASH_MASTER=$irhash_master CHARMI_IRHASH_KEYS=$irhash_keys} \
        ${CHARMI_IRHASH_PUBLISH:+CHARMI_IRHASH_RECORD=$logs/cross.record} \
        uv run python -m unittest tests.unit.test_cross.CorpusTests tests.unit.test_wasm.WasmCorpusTests \
        tests.unit.test_wasm.SeedStackTests
fi
# The charmc stages, at t=0 in every tier.  HEAD's charmc is built
# above, so charmc-build only finds it in the cache; the charmc stage (charmc's
# test blocks, one compile of about 2.8 GB, then the curated dump goldens with job
# tokens) runs beside the other stages: measured 2026-11-11, the full tier
# with it stays inside one MemoryMax=8G scope at CHARMI_CI_JOBS=8 (D-1479;
# D-1362 had run it after the parallel stages when charmc-build was a 6.2 GB
# seed build).
if [ -n "$charmc_stages" ] && want charmc; then
    start charmc_build "charmc-build" sh tools/ci_charmc.sh build
    if [ -n "$charmc_only" ] || [ -n "$quick" ]; then
        start charmc "charmc" sh tools/ci_charmc.sh check "$logs/charmc_build.rc"
    else
        start charmc "charmc" env CHARMI_CHARMC_FULL_TIER=1 sh tools/ci_charmc.sh check "$logs/charmc_build.rc"
    fi
elif [ -n "$charmc_stages" ]; then
    maybe_start charmc "charmc" true
fi
if [ -n "$charmc_only" ]; then
    start charmc_unit "charmc unit tests" uv run python -m unittest tests.unit.test_charmc_support
    start fmt "fmt --check" fmt_check
elif [ -n "$quick" ]; then
    maybe_start corpus "corpus + unit (quick)" uv run --group bindgen python tests/run_tests.py --unit -j "$jobs" "$@"
    maybe_start std "std -O0" "$CHARMC" test std
    # The first-party packages' own `test` blocks (pkg/, D-XXXX packages).
    maybe_start pkg "pkg -O0" "$CHARMC" test pkg/web
    # Phase 8a (D-479): only whether the pinned LLVM is there (a skip passes).
    maybe_start llvm "llvm --check" sh tools/ci_llvm.sh --quick
    if [ -n "$smoke" ]; then
        # The checks gates failed on most: stale generated files (D-1480).
        maybe_start fmt "fmt --check" fmt_check
        maybe_start charmc "charmc goldens" sh -c 'uv run python tests/charmc/golden.py && uv run python tests/charmc/tooling.py'
        if command -v bun >/dev/null 2>&1; then
            maybe_start vscode "vscode" env XDG_CACHE_HOME="$caller_xdg_cache" \
                sh -c '[ -n "$XDG_CACHE_HOME" ] || unset XDG_CACHE_HOME; uv run python editors/vscode/scripts/bundle_server.py --from-seed && cd editors/vscode && bun install --frozen-lockfile && bun run test'
        fi
        if [ -n "${GATE_TESTS:-}" ]; then
            start lane_tests "the lane's tests (GATE_TESTS)" lane_tests
        fi
    fi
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
    # `--no-variants` (master-ci's fast tier): the default build only; the full tier covers the variants.
    variants="-O2;-Os;-g;-O2 -g;-Os -g"
    [ -z "$no_variants" ] || variants=""
    maybe_start corpus "corpus + variants + unit" env CHARMI_PERF=skip CHARMI_CROSS=skip CHARMI_STATIC=skip \
        CHARMI_FRONT_DIGESTS=corpus \
        CHARMI_TRAP_AUDIT=corpus uv run --group bindgen python tests/run_tests.py --unit \
        ${variants:+--also-variants="$variants"} ${variants:+--check-front-unchanged} --trap-audit $sample_args -j "$jobs" "$@"
    # Phase 7c (decisions D-440, D-2485), back with charmc's build cache (phase 12a): every run, reject and test case
    # judged twice, the second build from the build cache (spec 8.7), at -O0 (plus one run case with -g).  Under
    # --affected, when no cache/driver/harness file changed, --cache-smoke exercises ~32 representative cases + remote
    # leg; master-ci always runs full --cache-twice.
    cache_flag=--cache-twice
    if [ -n "$cache_smoke" ]; then
        cache_flag=--cache-smoke
    elif [ -n "$affected" ] && [ -z "$only" ] && [ "${CHARMI_CACHE_FULL:-}" != "1" ] && \
            [ "$(python3 -I tools/affected.py --cache-mode --base "$affected_base" 2>/dev/null)" = "smoke" ]; then
        cache_flag=--cache-smoke
    fi
    # --cache-rotate (master-ci's default; CHARMI_CACHE_FULL=1 overrides): one case in 4, picked by
    # the HEAD tree hash, plus the cases the HEAD commit (its first parent's diff) touched; the rest rotate in
    # on later commits.  Costs a quarter of the full run, which dominated master-ci's wall time.
    cache_args=$sample_args
    if [ "$cache_flag" = --cache-twice ] && [ -n "$cache_rotate" ] && [ "${CHARMI_CACHE_FULL:-}" != "1" ]; then
        cache_args="$cache_args --sample-seed=$(git rev-parse 'HEAD^{tree}') --cache-sample-every=4"
        cache_args="$cache_args --touched-since=$(git rev-parse -q --verify 'HEAD^1' || echo HEAD)"
        echo "ci.sh: cache-twice ROTATES (1 case in 4 plus the HEAD commit's cases; CHARMI_CACHE_FULL=1 runs all)"
    elif [ "$cache_flag" = --cache-smoke ] && [ -n "$affected_base" ]; then
        cache_args="$cache_args --touched-since=$affected_base"
    fi
    maybe_start cache_twice "build cache (--cache-twice)" uv run python tests/run_tests.py "$cache_flag" $cache_args -j "$jobs"
    # (The cross stage started first, above.)
    # The standard library's own `test` blocks (phase 5a, decisions D-217).
    # Phase 7d (decisions D-453): static executables against LLVM-libc; skips,
    # saying so, until tools/llvm_libc_build.py has filled the cache.  The unit
    # stage skips the tests that need it (CHARMI_STATIC=skip).
    maybe_start static "static (LLVM-libc)" static_stage
    maybe_start std "std -O0" "$CHARMC" test std
    maybe_start std_opt "std -O2 -g" "$CHARMC" test std -O2 -g
    maybe_start pkg "pkg -O0" "$CHARMC" test pkg/web
    maybe_start examples "examples" uv run python examples/check.py
    # Phase 6.1 (decisions D-409, D-422): examples/minecraft driven by its
    # independent Python client and fuzzer (tests/minecraft); the server is
    # built once (-O2 --leak-check, about 15 s), the tests take about 55 s.
    # The load test (10 bots for 20 s, the bots built the same way) runs
    # beside them as a stage of its own.
    maybe_start game_server "game server" uv run python -m unittest discover -s tests/minecraft -p 'test_[!l]*.py'
    maybe_start game_server_load "game server load" uv run python -m unittest discover -s tests/minecraft -p test_load.py
    # The canonical layout (phase 5.2, decisions D-311, D-316): std, the
    # examples, the test corpus and the formatter's goldens are fixed
    # points.  Explicit trees only, so scratch directories (tests/review/,
    # tests/out/) are never walked.
    maybe_start fmt "fmt --check" fmt_check
    # Phase 8a (D-479): std.llvm against the pinned LLVM 22.1 (skipped, and
    # passing, without it; tools/ci_llvm.sh).
    maybe_start llvm "llvm (std.llvm)" sh tools/ci_llvm.sh ${charmc_full:+--full}
fi

if [ -n "$quick" ] || [ -n "$charmc_only" ]; then
    :
elif [ -n "${CHARMI_CI_SKIP_TOOLING:-}" ]; then
    echo "ci.sh: CHARMI_CI_SKIP_TOOLING is set; skipping the tooling tests" >&2
else
    maybe_start lsp "lsp" uv run python tests/run_lsp.py
    if command -v bun >/dev/null 2>&1; then
        maybe_start vscode "vscode" env XDG_CACHE_HOME="$caller_xdg_cache" \
            sh -c '[ -n "$XDG_CACHE_HOME" ] || unset XDG_CACHE_HOME; uv run python editors/vscode/scripts/bundle_server.py --from-seed && cd editors/vscode && bun install --frozen-lockfile && bun run test'
    else
        echo "ci.sh: bun not found; skipping the VS Code extension tests" >&2
    fi
fi

status=0
# report NAME: wait for stage NAME, print its header and log, note its status.
report() {
    eval "pid=\${pid_$1:-}"
    [ -z "$pid" ] || wait "$pid"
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

if [ -z "$quick" ] && [ -z "$charmc_only" ]; then
    # Serial, after everything above: nothing else competes for the CPU
    # the performance tests time.
    maybe_start performance "performance (serial)" uv run --group bindgen python tests/run_tests.py --perf
    report performance
fi

if [ -n "${CHARMI_IRHASH_PUBLISH:-}" ] && [ -n "$irhash_keys" ]; then
    # tools/master_ci.sh: this run's keys and results for later --affected runs
    wait
    if [ -s "$irhash_keys" ] && [ -s "$logs/cross.rc" ]; then
        python3 -I tools/irhash.py publish --keys "$irhash_keys" --cross-record "$logs/cross.record" \
            --static-rc "$(cat "$logs/static.rc" 2>/dev/null || echo 1)" --sha "$(git rev-parse HEAD)" \
            --out "$CHARMI_IRHASH_PUBLISH" || echo "ci.sh: WARN: the IR keys were not published"
    else
        echo "ci.sh: WARN: no IR keys to publish ($(tail -3 "$logs/irkeys.log" 2>/dev/null))"
    fi
fi

echo
echo "ci.sh stage                result  seconds"
for name in $stages; do
    rc=$(cat "$logs/$name.rc" 2>/dev/null || echo 2)
    label=$(cat "$logs/$name.label")
    if [ -s "$logs/$name.skip" ]; then
        printf '  %-24s SKIP (%s)\n' "$label" "$(cat "$logs/$name.skip")"
        continue
    fi
    why=$(sed -n 's/^CI-SKIP: //p' "$logs/$name.log" 2>/dev/null | head -1)
    where=$(cat "$logs/$name.where" 2>/dev/null)
    where=${where:+ $where}  # a remote stage's host (--remote)
    if [ "$rc" -eq 0 ] && [ -n "$why" ]; then
        printf '  %-24s SKIP (%s) %s%s\n' "$label" "$why" "$(cat "$logs/$name.secs" 2>/dev/null || echo ?)" "$where"
        continue
    fi
    if [ "$rc" -eq 0 ]; then result=PASS; else result=FAIL; fi
    printf '  %-24s %-7s %s%s\n' "$label" "$result" "$(cat "$logs/$name.secs" 2>/dev/null || echo ?)" "$where"
done
if [ -n "$charmc_stages" ] && [ -s "$logs/corpus.secs" ] && [ -s "$logs/charmc.secs" ] && \
        [ ! -e "$logs/corpus.skip" ] && [ ! -e "$logs/charmc.skip" ]; then
    # The budget (D-487): the charmc stages may add no more wall time than the
    # corpus stage takes.  They run beside it, so what they add is how far
    # the later of them ends after the corpus stage.
    over=$(($(cat "$logs/charmc.secs") - $(cat "$logs/corpus.secs")))
    if [ "$over" -gt 0 ]; then
        echo "ci.sh: WARN: the charmc stages ended ${over} s after the corpus stage (budget D-487)"
    fi
fi
if [ -n "$quick" ] && [ -z "$smoke" ]; then
    echo "ci.sh: that was the QUICK tier; the full ./ci.sh (variants, corpus-wide and performance tests, examples," \
        "tooling) runs before every commit"
fi
exit "$status"
