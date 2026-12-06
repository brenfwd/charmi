#!/bin/sh
# tools/master_ci.sh -- the full tier on each new origin/<trunk>.
#
# Lanes land on a smoke gate (`gate.sh smoke`) or, for the test machinery and charmc's target, link and backend
# files, a full one (`gate.sh full`: `./ci.sh --affected` beside `./ci.sh --bootstrap --affected`).  This script is
# the other half: on each new origin/<trunk> (several pushes since the last run coalesce into one run of the newest)
# it runs every stage of `./ci.sh` and `./ci.sh --bootstrap` in a worktree of its own, like a full gate (two capped
# scopes side by side, CHARMI_CI_JOBS=8), and publishes the IR keys of that commit with its cross and static
# results (~/.cache/charmi-ci/irhash/<sha>.json), which later --affected runs compare against.
#
# GREEN (both tiers): the tag `green` moves to the commit (pushed to origin, `git push -f origin green`); checkpoint-N tags and
# wasm seed refreshes (docs/bootstrap.md) are cut only from green commits.
# RED: `latest` says `<sha> RED <stages>` at once, then the run bisects between `green` and the red commit, newest
# first along the first parents, with only the cheapest failing stage (`./ci.sh --only=...`; the bootstrap only when it
# is the only failure), at most CHARMI_BISECT_STEPS (8) commits; the first commit after the newest passing one is the
# culprit, written to ~/.cache/charmi-tmp/master-ci/culprit as `<sha> <lane-or-author> <stage> <first failing test>`.
# The other failing stages are confirmed once at the culprit's parent.  It is then fixed or reverted at once.
# The bisect ends without a culprit (bisect_stop, checked at each step and every 60 s inside one) when a fix lane is
# queued (`masterci-fix-<sha prefix>` or `queue add --fixes-master-ci SHA`), master is GREEN again, or a newer master
# has no verdict yet (it runs first; at most MASTER_CI_DEFER_MAX=2 times in a row).
#
# GREEN by gate (no redundant run): the integration train (./x queue) records, in $CHARMI_QUEUE_DIR/gated/<tree>, each
# tree its full gate passed (the gated commit, then the gate's summary).  A new master whose tree is one of those is
# recorded GREEN at once (`<sha> GREEN` in latest, as a run's; `green-by-gate` and the gate's summary in <sha>.out;
# the green tag moves) without taking the gate slots, so the next train's gate does not wait ~35 min behind a re-run
# of what it just passed.  Anything landed another way (a direct push, a train whose master moved after its gate)
# still gets the full run.  Once a UTC day (full.day) the newest master gets the full run anyway, by-gate or not; it
# yields to the train like any run (take_slots), and while it waits newer gated masters are still recorded.
# `--record-only`: only the by-gate record of the newest master, then exit (tests; a quick verdict by hand).
#
# Started by the queue runner at once after each push it makes to the trunk (a fast lane, a batch, a revert:
# `systemctl --user start --no-block charmi-master-ci.service`), and by the user timer charmi-master-ci.timer
# (every 10 minutes) for anything else; the service runs the installed copy
# ~/.local/bin/charmi-master-ci, so a checkout never rewrites the running script):
#
#     install -m 755 tools/master_ci.sh ~/.local/bin/charmi-master-ci
#     systemctl --user start charmi-master-ci.timer        # (enable it to survive a reboot)
#
# Output, in ~/.cache/charmi-tmp/master-ci:
#     <sha>.out       the summary: both tiers' tables and results, the bisect, the last line as in `latest`
#     <sha>.main.log  ./ci.sh's whole output; <sha>.bs.log ./ci.sh --bootstrap's; <sha>.build.log the wasm route's
#                     HEAD build; <sha>.audit.log the interpreter audit (below); <sha>.vsix / <sha>.vsix.log the
#                     bundled VS Code extension artifact (when GREEN);
#                     <sha>.bisect-<sha2>.log each bisect step
#     charmi-latest.vsix  the newest GREEN commit's prebuilt VS Code extension (bundled wasm server)
#     latest          T1's `<sha> GREEN|RED <failing stages> [culprit <sha>]|INFRA <stages out of time>` of the
#                     newest finished run (tiers: below, before the main flow); latest-t2 T2's `<sha> GREEN|RED|INFRA ...`
#     t1-green        the newest T1 GREEN commit: where a T1 bisect starts
#     <sha>.t2.log    T2's ./ci.sh output
#     culprit         `<sha> <lane-or-author> <stage> <first failing test>` of the newest red run's bisect
#     running         `<sha> <start time>` while a run is in progress
#     interp-audit.day the UTC day of the last interpreter audit
#
# The interpreter audit, once a day (the first run of each UTC day): day-to-day builds run the wasm seed with
# `wasmtime` when it is installed; this run also takes stage 0 through the zero-dependency C interpreter
# (bootstrap/wasm.c) and fails as `interp-audit` when that does not work.  It is not bisected.  (The Python-rooted
# audit chain it replaced was retired with the chain itself: the wasm seed is the only seed, docs/bootstrap.md.)
#
# The gate slots (gate.lock; gate-smoke.lock, which only smoke gates take besides gate.lock; a full gate holds both):
# a full run takes neither: it shares the machine with the gates at low priority (CPU/IO weight 20, CHARMI_CI_JOBS=4,
# CHARMC_SLOT_RESERVE=2 charmc-slot slots left free) and is serialized by run.lock alone (one run at a time).  A
# bisect takes both slots, only when no gate.sh is running or waiting and the merge queue is empty (queue_waiting),
# and yields at each step boundary only to full gates and the queue (it goes ahead of waiting smoke gates).  Its
# steps run at CPU/IO weight 1 with 2 jobs, each in a scope unit of its own (stopped as a whole by a mid-step stop).
# Every compile runs in a capped scope of charmi.slice (CLAUDE.md).
#
# Environment: CHARMI_CI_REMOTE (default empty: every stage runs here), CHARMI_MASTER_REPO (default /home/user/source/charmi: where origin is fetched),
# CHARMI_MASTER_WORKTREE (default /home/user/source/charmi-masterci), CHARMI_IRHASH_DIR, CHARMI_BISECT_STEPS.
# no -e: a=$? and b=$? keep the stages' statuses; a failed stage is a verdict, not an abort
R=${CHARMI_MASTER_REPO:-/home/user/source/charmi}
ORIGIN_TRUNK=origin/$(cat "$R/tools/TRUNK")  # the trunk (tools/TRUNK)
# tools/vcs.py: R may be a git or a colocated jj checkout.  Fetches and the worktree go through it; the reads below
# are git plumbing on R's .git, and the `green` tag stays git (a tag, not a branch: vcs pushes branches only).
VCS_PY=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/vcs.py  # beside this script: R may predate it
vcs() { python3 "$VCS_PY" "$@"; }
W=${CHARMI_MASTER_WORKTREE:-/home/user/source/charmi-masterci}
T=$HOME/.cache/charmi-tmp
O=$T/master-ci
IR=${CHARMI_IRHASH_DIR:-$HOME/.cache/charmi-ci/irhash}
STEPS=${CHARMI_BISECT_STEPS:-8}
mkdir -p "$O" "$IR" || exit 2
exec 8>"$O/run.lock"
flock -n 8 || { echo "master-ci: a run is in progress ($(cat "$O/running" 2>/dev/null))"; exit 0; }

