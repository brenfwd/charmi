#!/bin/sh
# gate.sh [full|smoke|co|rebase] [PREV_GATE_OUTPUT] [--no-preflight]
# Portable pre-merge gate:
#   full    ./ci.sh --affected + ./ci.sh --bootstrap --affected in two memory-capped scopes
#   smoke   ./ci.sh --smoke --affected + ./ci.sh --bootstrap --affected (refused when tools/affected.py --gate == full)
#   co      ./ci.sh --charmc-only + ./ci.sh --bootstrap
#   rebase  ./ci.sh --quick + ./ci.sh --bootstrap when patch IDs match PREV_GATE_OUTPUT
# no -e: a=$? and b=$? keep the stages' statuses, and the gate states its verdict itself (VERIFY line, exit codes 1-4)
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH
. "$S/lib.sh"
. "$S/trunk.sh"

no_preflight=${CHARMI_NO_PREFLIGHT:-}
pos1=""
pos2=""
for a in "$@"; do
    case "$a" in
        --no-preflight) no_preflight=1 ;;
        *)
            if [ -z "$pos1" ]; then pos1=$a; else pos2=$a; fi
            ;;
    esac
done
mode=${pos1:-full}
prev_arg=$pos2

if [ -n "${LANE:-}" ] && [ -d "${CHARMI_SOURCE_ROOT:-/home/user/source}/charmi-$LANE" ]; then
    W="${CHARMI_SOURCE_ROOT:-/home/user/source}/charmi-$LANE"
else
    W=$(git rev-parse --show-toplevel) || { echo "gate.sh: set LANE or run inside a git worktree" >&2; exit 2; }
    LANE=${LANE:-$(basename "$W" | sed 's/^charmi-//')}
fi
L=${CHARMI_GATE_LOG_DIR:-$HOME/.cache/charmi-tmp/$LANE}
mkdir -p "$L" "$HOME/.cache/charmi-tmp"
cd "$W" || exit 2

# a failed fetch only warns here (a docs-only change needs no fresh master); line "git fetch -q origin || exit 2" below
# refuses every gate on one
git fetch -q origin 2>/dev/null || echo "gate.sh: warning: git fetch origin failed; $ORIGIN_TRUNK may be stale" >&2
docs_only=0
mb=$(git merge-base HEAD $ORIGIN_TRUNK 2>/dev/null || true)  # no merge base: not docs-only, the gate runs
# No change at all is docs-only too: nothing to gate, so no wait for the gate lock.  The queue's eviction bisect
# probes origin/<trunk> alone through this gate; that probe waited 96 min on the lock to print "no CI" (2026-11-25).
if [ -n "$mb" ] && [ -z "$(ci_paths "$mb" HEAD)" ]; then
    docs_only=1
fi

if [ "$docs_only" != 1 ] && command -v flock >/dev/null 2>&1; then
    while :; do
        if [ -s "$HOME/.cache/charmi-tmp/gate.only" ] && ! grep -qx "$LANE" "$HOME/.cache/charmi-tmp/gate.only"; then
            sleep 20; continue
        fi
        # master-ci waits for both slots (tools/master_ci.sh take_slots touches this every 30 s): start no gate meanwhile
        w="$HOME/.cache/charmi-tmp/master-ci/waiting"
        if [ -e "$w" ] && [ -n "$(find "$w" -mmin -10 2>/dev/null)" ]; then
            sleep 20; continue
        fi
        if [ "$mode" = smoke ]; then
            exec 9>"$HOME/.cache/charmi-tmp/gate.lock";       flock -n 9 && break
            exec 9>"$HOME/.cache/charmi-tmp/gate-smoke.lock"; flock -n 9 && break
        else
            exec 9>"$HOME/.cache/charmi-tmp/gate.lock"
            if flock -n 9; then
                exec 6>"$HOME/.cache/charmi-tmp/gate-smoke.lock"
                flock 6
                break
            fi
        fi
        sleep 20
    done
fi

git fetch -q origin || exit 2
if [ "$(git merge-base HEAD $ORIGIN_TRUNK)" != "$(git rev-parse $ORIGIN_TRUNK)" ] \
        && [ -z "$(git status --porcelain --untracked-files=no)" ]; then
    sh "$S/rebase_auto.sh" || true
fi

