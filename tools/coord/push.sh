#!/bin/sh
# push.sh GATE_OUTPUT  (LANE=NAME or cwd inside worktree): push gated HEAD to origin/master.
# Uses optimistic rebase + regen when origin/master moved without changing seed links.
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH

out=${1:?gate output}
if [ -n "${LANE:-}" ] && [ -d "${CHARMI_SOURCE_ROOT:-/home/user/source}/charmi-$LANE" ]; then
    W="${CHARMI_SOURCE_ROOT:-/home/user/source}/charmi-$LANE"
else
    W=$(git rev-parse --show-toplevel) || { echo "push.sh: set LANE or run inside a git worktree" >&2; exit 2; }
    LANE=${LANE:-$(basename "$W" | sed 's/^charmi-//')}
fi
L=${CHARMI_GATE_LOG_DIR:-$HOME/.cache/charmi-tmp/$LANE}
mkdir -p "$L"

grep -q -E "^VERIFY (charmc-only|full|smoke|rebase|docs)=0 bootstrap=0" "$out" \
    || { echo "NOT PUSHING: $(grep '^VERIFY' "$out" 2>/dev/null || echo 'no VERIFY line')"; exit 1; }
base=$(sed -n 's/^BASE //p' "$out")
head=$(sed -n 's/^HEAD //p' "$out")
[ -n "$base" ] && [ -n "$head" ] || { echo "NOT PUSHING: no BASE/HEAD lines (use gate.sh)"; exit 1; }

cd "$W" || exit 2
[ "$(git rev-parse HEAD)" = "$head" ] || { echo "NOT PUSHING: HEAD changed since the gate"; exit 1; }
if grep -q "^VERIFY smoke=0" "$out" && [ -f tools/affected.py ]; then
    needed=$(python3 -I tools/affected.py --gate --base "$base" --head "$head" 2>/dev/null || echo full)
    [ "$needed" = smoke ] || { echo "NOT PUSHING: smoke gate used, but change needs full gate (./x gate full)"; exit 1; }
fi

for try in 1 2 3 4; do
    git fetch -q origin || exit 1
    now=$(git rev-parse origin/master)
    mb=$(git merge-base HEAD origin/master)
    if [ "$mb" != "$now" ]; then
        if git diff --name-only "$mb" "$now" | grep -qx bootstrap/chain.txt; then
            echo "NOT PUSHING: master moved during the gate with a new seed link: ./x rebase, re-gate"; exit 1
        fi
        if git diff --name-only "$mb" "$now" | grep -qx bootstrap/charmc.wasm.gz && git diff --name-only "$mb" HEAD | grep -qx bootstrap/charmc.wasm.gz; then
            echo "NOT PUSHING: both master and this branch refreshed bootstrap/charmc.wasm.gz: ./x rebase, ./x seed-step, re-gate"; exit 1
        fi
        for t in $(git diff "$mb" HEAD -- bootstrap/chain.txt | sed -n 's/^+\([^+#[:space:]][^[:space:]]*\).*/\1/p'); do
            git merge-base --is-ancestor "$(git rev-parse "$t^{commit}")" "$now" 2>/dev/null || {
                echo "NOT PUSHING: master moved during the gate and seed link $t is not on master: rebase, re-cut seed, re-gate"; exit 1; }
        done
        other=$(git diff --name-only "$mb" "$now" | grep -v -E '^docs/|^CLAUDE\.md$|^AGENTS\.md$|^README\.md$')
        r=$(sh "$S/rebase_auto.sh" 2>&1) || { echo "NOT PUSHING: master moved during the gate and rebase has a real conflict: $r"; exit 1; }
        echo "$r"
        if printf '%s\n' "$other" | grep -q -E '^(charmc|std|tests|editors)/'; then
            prev=$(ls -t build/dev/charmc build/wasm-bin/*/charmc build/chain/head/*/charmc 2>/dev/null | head -1 || true)
            sh "$S/devbuild.sh" "$prev" > "$L/push-devbuild.log" 2>&1 || { echo "NOT PUSHING: dev build of rebased tree failed ($L/push-devbuild.log)"; exit 1; }
            L=$L sh "$S/regen.sh" "$W/build/dev/charmc" || { echo "NOT PUSHING: regenerating goldens failed"; exit 1; }
        fi
        [ -n "$other" ] && echo "push: optimistic landing: gated on ${base%${base#????????}}, rebased onto ${now%${now#????????}} (master-ci checks the merge)"
    fi
    if git push -q origin HEAD:master 2>/dev/null; then
        git fetch -q origin && test "$(git rev-parse HEAD)" = "$(git rev-parse origin/master)" && echo "PUSHED $(git rev-parse --short HEAD)"
        exit $?
    fi
    echo "push: master moved again; retrying ($try)"
done
echo "NOT PUSHING: master kept moving"
exit 1