newest() {
    vcs -C "$R" fetch origin || return 1
    git -C "$R" rev-parse $ORIGIN_TRUNK
}
QUEUE=${CHARMI_QUEUE_DIR:-$HOME/.local/share/charmi-coord/queue}
# full_due: no full run has finished this UTC day.
full_due() { [ "$(cat "$O/full.day" 2>/dev/null)" != "$(date -u +%F)" ]; }
# by_gate SHA: SHA's verdict is a by-gate record, not a run.
by_gate() { grep -q '^green-by-gate' "$O/$1.out" 2>/dev/null; }
# record_if_gated SHA: when SHA has no verdict and its tree passed a train's full gate, record it GREEN by that gate.
record_if_gated() {
    [ -e "$O/$1.out" ] && return 0
    tree=$(git -C "$R" rev-parse -q --verify "$1^{tree}") || return 0
    rec=$QUEUE/gated/$tree
    [ -f "$rec" ] || return 0
    git -C "$R" tag -f green "$1" > /dev/null && git -C "$R" push -q -f origin refs/tags/green \
        || echo "master-ci: WARN: the green tag was not pushed"
    {
        echo "master-ci $1: green-by-gate, recorded $(date -u +%FT%TZ) (no run: the train's full gate passed tree $tree)"
        echo "green-by-gate $(sed -n 1p "$rec")"
        sed 1d "$rec"
        echo "$1 GREEN"
    } > "$O/$1.out.tmp" && mv -f "$O/$1.out.tmp" "$O/$1.out"
    echo "$1 GREEN" > "$O/latest"
    echo "master-ci: $1 GREEN by gate (tree $tree)"
}
# skip_run SHA: SHA needs no run now: it has its verdict, unless that is by-gate and the daily full run is due.
skip_run() { [ -e "$O/$1.out" ] && ! { full_due && by_gate "$1"; }; }

sha=$(newest) || { echo "master-ci: git fetch failed"; exit 1; }
record_if_gated "$sha"
[ "${1:-}" = --record-only ] && exit 0
skip_run "$sha" && exit 0  # this master has had its run (or its gate's)

