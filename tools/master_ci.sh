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
# GREEN: the tag `green` moves to the commit (pushed to origin, `git push -f origin green`); checkpoint-N tags and
# wasm seed refreshes (docs/bootstrap.md) are cut only from green commits.
# RED: the run bisects between `green` and the red commit, newest first along the first parents, running only the
# failing stages (`./ci.sh --only=...`, `./ci.sh --bootstrap`), at most CHARMI_BISECT_STEPS (8) commits; the first
# commit after the newest passing one is the culprit, written to ~/.cache/charmi-tmp/master-ci/culprit as
# `<sha> <lane-or-author> <stage> <first failing test>`.  It is then fixed or reverted at once.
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
#     latest          `<sha> GREEN|RED <failing stages> [culprit <sha>]` of the newest finished run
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
# and yields at each step boundary only to full gates and the queue (it goes ahead of waiting smoke gates).
# Every compile runs in a capped scope of charmi.slice (CLAUDE.md).
#
# Environment: CHARMI_CI_REMOTE (default empty: every stage runs here), CHARMI_MASTER_REPO (default /home/user/source/charmi: where origin is fetched),
# CHARMI_MASTER_WORKTREE (default /home/user/source/charmi-masterci), CHARMI_IRHASH_DIR, CHARMI_BISECT_STEPS.
# no -e: a=$? and b=$? keep the stages' statuses; a failed stage is a verdict, not an abort
R=${CHARMI_MASTER_REPO:-/home/user/source/charmi}
ORIGIN_TRUNK=origin/$(cat "$R/tools/TRUNK")  # the trunk (tools/TRUNK)
W=${CHARMI_MASTER_WORKTREE:-/home/user/source/charmi-masterci}
T=$HOME/.cache/charmi-tmp
O=$T/master-ci
IR=${CHARMI_IRHASH_DIR:-$HOME/.cache/charmi-ci/irhash}
STEPS=${CHARMI_BISECT_STEPS:-8}
mkdir -p "$O" "$IR" || exit 2
exec 8>"$O/run.lock"
flock -n 8 || { echo "master-ci: a run is in progress ($(cat "$O/running" 2>/dev/null))"; exit 0; }