base=$(git rev-parse $ORIGIN_TRUNK)
if [ "$(git merge-base HEAD $ORIGIN_TRUNK)" != "$base" ]; then
    echo "GATE REFUSED: HEAD is not rebased on $ORIGIN_TRUNK ($base); run ./x rebase first"
    exit 3
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "GATE REFUSED: uncommitted changes; commit first"
    exit 3
fi

# Auto-assign any docs/decisions/unassigned/*.md notes before computing HEAD/PATCHES.
if [ -d docs/decisions/unassigned ] && [ -f "$S/decisions.py" ]; then
    if python3 -I "$S/decisions.py" --root "$W" assign --commit > "$L/g-decisions.log" 2>&1; then
        grep -q '^decisions: docs/' "$L/g-decisions.log" && cat "$L/g-decisions.log"
    fi
fi

head=$(git rev-parse HEAD)
patches=$(git format-patch -q --stdout "$base..$head" | git patch-id --stable | awk '{print $1}' | sha256sum | cut -c1-16)
changed=$(git diff --name-only "$base" "$head")
if [ -z "$(ci_paths "$base" "$head")" ]; then
    if [ -z "$no_preflight" ] && [ -f tools/preflight.py ]; then
        python3 -I tools/preflight.py --base "$base" --skip-fmt --skip-seed || { echo "VERIFY docs=1 bootstrap=1 (preflight failed)"; exit 1; }
    fi
    echo "BASE $base"; echo "HEAD $head"; echo "PATCHES $patches"; echo "VERIFY docs=0 bootstrap=0 0 s (docs only: no CI)"
    exit 0
fi

# Unified gate requirement (tools/affected.py --gate).
if [ -f tools/affected.py ] && python3 -I tools/affected.py --help 2>&1 | grep -q -- '--head'; then
    needed=$(python3 -I tools/affected.py --gate --base "$base" --head "$head" 2> "$L/g-needed.txt")
else
    needed=full
    echo "  tools/affected.py predates --head: full gate" > "$L/g-needed.txt"
fi
if [ "$mode" = smoke ] && [ "$needed" != smoke ]; then
    echo "GATE REFUSED: this change needs the full gate (./x gate full):"
    cat "$L/g-needed.txt"
    exit 3
fi

# Fail-fast preflight (~10s: tracked scratch/*, fmt --check, and $STAGE1 check) BEFORE building -O2 wasm_build.py!
if [ -z "$no_preflight" ] && [ -f tools/preflight.py ]; then
    if ! python3 -I tools/preflight.py --base "$base" > "$L/g-preflight.log" 2>&1; then
        cat "$L/g-preflight.log"
        echo "GATE FAILED PREFLIGHT (fix above before re-gating)"
        echo "VERIFY $mode=1 bootstrap=1 (preflight failed)"
        exit 1
    fi
fi

# The wasm seed refresh (the wasm seed is the only seed, docs/bootstrap.md).
if printf '%s\n' "$changed" | grep -qx bootstrap/charmc.wasm.txt; then
    mc=$(git show "$head:bootstrap/charmc.wasm.txt" | sed -n 's/^commit \([0-9a-f]*\).*/\1/p')
    mtree=$(git show "$head:bootstrap/charmc.wasm.txt" | sed -n 's/^tree \([0-9a-f]*\).*/\1/p')
    sc=$(git log -1 --format=%H "$base..$head" -- bootstrap/charmc.wasm.txt)
    if [ -z "$mc" ] || ! git merge-base --is-ancestor "$mc" "$head"; then
        echo "GATE REFUSED: the wasm seed's commit ${mc:-?} (bootstrap/charmc.wasm.txt) is not in this change's history"; exit 3
    fi
    if ! git diff --quiet "$mc" "$sc^" -- charmc std; then
        echo "GATE REFUSED: charmc/ or std/ changed between the wasm seed's commit $mc and the seed refresh $sc:"
        git diff --stat "$mc" "$sc^" -- charmc std | tail -5; exit 3
    fi
    if [ -n "$mtree" ] && [ -f tools/chain_hash.py ]; then
        expect_tree=$(python3 -I tools/chain_hash.py --tree "$sc^")
        if [ "$mtree" != "$expect_tree" ]; then
            echo "GATE REFUSED: bootstrap/charmc.wasm.txt tree $mtree != $sc^ tree $expect_tree"; exit 3
        fi
    fi
    [ "$mode" = full ] || { echo "GATE REFUSED: a wasm seed refresh needs the full gate (./x gate full)"; exit 3; }
    echo "gate: wasm seed refresh $sc on $mc: checked"