# blocking MODE: the lane gates this run waits for -- every gate.sh (MODE run), or all but smoke ones (MODE bisect).
blocking() {
    for p in $(pgrep -f '/gate\.sh'); do
        # a lane gate is a shell running a gate script: argv[1] ends in /gate.sh (a shell whose command text merely
        # mentions gate.sh does not count)
        argv1=$(tr '\0' '\n' < "/proc/$p/cmdline" 2>/dev/null | sed -n 2p)
        argv2=$(tr '\0' '\n' < "/proc/$p/cmdline" 2>/dev/null | sed -n 3p)
        case "$(tr '\0' '\n' < "/proc/$p/cmdline" 2>/dev/null | sed -n 1p)" in
            sh|bash|*/sh|*/bash|dash|*/dash) ;;
            *) continue ;;
        esac
        case "$argv1" in
            */gate.sh|gate.sh) ;;
            *) continue ;;
        esac
        case "$1:$argv2" in
            bisect:smoke) ;;
            *) echo "$p" ;;
        esac
    done
}
# queue_waiting: the integration train (./x queue) has lanes pending or a train under way.  Between two of its gates
# (a train landed, or a red train is waiting for its fixer) no gate.sh is running, and a run that took the slots then
# held every lane up for a whole full tier (2026-11-14: 20+ minutes at load 90).  So a run also yields to a queue that is not empty, unless
# the newest verdict is more than MASTER_CI_MAX_YIELD seconds old.  Every train the queue lands has passed a full
# gate already, so the limit is long: at 2 hours the run took the slots twice in one evening for ~30 minutes each
# while 7-17 lanes waited (2026-11-15).  A run someone needs now (a seed refresh needs GREEN on a recent commit) is
# asked for with `touch ~/.cache/charmi-tmp/master-ci/wanted`: it then takes the slots between two trains (a queue
# that never empties held a run 4 hours, 2026-11-15).  The run removes the file once it has the slots.
MASTER_CI_MAX_YIELD=${MASTER_CI_MAX_YIELD:-21600}
queue_waiting() {
    [ -e "$O/wanted" ] && return 1
    q=${CHARMI_QUEUE_DIR:-$HOME/.local/share/charmi-coord/queue}
    # a fast or optimistic lane (`"path": "fast"|"optimistic"`) takes no gate slot: master-ci is its gate (fast_lane.py)
    [ -n "$(grep -L -e '"path": "fast"' -e '"path": "optimistic"' "$q"/pending/*.json "$q"/train/*.json 2>/dev/null)" ] || return 1
    [ -f "$O/latest" ] || return 0
    age=$(( $(date +%s) - $(stat -c %Y "$O/latest" 2>/dev/null || stat -f %m "$O/latest" 2>/dev/null || echo 0) ))  # GNU, then BSD stat
    [ "$age" -lt "$MASTER_CI_MAX_YIELD" ]
}
# take_slots MODE: a bisect takes both gate slots (it runs ci.sh --only on a worktree, one stage set at a time) and
# yields to the lanes as above.  A full run (MODE run) takes none: it is serialized by run.lock only and shares the
# machine with the queue's gates at low priority (MASTER_CI_CPU_WEIGHT, fewer jobs, fewer charmc-slot slots; below).
# 2026-11-27: holding gate.lock for the 50-70 min full tier made a fast gate wait 45+ min.  It is the safety net for
# fast-path landings, so it still must not starve (2026-11-25: 4 h waiting): it never waits for anything.
# (no command substitution: the flocks must stay in this shell) With SHA (the red master a bisect is for) the wait ends,
# returning 1 with SLOT_NOTE set, once SHA is superseded (superseded: a fix is queued, a newer master waits for its
# run, master is GREEN) or after MASTER_CI_SLOT_WAIT_MAX seconds (2026-11-27: 3.5 h waiting for an idle queue while
# the fixed masters were never run).  The caller then skips the bisect; the newest master runs next (`exec "$0"`).
SLOT_WAIT_MAX=${MASTER_CI_SLOT_WAIT_MAX:-1800}
SLOT_NOTE=""
# heavy_wait: the queue runner writes its pid to $q/heavy while a gated batch runs its spot checks or smoke (CPU-heavy;
# timeouts at load 25-30, 2026-12-05).  A full run waits for that to end, at most MASTER_CI_HEAVY_WAIT seconds, unless
# `wanted` asks for it now.
heavy_wait() {
    q=${CHARMI_QUEUE_DIR:-$HOME/.local/share/charmi-coord/queue}
    waited=0
    while [ ! -e "$O/wanted" ] && [ -s "$q/heavy" ] && kill -0 "$(cat "$q/heavy")" 2>/dev/null \
            && [ "$waited" -lt "${MASTER_CI_HEAVY_WAIT:-1800}" ]; do
        sleep 30
        waited=$((waited + 30))
    done
}
take_slots() {
    [ "$1" = run ] && return 0
    exec 9>"$T/gate.lock" 6>"$T/gate-smoke.lock"
    waited=0
    while :; do
        if [ -z "$(blocking "$1")" ] && ! queue_waiting && flock -n 9; then
            if flock -n 6; then
                # a bisect: a lane that started waiting just now goes first
                [ -z "$(blocking "$1")" ] && return 0
                flock -u 6
            fi
            flock -u 9
        fi
        sleep 30
        waited=$((waited + 30))
        [ -n "$2" ] || continue
        SLOT_NOTE=$(superseded "$2"); [ $? -eq 1 ] || return 1
        SLOT_NOTE=""
        [ "$waited" -lt "$SLOT_WAIT_MAX" ] || { SLOT_NOTE="no idle queue after $waited s"; return 1; }
    done
}
release_slots() { flock -u 6 2>/dev/null; flock -u 9 2>/dev/null; return 0; }
# yield_between_steps: at a bisect step boundary, hand the slots to a waiting full gate (a lane's or the train's) or a
# busy queue and take them back once it is done (2026-11-24: one bisect held them 2 h 50 m against the train's gate).
yield_between_steps() {
    if [ -n "$(blocking bisect)" ] || queue_waiting; then
        release_slots
        take_slots bisect
    fi
}

# fix_queued SHA: a lane that fixes SHA is queued (pending, train or gating): `masterci-fix-HEX[-...]` by name (HEX a
# prefix of SHA, 4+ hex digits) or `add --fixes-master-ci SHA` (the entry's "fixes").  Prints the lane.
fix_queued() {
    for f in "$QUEUE"/pending/*.json "$QUEUE"/train/*.json "$QUEUE"/gating/*.json; do
        [ -f "$f" ] || continue
        lane=$(sed -n 's/^ *"lane": "\([^"]*\)".*/\1/p' "$f" | head -1)
        by_name=$(echo "$lane" | sed -n 's/^masterci-fix-\([0-9a-f]\{4,\}\)\($\|-.*\)/\1/p')
        by_field=$(sed -n 's/^ *"fixes": "\([0-9a-f]\{4,\}\)".*/\1/p' "$f" | head -1)
        for hex in $by_name $by_field; do
            case "$1" in "$hex"*) echo "$lane"; return 0 ;; esac
        done
    done
    return 1
}
# superseded SHA: why a bisect of SHA is useless, printed.  Returns 0 for a fix queued (it lands first) or master GREEN
# again, 2 for a newer master without a verdict (it runs first and its bisect covers the range), 1 for nothing.
superseded() {
    if lane=$(fix_queued "$1"); then echo "fix queued ($lane)"; return 0; fi
    next=$(newest) && record_if_gated "$next" > /dev/null || return 1
    [ "$next" != "$1" ] || return 1
    if grep -q " GREEN$" "$O/$next.out" 2>/dev/null; then echo "master is GREEN again at $next"; return 0; fi
    [ ! -e "$O/$next.out" ] || return 1
    echo "newer master $(echo "$next" | cut -c1-9): running it first"
    return 2
}
# bisect_stop SHA: prints why the bisect of SHA should end and returns 0, or returns 1: superseded, but a newer master
# defers it at most MASTER_CI_DEFER_MAX times in a row (`deferred`) so a master that moves every hour cannot prevent
# every bisect.
BISECT_DEFER_MAX=${MASTER_CI_DEFER_MAX:-2}
bisect_stop() {
    reason=$(superseded "$1"); rc=$?
    case $rc in
        0) echo "stopped: $reason"; return 0 ;;
        2) n=$(cat "$O/deferred" 2>/dev/null || echo 0)
           [ "$n" -lt "$BISECT_DEFER_MAX" ] || return 1
           echo $((n + 1)) > "$O/deferred"
           echo "stopped: $reason"; return 0 ;;
    esac
    return 1
}

