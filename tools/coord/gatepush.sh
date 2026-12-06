#!/bin/sh
# gatepush.sh [auto|smoke|full|co] [EXISTING_GATE_OUTPUT]
# Portable gate-then-push workflow (`./x land`).
set -eu
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$S/trunk.sh"
. "$S/vcs.sh"  # git or jj checkouts (tools/vcs.py)
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH

mode=${1:-auto}
existing=${2:-}
if [ -n "${LANE:-}" ] && [ -d "${CHARMI_SOURCE_ROOT:-/home/user/source}/charmi-$LANE" ]; then
    W="${CHARMI_SOURCE_ROOT:-/home/user/source}/charmi-$LANE"
else
    W=$(vcs root) || { echo "gatepush.sh: set LANE or run inside a git worktree" >&2; exit 2; }
    LANE=${LANE:-$(basename "$W" | sed 's/^charmi-//')}
fi
export LANE
L=${CHARMI_GATE_LOG_DIR:-$HOME/.cache/charmi-tmp/$LANE}
mkdir -p "$L"

if [ "$mode" = auto ] || [ "$mode" = smoke ]; then
    mode=full
    if (cd "$W" && vcs fetch origin && grep -q -e '--smoke' ci.sh 2>/dev/null && [ -f tools/affected.py ]); then
        base_mb=$(cd "$W" && vcs git merge-base HEAD $ORIGIN_TRUNK 2>/dev/null || true)
        if [ -n "$base_mb" ]; then
            mode=$(cd "$W" && python3 -I tools/affected.py --gate --base "$base_mb" 2>/dev/null || echo full)
            [ "$mode" = smoke ] || mode=full
        fi
    fi
    echo "gatepush: $mode gate"
fi

n=$(ls "$L"/gp*.out 2>/dev/null | wc -l | tr -d ' ')
if [ -n "$existing" ]; then
    out=$existing
    t=0
    until grep -q '^VERIFY\|GATE REFUSED\|GATE VOID' "$out" 2>/dev/null; do
        sleep 30
        t=$((t + 30))
        [ "$t" -ge 10800 ] && { echo "TIMEOUT waiting for $out"; exit 1; }
    done
else
    n=$((n + 1))
    out="$L/gp$n.out"
    sh "$S/gate.sh" "$mode" > "$out" 2>&1 || true
fi

for try in 1 2 3; do
    grep -E '^VERIFY|GATE' "$out" || true
    if ! grep -q -E '^VERIFY [a-z-]+=0 bootstrap=0' "$out"; then
        echo "GATE FAILED: $out"
        tail -25 "$out" 2>/dev/null || true
        exit 1
    fi
    r=$(sh "$S/push.sh" "$out" 2>&1) || rc=$?
    echo "$r"
    case "$r" in
        *PUSHED*) exit 0 ;;
        *"master moved"*) ;;
        *) exit 1 ;;
    esac
    (cd "$W" && sh "$S/rebase_auto.sh") || { echo "REBASE CONFLICT: resolve by hand and re-gate"; exit 1; }
    n=$((n + 1))
    new="$L/gp$n.out"
    if [ "$mode" = smoke ]; then
        sh "$S/gate.sh" smoke > "$new" 2>&1 || true
    else
        sh "$S/gate.sh" rebase "$out" > "$new" 2>&1 || true
    fi
    out=$new
done
exit 1
