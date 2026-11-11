#!/bin/sh
# tools/master_ci.sh -- the full tier on each new origin/master (decisions D-1479).
#
# The pre-push gate runs `./ci.sh --affected` and `./ci.sh --bootstrap --affected`: the stages a change can
# affect, the cross and static stages narrowed by the IR-hash oracle (tools/irhash.py).  This script is the other
# half: on each new origin/master (several pushes since the last run coalesce into one run of the newest) it runs
# every stage of `./ci.sh` and `./ci.sh --bootstrap` in a worktree of its own, like the gate does (two capped
# scopes side by side, CHARMI_CI_JOBS=12), and publishes the IR keys of that commit with its cross and static
# results (~/.cache/charmi-ci/irhash/<sha>.json), which later --affected runs compare against.  A regression only
# a stage the gate skipped can catch is found here, after landing; it is then fixed or reverted.
#
# Run by the user timer charmi-master-ci.timer (every 10 minutes; the service runs the installed copy
# ~/.local/bin/charmi-master-ci, so a checkout never rewrites the running script):
#
#     install -m 755 tools/master_ci.sh ~/.local/bin/charmi-master-ci
#     systemctl --user start charmi-master-ci.timer        # (enable it to survive a reboot)
#
# Output, in ~/.cache/charmi-tmp/master-ci:
#     <sha>.out       the summary: both tiers' tables and results, the last line `<sha> GREEN|RED <failing stages>`
#     <sha>.main.log  ./ci.sh's whole output; <sha>.bs.log ./ci.sh --bootstrap's; <sha>.build.log the chain build
#     latest          `<sha> GREEN|RED <failing stages>` of the newest finished run
#     running         `<sha> <start time>` while a run is in progress
#
# The gate slot (pre-push gates share one: ~/.cache/charmi-tmp/gate.lock): this run yields to the lanes -- it takes
# the slot only when no gate.sh is running or waiting -- and pushes that land meanwhile coalesce into its run.
# Every compile runs in a capped scope of charmi.slice (CLAUDE.md).
#
# Environment: CHARMI_MASTER_REPO (default /home/user/source/charmi: where origin is fetched),
# CHARMI_MASTER_WORKTREE (default /home/user/source/charmi-masterci), CHARMI_IRHASH_DIR.
R=${CHARMI_MASTER_REPO:-/home/user/source/charmi}
W=${CHARMI_MASTER_WORKTREE:-/home/user/source/charmi-masterci}
T=$HOME/.cache/charmi-tmp
O=$T/master-ci
IR=${CHARMI_IRHASH_DIR:-$HOME/.cache/charmi-ci/irhash}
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

# The gate slot, yielding to the lanes: taken only when no lane gate (gate.sh) is running or waiting for it.
trap 'rm -f "$O/running"' EXIT
t_wait=$(date +%s)
exec 9>"$T/gate.lock"
while :; do
    if ! pgrep -f '/gate\.sh ' > /dev/null && flock -n 9; then
        # a lane that started waiting just now goes first
        pgrep -f '/gate\.sh ' > /dev/null || break
        flock -u 9
    fi
    sleep 30
done
# Pushes that landed while this run waited coalesce into it.
sha=$(newest) || { echo "master-ci: git fetch failed"; exit 1; }
[ -e "$O/$sha.out" ] && exit 0
echo "$sha $(date -u +%FT%TZ)" > "$O/running"
echo "master-ci: $sha (slot after $(( $(date +%s) - t_wait )) s)"

if [ ! -d "$W/.git" ] && [ ! -f "$W/.git" ]; then
    git -C "$R" worktree add -q --detach "$W" "$sha" || exit 1
fi
cd "$W" || exit 1
git reset -q --hard "$sha" && git clean -q -fd || exit 1
uv sync -q > /dev/null 2>&1 || { echo "$sha RED uv-sync" > "$O/$sha.out"; cp "$O/$sha.out" "$O/latest"; exit 1; }

export CHARMI_CHAIN_LINKS=$HOME/.cache/charmi-chain/links
export CHARMI_CI_JOBS=${CHARMI_CI_JOBS:-12}
export CHARMI_TIMEOUT_SCALE=${CHARMI_TIMEOUT_SCALE:-3}
mkdir -p "$CHARMI_CHAIN_LINKS"
SCOPE="systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 --"
t0=$(date +%s)
fail=""
# shellcheck disable=SC2086
if ! "$HOME/.local/bin/charmc-slot" $SCOPE timeout 3600 uv run python tests/charmc/build.py > "$O/$sha.build.log" 2>&1; then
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
            # shellcheck disable=SC2086
            ( flock 7; $SCOPE timeout 1200 uv run python tests/run_tests.py --perf ) 7>"$T/perf.lock" \
                > "$O/$sha.perf$try.log" 2>&1 && { a=0; echo "PERF RETRY $try PASS" >> "$O/$sha.main.log"; break; }
        done
    fi
    if [ "$a" -ne 0 ]; then
        # the failing rows' labels, as ci.sh's stage names
        stages=$(echo "$table" | grep ' FAIL ' | sed 's/^  //; s/ *FAIL .*//' | while read -r label; do
            case $label in
                "corpus"*) echo corpus ;; "cross"*) echo cross ;; "static"*) echo static ;; "std -O0") echo std ;;
                "std -O2"*) echo std_opt ;; "minecraft load") echo minecraft_load ;; "fmt"*) echo fmt ;;
                "llvm"*) echo llvm ;; "performance"*) echo performance ;; *) echo "$label" | tr ' ' '_' ;;
            esac
        done | tr '\n' ' ')
        fail="${stages:-ci.sh(exit-$a,no-table)}"
    fi
    [ "$b" -eq 0 ] || fail="$fail bootstrap"
fi
fail=$(echo $fail)
if [ -z "$fail" ]; then line="$sha GREEN"; else line="$sha RED $fail"; fi
{
    echo "master-ci $sha, $(( $(date +%s) - t0 )) s, finished $(date -u +%FT%TZ)"
    sed -n '/^ci.sh stage/,$p' "$O/$sha.main.log" 2>/dev/null
    grep -E '^(bootstrap|stage[23]|bootstrap_corpus)' "$O/$sha.bs.log" 2>/dev/null | tail -8
    grep -E '^irhash|IR keys' "$O/$sha.main.log" 2>/dev/null | tail -2
    echo "$line"
} > "$O/$sha.out"
echo "$line" > "$O/latest"
echo "$line"
# keep the newest 40 runs' files
ls -1t "$O"/*.out 2>/dev/null | tail -n +41 | while read -r f; do rm -f "${f%.out}".*; done
ls -1t "$IR"/*.json 2>/dev/null | tail -n +41 | xargs -r rm -f
exit 0