trap 'rm -f "$O/running" "$O/waiting"' EXIT
# The slots are taken only around the heavy stages (2026-11-25: one run held both for 100+ minutes while the gated
# queue waited, 50 of them in preflight): the checkout, the HEAD build and the vendored libraries run first,
# unslotted and niced, and cost the lanes only their CPU share.
sha=$(newest) || { echo "master-ci: git fetch failed"; exit 1; }
record_if_gated "$sha"
skip_run "$sha" && exit 0
echo "$sha $(date -u +%FT%TZ)" > "$O/running"
echo "master-ci: $sha"

if [ ! -d "$W/.git" ] && [ ! -f "$W/.git" ]; then
    vcs -C "$R" git-worktree-add "$W" "$sha" || exit 1
fi
cd "$W" || exit 1

# 6, below the gates' 8: master-ci runs every stage (the gates only the affected ones), and its 8G main scope
# OOM-killed charmc at 12 jobs (2026-11-15) and again at 8 (b2228a79b, 2026-11-16: a false RED in corpus and lsp).
export CHARMI_CI_JOBS=${CHARMI_CI_JOBS:-4}
# Low priority: the run shares the machine with the queue's gates (weights 100 and up, tools/coord/lib.sh), gives them
# the CPU and disk under contention, and leaves them charmc build slots (tools/coord/charmc-slot) and job slots
# (tests/slots.py: no `gate` class here).  ci.sh's own scope reuse inherits these weights.
MASTER_CI_CPU_WEIGHT=${MASTER_CI_CPU_WEIGHT:-20}
export CHARMI_CPU_WEIGHT=$MASTER_CI_CPU_WEIGHT CHARMI_IO_WEIGHT=$MASTER_CI_CPU_WEIGHT
export CHARMC_SLOT_RESERVE=${CHARMC_SLOT_RESERVE:-2}
export CHARMI_TIMEOUT_SCALE=${CHARMI_TIMEOUT_SCALE:-3}
# ci.sh's work files go to disk, not the /tmp tmpfs (per-user quota; EDQUOT on 080eb0a0b): as in gate.sh.
export TMPDIR=${CHARMI_CI_TMPDIR:-$HOME/.cache/charmi-tmp/ci}
mkdir -p "$TMPDIR"
# Every stage runs here by default (no Mac offload); CHARMI_CI_REMOTE=HOST:STAGE,... opts back in.
# The performance stage waits for load < 6 below instead.
export CHARMI_CI_REMOTE=${CHARMI_CI_REMOTE-}
# ci.sh's wall-clock cap (a hang stopper, not a budget): the full ci.sh plus a parallel --bootstrap took 7206 s at
# load ~90 on d182ff04a with every stage still passing, so 2 h was too tight under load.
MASTER_CI_CI_TIMEOUT=${MASTER_CI_CI_TIMEOUT:-14400}
SCOPE="systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p OOMPolicy=continue -p CPUWeight=$MASTER_CI_CPU_WEIGHT -p IOWeight=$MASTER_CI_CPU_WEIGHT --"

# vendored_view: link vendored libraries through this tree's own view of the shared cache (tools/vendored_view.py,
# as the queue's stages do): charmc links the newest entry of a library, and another tree's recipe (sqlite with
# FTS5, 9eba6c9a3) must not be it.  Exports the view's variables; a tree from before the view keeps the cache.
vendored_view() {
    [ -f tools/vendored_view.py ] || return 0
    vars=$(python3 -I tools/vendored_view.py "$W/build/vendored-view") || { echo "NOTE vendored view not refreshed" >&2; return 0; }
    for kv in $vars; do export "${kv?}"; done
}

# checkout SHA: the worktree at SHA, its environment and HEAD's charmc (the wasm route); non-zero when that fails.
checkout() {
    git reset -q --hard "$1" && git clean -q -fd || return 1
    uv sync -q > /dev/null 2>&1 || return 1
    vendored_view
    # shellcheck disable=SC2086
    nice -n 10 "$HOME/.local/bin/charmc-slot" $SCOPE timeout 7200 uv run python tests/charmc/wasm_build.py > "$O/$1.build.log" 2>&1
}

# interp_audit SHA: once a UTC day, stage 0 through the C wasm interpreter (above).
interp_audit() {
    day=$(date -u +%F)
    [ "$(cat "$O/interp-audit.day" 2>/dev/null)" = "$day" ] && return 0
    # shellcheck disable=SC2086
    $SCOPE timeout 1800 sh bootstrap/wasm_bootstrap.sh --runtime interp --stop-after 0 --out build/wasm-audit-s0 > "$O/$1.audit.log" 2>&1 \
        || { echo "interp-audit: FAIL: C wasm interpreter Stage 0 audit failed" >> "$O/$1.audit.log"; return 1; }
    rm -rf build/wasm-audit-s0
    echo "interp-audit: PASS: interp Stage 0 ok" >> "$O/$1.audit.log"
    echo "$day" > "$O/interp-audit.day"
}

# publish_vsix SHA: package the VS Code extension with the tree's bundled wasm server.
publish_vsix() {
    command -v bun >/dev/null 2>&1 || return 0
    # shellcheck disable=SC2086
    "$HOME/.local/bin/charmc-slot" $SCOPE timeout 1800 sh -c 'cd editors/vscode && rm -f charmi-*.vsix && bun install --frozen-lockfile && bun run package' \
        > "$O/$1.vsix.log" 2>&1 || return 1
    vsix=$(ls -1 editors/vscode/charmi-*.vsix 2>/dev/null | head -1)
    [ -n "$vsix" ] && [ -f "$vsix" ] || return 1
    cp -f "$vsix" "$O/$1.vsix" && cp -f "$vsix" "$O/charmi-latest.vsix.tmp" && mv -f "$O/charmi-latest.vsix.tmp" "$O/charmi-latest.vsix"
}

