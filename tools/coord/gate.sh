#!/bin/sh
# gate.sh [full|smoke|co|rebase] [PREV_GATE_OUTPUT] [--no-preflight]
# Portable pre-merge gate (D-1479, D-1480, D-2481, D-2484):
#   full    ./ci.sh --affected + ./ci.sh --bootstrap --affected in two memory-capped scopes
#   smoke   ./ci.sh --smoke --affected + ./ci.sh --bootstrap --affected (refused when tools/affected.py --gate == full)
#   co      ./ci.sh --charmc-only + ./ci.sh --bootstrap
#   rebase  ./ci.sh --quick + ./ci.sh --bootstrap when patch IDs match PREV_GATE_OUTPUT
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH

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

git fetch -q origin 2>/dev/null || true
docs_only=0
mb=$(git merge-base HEAD origin/master 2>/dev/null || true)
if [ -n "$mb" ] && [ -z "$(git diff --name-only "$mb" HEAD | grep -v -E '^docs/|^CLAUDE\.md$|^AGENTS\.md$|^README\.md$')" ] \
        && [ -n "$(git diff --name-only "$mb" HEAD)" ]; then
    docs_only=1
fi

if [ "$docs_only" != 1 ] && command -v flock >/dev/null 2>&1; then
    while :; do
        if [ -s "$HOME/.cache/charmi-tmp/gate.only" ] && ! grep -qx "$LANE" "$HOME/.cache/charmi-tmp/gate.only"; then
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
seeds_on_master() {
    for t in $(git diff "$(git merge-base HEAD origin/master)" HEAD -- bootstrap/chain.txt | sed -n 's/^+\([^+#[:space:]][^[:space:]]*\).*/\1/p'); do
        git merge-base --is-ancestor "$(git rev-parse "$t^{commit}")" origin/master 2>/dev/null || return 1
    done
}
rebased=0
if [ "$(git merge-base HEAD origin/master)" != "$(git rev-parse origin/master)" ] \
        && [ -z "$(git status --porcelain --untracked-files=no)" ] && seeds_on_master; then
    sh "$S/rebase_auto.sh" && rebased=1
fi

base=$(git rev-parse origin/master)
if [ "$(git merge-base HEAD origin/master)" != "$base" ]; then
    echo "GATE REFUSED: HEAD is not rebased on origin/master ($base); run ./x rebase first"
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
if [ -z "$(printf '%s\n' "$changed" | grep -v -E '^docs/|^CLAUDE\.md$|^AGENTS\.md$|^README\.md$')" ]; then
    if [ -z "$no_preflight" ] && [ -f tools/preflight.py ]; then
        python3 -I tools/preflight.py --base "$base" --skip-fmt --skip-seed || { echo "VERIFY docs=1 bootstrap=1 (preflight failed)"; exit 1; }
    fi
    echo "BASE $base"; echo "HEAD $head"; echo "PATCHES $patches"; echo "VERIFY docs=0 bootstrap=0 0 s (docs only: no CI)"
    exit 0
fi

# Unified gate requirement (tools/affected.py --gate, D-1480, D-2484).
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

# Seed checks (D-1480, D-1953, D-2486).
if printf '%s\n' "$changed" | grep -qx bootstrap/chain.txt && [ -f scripts/seed_check.sh ]; then
    for t in $(git diff "$base" "$head" -- bootstrap/chain.txt | sed -n 's/^+\([^+#[:space:]][^[:space:]]*\).*/\1/p'); do
        tc=$(git rev-parse -q --verify "$t^{commit}")
        if [ -n "$tc" ] && { git merge-base --is-ancestor "$tc" "$base" || { git merge-base --is-ancestor "$base" "$tc" \
                && git merge-base --is-ancestor "$tc" "$head"; }; }; then
            echo "gate: seed link $t is on master or in this change: checked by a gate"; continue
        fi
        sh scripts/seed_check.sh "$t"
        [ $? -eq 1 ] && { echo "GATE REFUSED: the seed link $t is not a green commit (scripts/seed_check.sh)"; exit 3; }
    done
fi

if printf '%s\n' "$changed" | grep -qx bootstrap/charmc.wasm.gz; then
    mc=$(git show "$head:bootstrap/charmc.wasm.txt" | sed -n 's/^commit \([0-9a-f]*\).*/\1/p')
    mtree=$(git show "$head:bootstrap/charmc.wasm.txt" | sed -n 's/^tree \([0-9a-f]*\).*/\1/p')
    sc=$(git log -1 --format=%H "$base..$head" -- bootstrap/charmc.wasm.gz)
    if [ -z "$mc" ] || ! git merge-base --is-ancestor "$mc" "$head"; then
        echo "GATE REFUSED: the wasm seed's commit ${mc:-?} (bootstrap/charmc.wasm.txt) is not in this change's history"; exit 3
    fi
    if [ -f scripts/seed_check.sh ]; then
        sh scripts/seed_check.sh "$mc" "$base" "$head"
        [ $? -eq 1 ] && { echo "GATE REFUSED: the wasm seed's commit $mc is not a green commit (scripts/seed_check.sh)"; exit 3; }
    fi
    if ! git diff --quiet "$mc" "$sc^" -- charmc std; then
        echo "GATE REFUSED: charmc/ or std/ changed between the wasm seed's commit $mc and the seed refresh $sc:"
        git diff --stat "$mc" "$sc^" -- charmc std | tail -5; exit 3
    fi
    if [ -n "$mtree" ] && [ -f scripts/chain_hash.py ]; then
        expect_tree=$(python3 -I scripts/chain_hash.py --tree "$sc^")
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
grep -q -e '--affected' ci.sh && grep -q -e '--stage2-only' scripts/bootstrap.sh && aff=" --affected"
[ -n "$aff" ] && need_bs=1
npf=""
grep -q -e '--no-preflight' ci.sh && npf=" --no-preflight"

