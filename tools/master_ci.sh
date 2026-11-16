#!/bin/sh
# tools/master_ci.sh -- the full tier on each new origin/master (decisions D-1479, D-1480).
#
# Lanes land on a smoke gate (`gate.sh smoke`) or, for the test machinery and charmc's target, link and backend
# files, a full one (`gate.sh full`: `./ci.sh --affected` beside `./ci.sh --bootstrap --affected`).  This script is
# the other half: on each new origin/master (several pushes since the last run coalesce into one run of the newest)
# it runs every stage of `./ci.sh` and `./ci.sh --bootstrap` in a worktree of its own, like a full gate (two capped
# scopes side by side, CHARMI_CI_JOBS=8), and publishes the IR keys of that commit with its cross and static
# results (~/.cache/charmi-ci/irhash/<sha>.json), which later --affected runs compare against.
#
# GREEN: the tag `green` moves to the commit (pushed to origin, `git push -f origin green`); checkpoint-N tags and
# seeds (docs/bootstrap.md, scripts/seed_check.sh) are cut only from green commits.
# RED: the run bisects between `green` and the red commit, newest first along the first parents, running only the
# failing stages (`./ci.sh --only=...`, `./ci.sh --bootstrap`), at most CHARMI_BISECT_STEPS (8) commits; the first
# commit after the newest passing one is the culprit, written to ~/.cache/charmi-tmp/master-ci/culprit as
# `<sha> <lane-or-author> <stage> <first failing test>`.  It is then fixed or reverted at once.
#
# Run by the user timer charmi-master-ci.timer (every 10 minutes; the service runs the installed copy
# ~/.local/bin/charmi-master-ci, so a checkout never rewrites the running script):
#
#     install -m 755 tools/master_ci.sh ~/.local/bin/charmi-master-ci
#     systemctl --user start charmi-master-ci.timer        # (enable it to survive a reboot)
#
# Output, in ~/.cache/charmi-tmp/master-ci:
#     <sha>.out       the summary: both tiers' tables and results, the bisect, the last line as in `latest`
#     <sha>.main.log  ./ci.sh's whole output; <sha>.bs.log ./ci.sh --bootstrap's; <sha>.build.log the wasm route's
#                     HEAD build; <sha>.audit.log the chain audit (below); <sha>.vsix / <sha>.vsix.log the
#                     bundled VS Code extension artifact (when GREEN);
#                     <sha>.bisect-<sha2>.log each bisect step
#     charmi-latest.vsix  the newest GREEN commit's prebuilt VS Code extension (bundled wasm server)
#     latest          `<sha> GREEN|RED <failing stages> [culprit <sha>]` of the newest finished run
#     culprit         `<sha> <lane-or-author> <stage> <first failing test>` of the newest red run's bisect
#     running         `<sha> <start time>` while a run is in progress
#     chain-audit.day the UTC day of the last chain audit
#
# The chain audit (D-1951), once a day (the first run of each UTC day): the gates and the tests take HEAD's charmc
# from the wasm route (tests/charmc/wasm_build.py); this run also builds it through the Python-rooted chain
# (tests/charmc/build.py, charmi0-seed-1 then each link of bootstrap/chain.txt, then the wasm seed's commit when it
# comes after them, D-1953) and fails as `chain-audit` unless the two are byte-identical.  It is not bisected: a
# failure means the Python seed no longer reaches the wasm seed's commit through the links (a refresh that should
# have tagged the outgoing seed's commit, docs/bootstrap.md "Refreshing the seed"), or the two routes' builds of
# the seed's commit compile HEAD differently (docs/bootstrap.md "The chain").
#
# The gate slots (gate.lock; gate-smoke.lock, which only smoke gates take besides gate.lock; a full gate holds both):
# a run yields to the lanes -- it takes both slots only when no gate.sh is running or waiting and the merge queue
# is empty (queue_waiting) -- and a bisect yields
# only to full gates (it goes ahead of waiting smoke gates; one run at a time, run.lock).
# Every compile runs in a capped scope of charmi.slice (CLAUDE.md).
#
# Environment: CHARMI_CI_REMOTE (default machost:performance), CHARMI_MASTER_REPO (default /home/user/source/charmi: where origin is fetched),
# CHARMI_MASTER_WORKTREE (default /home/user/source/charmi-masterci), CHARMI_IRHASH_DIR, CHARMI_BISECT_STEPS.
R=${CHARMI_MASTER_REPO:-/home/user/source/charmi}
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
    git -C "$R" rev-parse origin/master
}
sha=$(newest) || { echo "master-ci: git fetch failed"; exit 1; }
if [ -e "$O/$sha.out" ]; then
    exit 0  # this master has had its run