# stage_of LABEL: the ci.sh stage a row of its table belongs to (tools/affected.py --stage-of).
stage_of() { python3 -I tools/affected.py --stage-of "$1" | sed 's/^charmc_build$/charmc/'; }

# stage_costs LOG: `<stage> <seconds>` per failing row of ci.sh's table in LOG, cheapest first.
stage_costs() {
    sed -n '/^ci.sh stage/,$p' "$1" | grep ' FAIL ' | sed 's/^  //' | while read -r row; do
        echo "$(stage_of "$(echo "$row" | sed 's/ *FAIL .*//')") $(echo "$row" | awk '{print $NF}')"
    done | sort -k2 -n
}

# cheapest_stage COSTS STAGES: the cheapest of STAGES (words) that COSTS (stage_costs' output) names ("" when none).
cheapest_stage() {
    echo "$1" | while read -r stage _; do
        case " $2 " in *" $stage "*) echo "$stage"; break ;; esac
    done
}

# first_test LOG: the first failing test or case a log names.
first_test() {
    grep -m1 -E '^(FAIL|ERROR)(:| )' "$1" 2>/dev/null | sed -E 's/^(FAIL|ERROR):? +//' | awk '{print $1}'
}

# The bisect's steps run at the lowest weights and 2 jobs (a step is a build and a test run beside the train's gates),
# each in a scope unit of its own so that step_run can stop it whole (killing systemd-run alone leaves ci.sh's jobs).
BISECT_WEIGHT=${MASTER_CI_BISECT_WEIGHT:-1}
BISECT_UNIT=charmi-masterci-step-$$
BISECT_SCOPE="systemd-run --user --scope -q --unit=$BISECT_UNIT --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p OOMPolicy=continue -p CPUWeight=$BISECT_WEIGHT -p IOWeight=$BISECT_WEIGHT --"
BISECT_ENV="CHARMI_CI_JOBS=2 CHARMI_TEST_JOBS=2 CHARMI_CPU_WEIGHT=$BISECT_WEIGHT CHARMI_IO_WEIGHT=$BISECT_WEIGHT"

# step_run CMD...: CMD in the background; every 60 s bisect_stop decides whether it is still worth finishing.  Returns
# CMD's status, or 125 (stopped: bisect_note set, the scope stopped) when it is not.
step_run() {
    "$@" &
    spid=$!
    waited=0
    while kill -0 "$spid" 2>/dev/null; do
        sleep 5
        waited=$((waited + 5))
        [ "$waited" -ge 60 ] || continue
        waited=0
        if reason=$(bisect_stop "$sha"); then
            bisect_note=$reason
            echo "bisect: stopped mid-step at $c: $reason"
            systemctl --user stop "$BISECT_UNIT.scope" 2>/dev/null
            wait "$spid" 2>/dev/null
            return 125
        fi
    done
    wait "$spid"
}

# bisect_check COMMIT STAGES BS LOG: the failing ci STAGES (and the bootstrap when BS) at COMMIT.  0 passes, 1 fails
# (or the HEAD build did), 2 stopped.  A corpus failure that named its tests (bisect_items, from base-results) re-runs
# only those tests, as the queue's probes do, not the whole stage.
bisect_check() {
    if ! checkout "$1"; then echo "the HEAD build failed" > "$4"; return 1; fi
    : > "$4"
    if [ "$2" = corpus ] && [ -n "$bisect_items" ]; then
        # shellcheck disable=SC2046,SC2086
        step_run env $BISECT_ENV $BISECT_SCOPE timeout 3600 ./x test --local $(for t in $bisect_items; do echo "-k $t"; done) >> "$4" 2>&1
        rc=$?
        [ "$rc" -ne 125 ] || return 2
        [ "$rc" -eq 0 ] || return 1
    elif [ -n "$2" ]; then
        # shellcheck disable=SC2086
        step_run env $BISECT_ENV $BISECT_SCOPE timeout $MASTER_CI_CI_TIMEOUT ./ci.sh "--only=$(echo $2 | tr ' ' ',')" >> "$4" 2>&1
        rc=$?
        [ "$rc" -ne 125 ] || return 2
        [ "$rc" -eq 0 ] || return 1
    fi
    if [ -n "$3" ]; then
        # shellcheck disable=SC2086
        step_run env $BISECT_ENV $BISECT_SCOPE timeout $MASTER_CI_CI_TIMEOUT ./ci.sh --bootstrap >> "$4" 2>&1
        rc=$?
        [ "$rc" -ne 125 ] || return 2
        [ "$rc" -eq 0 ] || return 1
    fi
    return 0
}

# bisect_walk TOP STAGES BS: TOP is known to fail; walks the first-parent commits between `green` (GOOD) and TOP,
# newest first, to the first failing one after a passing one: culprit.  steps and the cap are shared; `stopped`
# is set when bisect_stop ended the walk.
bisect_walk() {
    culprit=$1
    for c in $(git -C "$R" rev-list --first-parent "$good..$1" | tail -n +2); do
        [ "$steps" -ge "$STEPS" ] && { bisect_note="stopped after $STEPS steps"; break; }
        [ "$steps" -eq 0 ] || yield_between_steps
        if reason=$(bisect_stop "$sha"); then bisect_note=$reason; stopped=1; break; fi
        steps=$((steps + 1))
        bisect_check "$c" "$2" "$3" "$O/$sha.bisect-$c.log"
        rc=$?
        echo "bisect: $c $([ $rc = 0 ] && echo passes || echo fails)"
        [ "$rc" -ne 2 ] || { stopped=1; break; }
        [ "$rc" -eq 0 ] && break
        culprit=$c
    done
}