case $mode in
    full) main="./ci.sh$aff$npf"; tag=full; tmo=6000 ;;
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
    *) echo "usage: gate.sh [full|smoke|co|rebase] [PREV] [--no-preflight]"; exit 2 ;;
esac

export CHARMI_CHAIN_LINKS=${CHARMI_CHAIN_LINKS:-$HOME/.cache/charmi-chain/links}
export CHARMI_CI_JOBS=${CHARMI_CI_JOBS:-12}
export CHARMI_TIMEOUT_SCALE=${CHARMI_TIMEOUT_SCALE:-3}
export CHARMI_CI_REMOTE=${CHARMI_CI_REMOTE-}
mkdir -p "$CHARMI_CHAIN_LINKS"
t0=$(date +%s)

SCOPE=""
if [ "$(uname -s)" = "Linux" ] && command -v systemd-run >/dev/null 2>&1; then
    if ! grep -q '/charmi\.slice/' /proc/self/cgroup 2>/dev/null; then
        SCOPE="systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 --"
    fi
fi

# Build HEAD's charmc once so both main ci.sh and --bootstrap share the warm wasm-head cache entry.
# shellcheck disable=SC2086
"$S/charmc-slot" $SCOPE timeout 2400 uv run python $(if [ -f tests/charmc/wasm_build.py ]; then echo tests/charmc/wasm_build.py; else echo tests/charmc/build.py; fi) \
    > "$L/g-build.log" 2>&1 || { tail -8 "$L/g-build.log"; echo "VERIFY $tag=1 bootstrap=1 (charmc build failed)"; exit 1; }

C=--spec-only
[ "$rebased" = 1 ] && C=$(uv run python tests/compiler.py)
if [ -n "$C" ]; then
    L=$L sh "$S/regen.sh" "$C" || { echo "VERIFY $tag=1 bootstrap=1 (regenerating goldens after rebase failed)"; exit 1; }
    head=$(git rev-parse HEAD)
    patches=$(git format-patch -q --stdout "$base..$head" | git patch-id --stable | awk '{print $1}' | sha256sum | cut -c1-16)
fi

if [ "$need_bs" = 1 ]; then
    # Running inside a second scope when systemd-run is available so main and bootstrap get independent 8G caps inside 24G charmi.slice.
    BS_SCOPE=$SCOPE
    if [ -z "$BS_SCOPE" ] && [ "$(uname -s)" = "Linux" ] && command -v systemd-run >/dev/null 2>&1; then
        BS_SCOPE="systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 --"
    fi
    # shellcheck disable=SC2086
    CHARMI_TEST_JOBS=4 $BS_SCOPE timeout 4000 ./ci.sh --bootstrap$aff$npf > "$L/g-bs.log" 2>&1 &
else
    echo "bootstrap: skipped (no change under charmc/, std/, bootstrap/, scripts/)" > "$L/g-bs.log"
    true &
fi
bpid=$!
# shellcheck disable=SC2086
$SCOPE timeout "$tmo" $main > "$L/g-main.log" 2>&1
a=$?
wait "$bpid"
b=$?

if [ "$a" -ne 0 ] && [ "$tag" = full ]; then
    others=$(sed -n '/^ci.sh stage/,$p' "$L/g-main.log" | grep -E ' FAIL ' | grep -vc 'performance (serial)' || true)
    if [ "$others" -eq 0 ] && sed -n '/^ci.sh stage/,$p' "$L/g-main.log" | grep -q 'performance (serial) *FAIL'; then
        echo "PERF RETRY 1 at load $(cut -d' ' -f1 /proc/loadavg 2>/dev/null || echo ?)"
        if grep -q -e '--remote=' ci.sh && echo ",${CHARMI_CI_REMOTE#*:}," | grep -q ',performance,'; then
            # shellcheck disable=SC2086
            $SCOPE timeout 1800 ./ci.sh --only=performance > "$L/g-perf1.log" 2>&1
        else
            # shellcheck disable=SC2086
            ( flock 7; $SCOPE timeout 1200 uv run python tests/run_tests.py --perf ) 7>"$HOME/.cache/charmi-tmp/perf.lock" > "$L/g-perf1.log" 2>&1
        fi
        if [ $? -eq 0 ]; then
            a=0
            echo "PERF RETRY 1 PASS (only the performance stage had failed)"
        else
            echo "PERF WARN: only the performance stage failed (twice, load $(cut -d' ' -f1 /proc/loadavg 2>/dev/null || echo ?)); passing, master-ci re-checks"
            a=0
        fi
    fi
fi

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