fi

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
    [ -n "$(ls "$q/pending" "$q/train" 2>/dev/null | grep -v -e '^$' -e ':$')" ] || return 1
    [ -f "$O/latest" ] || return 0
    age=$(( $(date +%s) - $(stat -c %Y "$O/latest" 2>/dev/null || echo 0) ))
    [ "$age" -lt "$MASTER_CI_MAX_YIELD" ]
}
# take_slots MODE: both gate slots, yielding as above.
take_slots() {
    exec 9>"$T/gate.lock" 6>"$T/gate-smoke.lock"
    while :; do
        if [ -z "$(blocking "$1")" ] && ! queue_waiting && flock -n 9; then
            if flock -n 6; then
                # a lane that started waiting just now goes first
                [ -z "$(blocking "$1")" ] && return 0
                flock -u 6
            fi
            flock -u 9
        fi
        sleep 30
    done
}
release_slots() { flock -u 6; flock -u 9; }

trap 'rm -f "$O/running"' EXIT
t_wait=$(date +%s)
take_slots run
rm -f "$O/wanted"
# Pushes that landed while this run waited coalesce into it.
sha=$(newest) || { echo "master-ci: git fetch failed"; exit 1; }
[ -e "$O/$sha.out" ] && exit 0
echo "$sha $(date -u +%FT%TZ)" > "$O/running"
echo "master-ci: $sha (slots after $(( $(date +%s) - t_wait )) s)"

if [ ! -d "$W/.git" ] && [ ! -f "$W/.git" ]; then
    git -C "$R" worktree add -q --detach "$W" "$sha" || exit 1
fi
cd "$W" || exit 1

export CHARMI_CHAIN_LINKS=${CHARMI_CHAIN_LINKS:-$HOME/.cache/charmi-chain/links}
# 6, below the gates' 8: master-ci runs every stage (the gates only the affected ones), and its 8G main scope
# OOM-killed charmc at 12 jobs (2026-11-15) and again at 8 (b2228a79b, 2026-11-16: a false RED in corpus and lsp).
export CHARMI_CI_JOBS=${CHARMI_CI_JOBS:-6}
export CHARMI_TIMEOUT_SCALE=${CHARMI_TIMEOUT_SCALE:-3}
# The CPU-budget performance stage runs on the idle Mac (D-1481, ./ci.sh --remote; here when the Mac does not answer):
# on this host, at load 20-40, its budgets failed on load alone.  Every other stage stays on Linux: this run is the
# full tier the gates' offloaded stages rely on.  CHARMI_CI_REMOTE= (empty) turns it off.
export CHARMI_CI_REMOTE=${CHARMI_CI_REMOTE-machost:performance}
mkdir -p "$CHARMI_CHAIN_LINKS"
SCOPE="systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p OOMPolicy=continue -p CPUWeight=1000 --"

# checkout SHA: the worktree at SHA, its environment and HEAD's charmc (the wasm route); non-zero when that fails.
checkout() {
    git reset -q --hard "$1" && git clean -q -fd || return 1
    uv sync -q > /dev/null 2>&1 || return 1
    # shellcheck disable=SC2086
    "$HOME/.local/bin/charmc-slot" $SCOPE timeout 3600 uv run python tests/charmc/wasm_build.py > "$O/$1.build.log" 2>&1
}

