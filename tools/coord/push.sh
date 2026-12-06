#!/bin/sh
# push.sh GATE_OUTPUT  (LANE=NAME or cwd inside worktree): push gated HEAD to origin/<trunk>.
# Uses optimistic rebase + regen when origin/<trunk> moved unless both refreshed the wasm seed.
set -eu
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH
. "$S/lib.sh"
. "$S/trunk.sh"
. "$S/vcs.sh"  # git or jj checkouts (tools/vcs.py)

out=${1:?gate output}
if [ -n "${LANE:-}" ] && [ -d "${CHARMI_SOURCE_ROOT:-/home/user/source}/charmi-$LANE" ]; then
    W="${CHARMI_SOURCE_ROOT:-/home/user/source}/charmi-$LANE"
else
    W=$(vcs root) || { echo "push.sh: set LANE or run inside a git worktree" >&2; exit 2; }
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
[ "$(vcs head)" = "$head" ] || { echo "NOT PUSHING: HEAD changed since the gate"; exit 1; }
if grep -q "^VERIFY smoke=0" "$out" && [ -f tools/affected.py ]; then
    needed=$(python3 -I tools/affected.py --gate --base "$base" --head "$head" 2>/dev/null || echo full)
    [ "$needed" = smoke ] || { echo "NOT PUSHING: smoke gate used, but change needs full gate (./x gate full)"; exit 1; }
fi

for try in 1 2 3 4; do
    vcs fetch origin || exit 1
    now=$(vcs git rev-parse $ORIGIN_TRUNK)
    mb=$(vcs git merge-base HEAD $ORIGIN_TRUNK)
    if [ "$mb" != "$now" ]; then
        if vcs git diff --name-only "$mb" "$now" | grep -qx bootstrap/charmc.wasm.txt && vcs git diff --name-only "$mb" HEAD | grep -qx bootstrap/charmc.wasm.txt; then
            echo "NOT PUSHING: both master and this branch refreshed bootstrap/charmc.wasm.txt: ./x rebase, ./x seed-step, re-gate"; exit 1
        fi
        other=$(ci_paths "$mb" "$now")
        r=$(sh "$S/rebase_auto.sh" 2>&1) || { echo "NOT PUSHING: master moved during the gate and rebase has a real conflict: $r"; exit 1; }
        echo "$r"
        if printf '%s\n' "$other" | grep -q -E '^(charmc|std|tests|editors)/'; then
            prev=$(ls -t build/dev/charmc build/wasm-bin/*/charmc 2>/dev/null | head -1 || true)
            sh "$S/devbuild.sh" "$prev" > "$L/push-devbuild.log" 2>&1 || { echo "NOT PUSHING: dev build of rebased tree failed ($L/push-devbuild.log)"; exit 1; }
            L=$L sh "$S/regen.sh" || { echo "NOT PUSHING: regenerating test data failed"; exit 1; }
        fi
        [ -n "$other" ] && echo "push: optimistic landing: gated on ${base%${base#????????}}, rebased onto ${now%${now#????????}} (master-ci checks the merge)"
    fi
    if vcs push "$TRUNK" HEAD 2>/dev/null; then
        vcs fetch origin && test "$(vcs head)" = "$(vcs git rev-parse $ORIGIN_TRUNK)" && echo "PUSHED $(vcs git rev-parse --short HEAD)"
        exit $?
    fi
    echo "push: master moved again; retrying ($try)"
done
echo "NOT PUSHING: master kept moving"
exit 1