# The tiers (scratch plan queue-v2, stage 2: a verdict in < 30 min, not every 2 h).  T1 -- the HEAD build, the
# bootstrap fixpoint and the corpus (master_ci_verdict.T1_CI_STAGES) -- is the verdict in `latest`: a T1 RED is
# bisected and reverts its culprit (fast_lane.REVERT_STAGES).  T2 -- every other ci.sh stage -- runs after a T1 GREEN,
# writes `latest-t2` and is only logged.  A part that runs out of time (exit 124) is run once more, alone and at half
# the jobs; out of time again, the verdict is `INFRA <stages>` (the machine, not the code: never RED, never bisected).
# Every finished stage's items go to the base-results cache the queue reads (tools/coord/base_results.py).
MASTER_CI_T1_TIMEOUT=${MASTER_CI_T1_TIMEOUT:-5400}
MASTER_CI_T2_MAX_AGE=${MASTER_CI_T2_MAX_AGE:-10800}
VERDICT="python3 -I tools/coord/master_ci_verdict.py"
HALF_JOBS=$(( (CHARMI_CI_JOBS + 1) / 2 ))

# The timeout of a T1 part is twice the median of its last 5 passing runs (`$O/t1-times`; at least the constant above,
# at most 3x it); the second try, at half the jobs, gets double.  Bootstrap and the corpus run one after the other when
# the load is above the job count (two at once, each at full jobs, timed out twice at load ~50: 2026-11-28).
T1_TIMES=$O/t1-times
T1_SCALE=1
# timed_part NAME SECONDS_DEFAULT CMD...: CMD under its budget; a pass is recorded in T1_TIMES.
timed_part() {
    local name=$1 default=$2 t0 rc budget
    shift 2
    budget=$(( $($VERDICT budget "$T1_TIMES" "$name" "$default") * T1_SCALE ))
    t0=$(date +%s)
    timeout "$budget" "$@"
    rc=$?
    [ $rc -ne 0 ] || $VERDICT time "$T1_TIMES" "$name" $(( $(date +%s) - t0 ))
    return $rc
}
# bootstrap_run JOBS: T1's `ci.sh --bootstrap`.
bootstrap_run() {
    # shellcheck disable=SC2086
    CHARMI_CI_JOBS=$1 CHARMI_TEST_JOBS=$1 timed_part bootstrap $MASTER_CI_T1_TIMEOUT $SCOPE ./ci.sh --no-preflight --bootstrap > "$O/$sha.bs.log" 2>&1
}
# t1_run JOBS: T1's ci.sh stages.
t1_run() {
    # shellcheck disable=SC2086
    CHARMI_CI_JOBS=$1 timed_part ci $MASTER_CI_T1_TIMEOUT $SCOPE ./ci.sh --no-preflight --only=$T1_STAGES > "$O/$sha.main.log" 2>&1
}
# t2_run JOBS: T2, which also publishes the IR keys (cross, static) for later --affected runs.
t2_run() {
    # shellcheck disable=SC2086
    CHARMI_CI_JOBS=$1 CHARMI_IRHASH_PUBLISH=$IR/$sha.json $SCOPE timeout $MASTER_CI_CI_TIMEOUT ./ci.sh --no-preflight --cache-rotate --only=$T2_STAGES > "$O/$sha.t2.log" 2>&1
}
# again_if_late NAME RC FN: RC, or FN's status when RC is a timeout: FN once more at HALF_JOBS (alone on the run).
again_if_late() {
    [ "$2" -eq 124 ] || return "$2"
    echo "master-ci: $sha $1 ran out of time at load $(cut -d' ' -f1 /proc/loadavg); once more at $HALF_JOBS jobs"
    T1_SCALE=2
    "$3" "$HALF_JOBS"
    local rc=$?
    T1_SCALE=1
    return $rc
}
# t2_due: T2 runs on this master unless a newer one waits for its T1 and the last T2 verdict is recent (coalescing:
# the newest trunk is tested first, but T2 is never starved for more than MASTER_CI_T2_MAX_AGE seconds).
t2_due() {
    next=$(newest) || return 0
    [ "$next" != "$sha" ] && [ ! -e "$O/$next.out" ] || return 0
    [ -f "$O/latest-t2" ] || return 0
    [ $(( $(date +%s) - $(stat -c %Y "$O/latest-t2") )) -ge "$MASTER_CI_T2_MAX_AGE" ]
}
# perf_retry: a performance budget that fails alone in T2 is re-run (twice at most) alone on the machine, as gate.sh
# does; 0 when a re-run passes.
perf_retry() {
    table=$(sed -n '/^ci.sh stage/,$p' "$O/$sha.t2.log")
    [ -n "$table" ] && [ "$(echo "$table" | grep ' FAIL ' | grep -vc 'performance (serial)')" -eq 0 ] \
        && echo "$table" | grep -q 'performance (serial) *FAIL' || return 1
    for try in 1 2; do
        # CLAUDE.md: a budget failure is checked on an idle machine; wait (up to 30 min) for the 1-min load to
        # drop below 6, as gate.sh does (not when the stage runs on the remote: ./ci.sh --only below sends it there)
        w=0; while [ -z "$CHARMI_CI_REMOTE" ] && [ "$(cut -d' ' -f1 /proc/loadavg | cut -d. -f1)" -ge 6 ] && [ $w -lt 1800 ]; do sleep 30; w=$((w+30)); done
        echo "PERF RETRY $try at load $(cut -d' ' -f1 /proc/loadavg) after waiting $w s" >> "$O/$sha.t2.log"
        # shellcheck disable=SC2086
        ( flock 7; $SCOPE timeout 1800 ./ci.sh --only=performance ) 7>"$T/perf.lock" \
            > "$O/$sha.perf$try.log" 2>&1 && { echo "PERF RETRY $try PASS" >> "$O/$sha.t2.log"; return 0; }
    done
    return 1
}