# chain_audit SHA: once a UTC day, HEAD's charmc through the chain must equal the wasm route's (above).
chain_audit() {
    day=$(date -u +%F)
    [ "$(cat "$O/chain-audit.day" 2>/dev/null)" = "$day" ] && return 0
    # shellcheck disable=SC2086
    "$HOME/.local/bin/charmc-slot" $SCOPE timeout 7200 uv run python tests/charmc/build.py > "$O/$1.audit.log" 2>&1 \
        || { echo "chain-audit: FAIL: the chain did not build HEAD" >> "$O/$1.audit.log"; return 1; }
    chain=$(CHARMI_HEAD_ROUTE=chain python3 -I tests/compiler.py)
    wasm=$(CHARMI_HEAD_ROUTE=wasm python3 -I tests/compiler.py)
    if ! cmp "$chain" "$wasm" >> "$O/$1.audit.log" 2>&1; then
        echo "chain-audit: FAIL: the chain's HEAD charmc $chain differs from the wasm route's $wasm" >> "$O/$1.audit.log"
        return 1
    fi
    # Audit the zero-dependency C Wasm interpreter (`bootstrap/wasm.c`, Stage 0) daily as well, since day-to-day builds
    # use `wasmtime` when installed (`CHARMI_WASM_RUNTIME=auto`, D-2482).
    # shellcheck disable=SC2086
    $SCOPE timeout 1800 sh bootstrap/wasm_bootstrap.sh --runtime interp --stop-after 0 --out build/wasm-audit-s0 >> "$O/$1.audit.log" 2>&1 \
        || { echo "chain-audit: FAIL: C wasm interpreter Stage 0 audit failed" >> "$O/$1.audit.log"; return 1; }
    rm -rf build/wasm-audit-s0
    echo "chain-audit: PASS: the chain's HEAD charmc == the wasm route's ($wasm) and interp Stage 0 ok" >> "$O/$1.audit.log"
    echo "$day" > "$O/chain-audit.day"
}

# publish_vsix SHA: package the VS Code extension with the tree's bundled wasm server (D-2464).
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
    # shellcheck disable=SC2086
    CHARMI_TEST_JOBS=4 $SCOPE timeout 7200 ./ci.sh --bootstrap > "$O/$sha.bs.log" 2>&1 &
    bpid=$!
    # shellcheck disable=SC2086
    CHARMI_IRHASH_PUBLISH=$IR/$sha.json $SCOPE timeout 7200 ./ci.sh > "$O/$sha.main.log" 2>&1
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
    chain_audit "$sha" || fail="$fail chain-audit"
fi
release_slots
fail=$(echo $fail)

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
    ci_stages=$(echo " $fail " | sed 's/ bootstrap / /g; s/ charmc-build / /g; s/ chain-audit / /g; s/ ci\.sh([^ ]*) / /g' \
        | xargs)
    case " $fail " in *" bootstrap "*) bs=1 ;; *) bs="" ;; esac
    if [ -z "$good" ]; then
        bisect_note="no green tag: no bisect"
    elif [ -z "$ci_stages" ] && [ -z "$bs" ]; then
        bisect_note="${ci_note:-only the HEAD build or the chain audit failed}: no bisect"
    else
        [ -z "$ci_note" ] || bisect_note="$ci_note; the bisect covers the other failures only"
        take_slots bisect
        echo "$sha bisect $(date -u +%FT%TZ)" > "$O/running"
        culprit=$sha
        steps=0
        for c in $(git -C "$R" rev-list --first-parent "$good..$sha" | tail -n +2); do
            [ "$steps" -ge "$STEPS" ] && { bisect_note="stopped after $STEPS steps"; break; }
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
    grep '^chain-audit' "$O/$sha.audit.log" 2>/dev/null | tail -1
    [ -z "$vsix_note" ] || echo "$vsix_note"
    [ -z "$culprit" ] || echo "culprit: $(cat "$O/culprit")"
    [ -z "$bisect_note" ] || echo "note: $bisect_note"
    echo "$line"
} > "$O/$sha.out"
echo "$line" > "$O/latest"
echo "$line"
# keep the newest 40 runs' files
ls -1t "$O"/*.out 2>/dev/null | tail -n +41 | while read -r f; do rm -f "${f%.out}".*; done
ls -1t "$IR"/*.json 2>/dev/null | tail -n +41 | xargs -r rm -f
exit 0