newest() {
    git -C "$R" fetch -q origin || return 1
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
take_slots() {
    [ "$1" = run ] && return 0
    exec 9>"$T/gate.lock" 6>"$T/gate-smoke.lock"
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
    git -C "$R" worktree add -q --detach "$W" "$sha" || exit 1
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
SCOPE="systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p OOMPolicy=continue -p CPUWeight=$MASTER_CI_CPU_WEIGHT -p IOWeight=$MASTER_CI_CPU_WEIGHT --"

# checkout SHA: the worktree at SHA, its environment and HEAD's charmc (the wasm route); non-zero when that fails.
checkout() {
    git reset -q --hard "$1" && git clean -q -fd || return 1
    uv sync -q > /dev/null 2>&1 || return 1
    # shellcheck disable=SC2086
    nice -n 10 "$HOME/.local/bin/charmc-slot" $SCOPE timeout 3600 uv run python tests/charmc/wasm_build.py > "$O/$1.build.log" 2>&1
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

# failing LOG: the failing rows of ci.sh's table in LOG, as its stage names.
failing() {
    # (the labels' stage names come from ci.sh itself: tools/affected.py --stage-of)
    sed -n '/^ci.sh stage/,$p' "$1" | grep ' FAIL ' | sed 's/^  //; s/ *FAIL .*//' | while read -r label; do
        python3 -I tools/affected.py --stage-of "$label"
    done | sed 's/^charmc_build$/charmc/' | sort -u | tr '\n' ' '
}

# first_test LOG: the first failing test or case a log names.
first_test() {
    grep -m1 -E '^(FAIL|ERROR)(:| )' "$1" 2>/dev/null | sed -E 's/^(FAIL|ERROR):? +//' | awk '{print $1}'
}

t0=$(date +%s)
fail=""
ci_note=""
if ! checkout "$sha"; then
    fail="charmc-build"
else
    # The vendored libraries first (ci.sh does it too; here once, before its two concurrent runs).
    # shellcheck disable=SC2086
    for vt in host wasm32-wasi; do
        nice -n 10 $SCOPE timeout 7200 uv run --group libcbuild python tools/vendored.py --targets "$vt" >> "$O/$sha.vendored.log" 2>&1 || true
    done
    # The heavy stages: both slots, from here to release_slots.  The tree passed preflight at its gate or fast-lane
    # landing, so ci.sh skips it (--no-preflight; it took 3086 s under load on c36d12068 and finds nothing on master).
    t_wait=$(date +%s)
    take_slots run
    rm -f "$O/wanted"
    echo "master-ci: $sha (slots after $(( $(date +%s) - t_wait )) s)"
    # shellcheck disable=SC2086
    CHARMI_TEST_JOBS=4 $SCOPE timeout 7200 ./ci.sh --no-preflight --bootstrap > "$O/$sha.bs.log" 2>&1 &
    bpid=$!
    # shellcheck disable=SC2086
    CHARMI_IRHASH_PUBLISH=$IR/$sha.json $SCOPE timeout 7200 ./ci.sh --no-preflight --cache-rotate > "$O/$sha.main.log" 2>&1
    a=$?
    wait $bpid
    b=$?
    table=$(sed -n '/^ci.sh stage/,$p' "$O/$sha.main.log")
    # A performance budget that fails alone is re-run (twice at most) alone on the machine, as gate.sh does.
    if [ "$a" -ne 0 ] && [ -n "$table" ] && [ "$(echo "$table" | grep ' FAIL ' | grep -vc 'performance (serial)')" -eq 0 ] \
            && echo "$table" | grep -q 'performance (serial) *FAIL'; then
        for try in 1 2; do
            # CLAUDE.md: a budget failure is checked on an idle machine; wait (up to 30 min) for the 1-min load to
            # drop below 6, as gate.sh does (not when the stage runs on the remote: ./ci.sh --only below sends it there)
            w=0; while [ -z "$CHARMI_CI_REMOTE" ] && [ "$(cut -d' ' -f1 /proc/loadavg | cut -d. -f1)" -ge 6 ] && [ $w -lt 1800 ]; do sleep 30; w=$((w+30)); done
            echo "PERF RETRY $try at load $(cut -d' ' -f1 /proc/loadavg) after waiting $w s" >> "$O/$sha.main.log"
            # shellcheck disable=SC2086
            ( flock 7; $SCOPE timeout 1800 ./ci.sh --only=performance ) 7>"$T/perf.lock" \
                > "$O/$sha.perf$try.log" 2>&1 && { a=0; echo "PERF RETRY $try PASS" >> "$O/$sha.main.log"; break; }
        done
    fi
    if [ "$a" -ne 0 ]; then
        stages=$(failing "$O/$sha.main.log")
        if [ -z "$stages" ]; then
            # ci.sh died before its table: killed (exit 137 or 143, e.g. its scope's MemoryMax: systemd stops a scope
            # after an oom-kill in it, which ends ci.sh with SIGTERM) or failed before any stage ran.  No stage to
            # bisect with --only, so no bisect (an --only of no real stage passes on every commit).
            fail="ci.sh(exit-$a,no-table)"
            case $a in
                137|143) ci_note="ci.sh was killed (exit $a) before its table (an oom-kill in charmi.slice in"
                    ci_note="$ci_note journalctl --user, or ~/.local/state/charmi-rss-guard.log?)" ;;
                *) ci_note="ci.sh exited $a before its table (see $sha.main.log)" ;;
            esac
        else
            fail=$stages
        fi
    fi
    [ "$b" -eq 0 ] || fail="$fail bootstrap"
    interp_audit "$sha" || fail="$fail interp-audit"
fi
release_slots
fail=$(echo $fail)
date -u +%F > "$O/full.day"

bisect_note=""
vsix_note=""
culprit=""
if [ -z "$fail" ]; then
    line="$sha GREEN"
    git -C "$R" tag -f green "$sha" > /dev/null && git -C "$R" push -q -f origin refs/tags/green \
        || bisect_note="WARN: the green tag was not pushed"
    if publish_vsix "$sha"; then
        [ -f "$O/$sha.vsix" ] && vsix_note="vsix: $O/$sha.vsix ($O/charmi-latest.vsix)"
    else
        bisect_note="${bisect_note:+$bisect_note; }WARN: vsix packaging failed (see $sha.vsix.log)"
    fi
else
    # The bisect: the commits after `green` on master's first-parent line, newest first.
    git -C "$R" fetch -q -f origin "refs/tags/green:refs/tags/green" 2>/dev/null
    good=$(git -C "$R" rev-parse -q --verify "refs/tags/green^{commit}")
    ci_stages=$(echo " $fail " | sed 's/ bootstrap / /g; s/ charmc-build / /g; s/ interp-audit / /g; s/ ci\.sh([^ ]*) / /g' \
        | xargs)
    case " $fail " in *" bootstrap "*) bs=1 ;; *) bs="" ;; esac
    if [ -z "$good" ]; then
        bisect_note="no green tag: no bisect"
    elif [ -z "$ci_stages" ] && [ -z "$bs" ]; then
        bisect_note="${ci_note:-only the HEAD build or the interpreter audit failed}: no bisect"
    else
        [ -z "$ci_note" ] || bisect_note="$ci_note; the bisect covers the other failures only"
        take_slots bisect
        echo "$sha bisect $(date -u +%FT%TZ)" > "$O/running"
        culprit=$sha
        steps=0
        for c in $(git -C "$R" rev-list --first-parent "$good..$sha" | tail -n +2); do
            [ "$steps" -ge "$STEPS" ] && { bisect_note="stopped after $STEPS steps"; break; }
            [ "$steps" -eq 0 ] || yield_between_steps
            # master moved on to a GREEN commit meanwhile: the culprit is fixed, more steps only hold the slots
            if next=$(newest) && record_if_gated "$next" > /dev/null && [ "$next" != "$sha" ] \
                    && grep -q " GREEN$" "$O/$next.out" 2>/dev/null; then
                bisect_note="stopped: master is GREEN again at $next"; break
            fi
            steps=$((steps + 1))
            log=$O/$sha.bisect-$c.log
            ok=1
            if ! checkout "$c"; then
                ok=0; echo "the HEAD build failed" > "$log"
            else
                if [ -n "$ci_stages" ]; then
                    # shellcheck disable=SC2086
                    $SCOPE timeout 7200 ./ci.sh "--only=$(echo $ci_stages | tr ' ' ',')" > "$log" 2>&1 || ok=0
                fi
                if [ -n "$bs" ]; then
                    # shellcheck disable=SC2086
                    CHARMI_TEST_JOBS=4 $SCOPE timeout 7200 ./ci.sh --bootstrap >> "$log" 2>&1 || ok=0
                fi
            fi
            echo "bisect: $c $([ $ok = 1 ] && echo passes || echo fails)"
            [ "$ok" = 1 ] && break
            culprit=$c
        done
        release_slots
        cl=$O/$sha.main.log
        [ "$culprit" = "$sha" ] || cl=$O/$sha.bisect-$culprit.log
        subject=$(git -C "$R" log -1 --format=%s "$culprit")
        who=$(echo "$subject" | sed -n 's/^\([A-Za-z0-9 ._-]\{1,24\}\):.*/\1/p' | tr ' ' '-')
        [ -n "$who" ] || who=$(git -C "$R" log -1 --format=%an "$culprit" | tr ' ' '-')
        stage=$(echo "$fail" | awk '{print $1}')
        echo "$culprit $who $stage $(first_test "$cl")" > "$O/culprit"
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
# a master that landed during this run (the push's `systemctl start` was a no-op while it ran) gets its run now
release_slots
newest_now=$(newest) && [ "$newest_now" != "$sha" ] && exec "$0"
# keep the newest 40 runs' files
ls -1t "$O"/*.out 2>/dev/null | tail -n +41 | while read -r f; do rm -f "${f%.out}".*; done
ls -1t "$IR"/*.json 2>/dev/null | tail -n +41 | xargs -r rm -f
exit 0