fi

need_bs=1
[ -z "$(printf '%s\n' "$changed" | grep -E '^(charmc|std|bootstrap|scripts)/')" ] && need_bs=0
aff=""
grep -q -e '--affected' ci.sh && grep -q -e '--stage2-only' bootstrap/verify.sh && aff=" --affected"
[ -n "$aff" ] && need_bs=1
npf=""
grep -q -e '--no-preflight' ci.sh && npf=" --no-preflight"
# The train's full gate samples variants and cache cases, seeded by the tree hash (master-ci runs them all).
smp=""
grep -q -e '--sample' ci.sh && smp=" --sample"

case $mode in
    full) main="./ci.sh$aff$npf$smp"; tag=full; tmo=6000 ;;
    smoke)
        grep -q -e '--smoke' ci.sh || { echo "GATE REFUSED: this ci.sh has no --smoke tier; rebase or run ./x gate full"; exit 3; }
        main="./ci.sh --smoke --affected$npf"; tag=smoke; tmo=2400 ;;
    co) main="./ci.sh --charmc-only$npf"; tag=charmc-only; tmo=3000 ;;
    rebase)
        prev=${prev_arg:?gate.sh rebase PREV_GATE_OUTPUT}
        grep -q -E "^VERIFY (charmc-only|full|rebase)=0 bootstrap=0" "$prev" || { echo "GATE REFUSED: $prev is not a green full/co gate"; exit 3; }
        [ "$(sed -n 's/^PATCHES //p' "$prev")" = "$patches" ] || {
            echo "GATE REFUSED: the changes differ from the gated ones (patch ids); run a full gate"; exit 3; }
        main="./ci.sh --quick$npf"; tag=rebase; tmo=3000 ;;
    # the batch gate: the seed -> HEAD -> stage2 == stage3 fixpoint only; master-ci runs the main tier after landing
    bootstrap)
        main=""; tag=bootstrap-only; tmo=0; aff=""  # no --affected: the full fixpoint, and only when charmc's inputs changed
        need_bs=1; [ -z "$(printf '%s\n' "$changed" | grep -E '^(charmc|std|bootstrap|scripts)/')" ] && need_bs=0 ;;
    *) echo "usage: gate.sh [full|smoke|co|rebase|bootstrap] [PREV] [--no-preflight]"; exit 2 ;;
esac

# 8: the full tier at 8 jobs fits the main scope's MemoryMax=8G (ci.sh); at 12 the kernel killed charmc
# processes of 3.1 and 1.7 GB in two gates of 2026-11-15 (a check of charmc/src/main_wasm.charmi, an LSP test).
export CHARMI_CI_JOBS=${CHARMI_CI_JOBS:-8}
# the gate owns the reserved half of the machine-wide job slots (tests/slots.py)
export CHARMC_JOB_SLOTS="$(nproc),gate"
export CHARMI_TIMEOUT_SCALE=${CHARMI_TIMEOUT_SCALE:-3}
# a skip in a unit module marked REQUIRES_CHARMC = True ("no charmc built") fails the gate (tests/run_tests.py)
export CHARMI_REQUIRE_CHARMC=1
# ci.sh's work files go to disk, not /tmp: /tmp is a tmpfs with per-user quotas (and its files count against RAM),
# and a full quota failed a train's builds with EDQUOT "cannot write main.o" (080eb0a0b, 2026-11-16).
export TMPDIR=${CHARMI_CI_TMPDIR:-$HOME/.cache/charmi-tmp/ci}
mkdir -p "$TMPDIR"
export CHARMI_CI_REMOTE=${CHARMI_CI_REMOTE-}
t0=$(date +%s)

charmi_scope

# Build HEAD's charmc once so both main ci.sh and --bootstrap share the warm wasm-head cache entry.
# shellcheck disable=SC2086
"$S/charmc-slot" $SCOPE timeout 2400 uv run python tests/charmc/wasm_build.py \
    > "$L/g-build.log" 2>&1 || { tail -8 "$L/g-build.log"; echo "VERIFY $tag=1 bootstrap=1 (charmc build failed)"; exit 1; }