t0=$(date +%s)
checkout "$sha"
c=$?
# a HEAD build out of time is load, not code (9f9c5ec0c, 2026-11-28: 3983 s at load 65, then it succeeded): once more
# (tests/charmc/wasm_build.py caches by tree hash host-wide, so the queue's and agents' builds of this tree are shared)
checkout_again() { checkout "$sha"; }
again_if_late "HEAD build" "$c" checkout_again; c=$?
# the tiers as this tree defines them (after the checkout: the worktree held the previous master until now)
T1_STAGES=$($VERDICT tiers | sed -n 's/^t1 //p')
T2_STAGES=$($VERDICT tiers | sed -n 's/^t2 //p')
if [ "$c" -ne 0 ]; then
    line=$($VERDICT judge "$sha" --record "build:$c:$O/$sha.build.log")
else
    # The vendored libraries first (ci.sh does it too; here once, before its two concurrent runs).
    # shellcheck disable=SC2086
    for vt in host wasm32-wasi; do
        nice -n 10 $SCOPE timeout 7200 uv run --group libcbuild python tools/vendored.py --targets "$vt" >> "$O/$sha.vendored.log" 2>&1 || true
    done
    # The heavy stages.  The tree passed preflight at its gate or fast-lane landing, so ci.sh skips it
    # (--no-preflight; it took 3086 s under load on c36d12068 and finds nothing on master).
    t_wait=$(date +%s)
    take_slots run
    heavy_wait
    rm -f "$O/wanted"
    echo "master-ci: $sha (slots after $(( $(date +%s) - t_wait )) s)"
    if $VERDICT serial "$(cut -d' ' -f1 /proc/loadavg)" "$CHARMI_CI_JOBS"; then
        echo "master-ci: $sha load above $CHARMI_CI_JOBS: bootstrap, then the corpus"
        bootstrap_run "$CHARMI_CI_JOBS"
        b=$?
        t1_run "$CHARMI_CI_JOBS"
        a=$?
    else
        bootstrap_run "$CHARMI_CI_JOBS" &
        bpid=$!
        t1_run "$CHARMI_CI_JOBS"
        a=$?
        wait $bpid
        b=$?
    fi
    again_if_late bootstrap "$b" bootstrap_run; b=$?
    again_if_late "T1 ci.sh" "$a" t1_run; a=$?
    audit=0
    interp_audit "$sha" || audit=1
    line=$($VERDICT judge "$sha" --record "bootstrap:$b:$O/$sha.bs.log" "ci:$a:$O/$sha.main.log:$T1_STAGES" \
        "audit:$audit:$O/$sha.audit.log")
fi
[ -n "$line" ] || line="$sha RED master-ci-verdict"  # the judge itself failed: say so, never GREEN
release_slots
verdict=$(echo "$line" | cut -d' ' -f2)
fail=""
[ "$verdict" != RED ] || fail=$(echo "$line" | cut -d' ' -f3-)
date -u +%F > "$O/full.day"
# A RED verdict is `latest` at once, not after the bisect (hours): queue_waiting's age and `./x st` see it.  Not
# <sha>.out: skip_run keys on that, and a bisect that is killed must run again.
[ -z "$fail" ] || { echo "$sha RED $fail" > "$O/latest"; echo "master-ci: $sha RED $fail: verdict written"; }

bisect_note=""
vsix_note=""
culprit=""
ci_note=""
if [ "$verdict" = INFRA ]; then
    bisect_note="out of time twice (load $(cut -d' ' -f1 /proc/loadavg)): the machine, not the code; no bisect"
elif [ "$verdict" = GREEN ]; then
    echo "$sha" > "$O/t1-green"