L=$L sh "$S/regen.sh" || { echo "VERIFY $tag=1 bootstrap=1 (regenerating test data failed)"; exit 1; }
head=$(git rev-parse HEAD)
patches=$(git format-patch -q --stdout "$base..$head" | git patch-id --stable | awk '{print $1}' | sha256sum | cut -c1-16)

if [ "$need_bs" = 1 ]; then
    # Running inside a second scope when systemd-run is available so main and bootstrap get independent 8G caps inside 24G charmi.slice.
    SCOPE_MAIN=$SCOPE
    charmi_scope nested
    BS_SCOPE=$SCOPE
    SCOPE=$SCOPE_MAIN
    # shellcheck disable=SC2086
    CHARMI_TEST_JOBS=4 $BS_SCOPE timeout 4000 ./ci.sh --bootstrap$aff$npf > "$L/g-bs.log" 2>&1 &
else
    echo "bootstrap: skipped (no change under charmc/, std/, bootstrap/, scripts/)" > "$L/g-bs.log"
    true &
fi
bpid=$!
# --foreground: the TERM goes to ci.sh alone, which names its unfinished stages and their processes (ci.sh
# unfinished_report) before it stops them; signalled together, they were gone before ci.sh could look.
if [ -n "$main" ]; then
    # shellcheck disable=SC2086
    $SCOPE timeout --foreground -k 120 "$tmo" $main > "$L/g-main.log" 2>&1
    a=$?
else
    echo "main tier: skipped (bootstrap-only gate)" > "$L/g-main.log"
    a=0
fi
wait "$bpid"
b=$?

if [ "$a" -ne 0 ] && [ "$tag" = full ]; then
    # grep -c exits 1 on a count of 0, which is the answer here
    others=$(sed -n '/^ci.sh stage/,$p' "$L/g-main.log" | grep -E ' FAIL ' | grep -vc 'performance (serial)' || true)
    if [ "$others" -eq 0 ] && sed -n '/^ci.sh stage/,$p' "$L/g-main.log" | grep -q 'performance (serial) *FAIL'; then
        echo "PERF RETRY 1 at load $(cut -d' ' -f1 /proc/loadavg 2>/dev/null || echo ?)"
        if grep -q -e '--remote=' ci.sh && echo ",${CHARMI_CI_REMOTE#*:}," | grep -q ',performance,'; then
            # shellcheck disable=SC2086
            $SCOPE timeout 1800 ./ci.sh --only=performance > "$L/g-perf1.log" 2>&1
        else
            # A budget failure is checked on a quiet machine (CLAUDE.md): wait up to 10 min for the 1-min load to
            # drop below 6, as master-ci does.  A retry at load 11 failed std.json parse (43 MB/s of 50) on load
            # alone (8c22beb8d, 2026-11-16).
            w=0; while [ "$(cut -d' ' -f1 /proc/loadavg | cut -d. -f1)" -ge 6 ] && [ $w -lt 600 ]; do sleep 30; w=$((w+30)); done
            echo "PERF RETRY 1 runs at load $(cut -d' ' -f1 /proc/loadavg) after waiting $w s"
            # shellcheck disable=SC2086
            ( flock 7; $SCOPE timeout 1200 uv run python tests/run_tests.py --perf ) 7>"$HOME/.cache/charmi-tmp/perf.lock" > "$L/g-perf1.log" 2>&1
        fi
        if [ $? -eq 0 ]; then
            a=0
            echo "PERF RETRY 1 PASS (only the performance stage had failed)"
        else
            echo "PERF RETRY 1 FAIL: only the performance stage failed, twice (load $(cut -d' ' -f1 /proc/loadavg 2>/dev/null || echo ?)); gate fails"
        fi
    fi
fi

# the summaries are for the reader: no match is fine
tail -22 "$L/g-main.log" | grep -E "PASS|FAIL|WARN|stage" | tail -20 || true
grep "bootstrap_corpus\|bootstrap: \|new failure\|now passes\|FAIL" "$L/g-bs.log" | tail -6 || true
if [ "$(git rev-parse HEAD)" != "$head" ] || [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "GATE VOID: the worktree changed while the gate ran"
    exit 4
fi
echo "BASE $base"
echo "HEAD $head"
echo "PATCHES $patches"
echo "VERIFY $tag=$a bootstrap=$b $(( $(date +%s) - t0 )) s"
[ "$a" -eq 0 ] && [ "$b" -eq 0 ]