else
    # The bisect: the commits after the last T1 GREEN (else the `green` tag) on master's first-parent line, newest
    # first.  The failing corpus tests are read now, while the worktree is at $sha.
    bisect_items=$($VERDICT items "$sha" corpus | tr '\n' ' ')
    vcs -C "$R" fetch origin "+refs/tags/green:refs/tags/green" 2>/dev/null
    good=$(git -C "$R" rev-parse -q --verify "$(cat "$O/t1-green" 2>/dev/null)^{commit}" \
        || git -C "$R" rev-parse -q --verify "refs/tags/green^{commit}")
    case " $fail " in *" ci.sh("*) ci_note="ci.sh died before its table (see $sha.main.log)" ;; esac
    ci_stages=$(echo " $fail " | sed 's/ bootstrap / /g; s/ charmc-build / /g; s/ interp-audit / /g; s/ ci\.sh([^ ]*) / /g' \
        | xargs)
    case " $fail " in *" bootstrap "*) bs=1 ;; *) bs="" ;; esac
    if [ -z "$good" ]; then
        bisect_note="no green tag: no bisect"
    elif [ -z "$ci_stages" ] && [ -z "$bs" ]; then
        bisect_note="${ci_note:-only the HEAD build or the interpreter audit failed}: no bisect"
    else
        [ -z "$ci_note" ] || bisect_note="$ci_note; the bisect covers the other failures only"
        if ! take_slots bisect "$sha"; then
            bisect_note="no bisect: $SLOT_NOTE; the newest master runs next"
            echo "master-ci: $bisect_note"
        else
        echo "$sha bisect $(date -u +%FT%TZ)" > "$O/running"
        steps=0
        stopped=""
        # Only the cheapest failing ci stage bisects (2676fa4b4: `std` 28 s, not seven stages and the bootstrap, ~50 min
        # a step); the other failures are confirmed once at the culprit's parent, and the walk goes on from there when
        # they still fail.  The bootstrap bisects alone only when it is the only failure.
        costs=$(stage_costs "$O/$sha.main.log")  # now: stage_of needs this tree's tools/, the walk checks out older ones
        by=$(cheapest_stage "$costs" "$ci_stages")
        if [ -n "$by" ]; then
            rest=$(echo " $ci_stages " | sed "s/ $by / /" | xargs)
            rest_bs=$bs
            walk_bs=""
            echo "bisect: by $by ($(echo "$costs" | awk -v s="$by" '$1 == s {print $2; exit}') s); others: ${rest:-none}${rest_bs:+ bootstrap}"
        else
            by=$ci_stages; rest=""; rest_bs=""; walk_bs=$bs
        fi
        top=$sha
        while :; do
            bisect_walk "$top" "$by" "$walk_bs"
            [ -z "$stopped" ] && [ -n "$rest$rest_bs" ] && [ "$steps" -lt "$STEPS" ] || break
            parent=$(git -C "$R" rev-parse -q --verify "$culprit^") && [ "$parent" != "$good" ] || break
            steps=$((steps + 1))
            c=$parent
            bisect_check "$parent" "$rest" "$rest_bs" "$O/$sha.bisect-$parent.log"
            rc=$?
            echo "bisect: confirm ${rest}${rest_bs:+ bootstrap} at $(echo "$parent" | cut -c1-9): $([ $rc = 0 ] && echo passes || echo fails)"
            [ "$rc" -ne 2 ] || { stopped=1; break; }
            if [ "$rc" -eq 0 ]; then
                bisect_note="${bisect_note:+$bisect_note; }other stages pass at $(echo "$parent" | cut -c1-9): same culprit assumed"
                break
            fi
            top=$parent
            by=$(cheapest_stage "$costs" "$rest")
            if [ -n "$by" ]; then rest=$(echo " $rest " | sed "s/ $by / /" | xargs); walk_bs=""
            else by=$rest; rest=""; walk_bs=$rest_bs; rest_bs=""; fi
        done
        # a stopped bisect names no culprit: the range is not narrowed (a revert needs one)
        [ -z "$stopped" ] || culprit=""
        [ -n "$stopped" ] || rm -f "$O/deferred"
        release_slots
        cl=$O/$sha.main.log
        [ "$culprit" = "$sha" ] || cl=$O/$sha.bisect-$culprit.log
        if [ -n "$culprit" ]; then
            subject=$(git -C "$R" log -1 --format=%s "$culprit")
            who=$(echo "$subject" | sed -n 's/^\([A-Za-z0-9 ._-]\{1,24\}\):.*/\1/p' | tr ' ' '-')
            [ -n "$who" ] || who=$(git -C "$R" log -1 --format=%an "$culprit" | tr ' ' '-')
            stage=$(echo "$fail" | awk '{print $1}')
            echo "$culprit $who $stage $(first_test "$cl")" > "$O/culprit"
        fi
        fi
    fi
    line="$sha RED $fail${culprit:+ culprit $culprit}"
fi
{
    echo "master-ci $sha, $(( $(date +%s) - t0 )) s, finished $(date -u +%FT%TZ)"
    sed -n '/^ci.sh stage/,$p' "$O/$sha.main.log" 2>/dev/null
    grep -E '^(bootstrap|stage[23]|bootstrap_corpus)' "$O/$sha.bs.log" 2>/dev/null | tail -8
    grep -E '^irhash|IR keys' "$O/$sha.main.log" 2>/dev/null | tail -2
    grep '^interp-audit' "$O/$sha.audit.log" 2>/dev/null | tail -1
    [ -z "$vsix_note" ] || echo "$vsix_note"
    [ -z "$culprit" ] || echo "culprit: $(cat "$O/culprit")"
    [ -z "$bisect_note" ] || echo "note: $bisect_note"
    echo "$line"
} > "$O/$sha.out"
echo "$line" > "$O/latest"
echo "$line"

# T2, after a T1 GREEN.  `green` (checkpoint tags, seed refreshes) and the VS Code artifact need both tiers GREEN.
if [ "$verdict" = GREEN ] && t2_due; then
    echo "$sha T2 $(date -u +%FT%TZ)" > "$O/running"
    t2_run "$CHARMI_CI_JOBS"
    a2=$?
    again_if_late T2 "$a2" t2_run; a2=$?
    [ "$a2" -eq 0 ] || ! perf_retry || a2=0
    line2=$($VERDICT judge "$sha" --record "ci:$a2:$O/$sha.t2.log:$T2_STAGES")
    [ -n "$line2" ] || line2="$sha RED master-ci-verdict"
    t2_note=""
    if [ "$(echo "$line2" | cut -d' ' -f2)" = GREEN ]; then
        git -C "$R" tag -f green "$sha" > /dev/null && git -C "$R" push -q -f origin refs/tags/green \
            || t2_note="WARN: the green tag was not pushed"
        if publish_vsix "$sha"; then
            [ -f "$O/$sha.vsix" ] && t2_note="${t2_note:+$t2_note; }vsix: $O/$sha.vsix ($O/charmi-latest.vsix)"
        else
            t2_note="${t2_note:+$t2_note; }WARN: vsix packaging failed (see $sha.vsix.log)"
        fi
    fi
    {
        echo "T2 $sha, finished $(date -u +%FT%TZ)"
        sed -n '/^ci.sh stage/,$p' "$O/$sha.t2.log" 2>/dev/null
        grep -E '^irhash|IR keys' "$O/$sha.t2.log" 2>/dev/null | tail -2
        [ -z "$t2_note" ] || echo "note: $t2_note"
        echo "T2 $line2"
    } >> "$O/$sha.out"
    echo "$line2" > "$O/latest-t2"
    echo "T2 $line2"
elif [ "$verdict" = GREEN ]; then
    echo "T2 skipped: a newer master waits for its T1" >> "$O/$sha.out"
fi
# a master that landed during this run (the push's `systemctl start` was a no-op while it ran) gets its run now
release_slots
newest_now=$(newest) && [ "$newest_now" != "$sha" ] && exec "$0"
# keep the newest 40 runs' files
ls -1t "$O"/*.out 2>/dev/null | tail -n +41 | while read -r f; do rm -f "${f%.out}".*; done
ls -1t "$IR"/*.json 2>/dev/null | tail -n +41 | xargs -r rm -f
exit 0
