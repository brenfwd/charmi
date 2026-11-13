#!/bin/sh
# regen.sh [CHARMC|--spec-only] [--no-commit] (cwd: a checkout/worktree):
# Regenerate generated test data (charmc's goldens, VS Code spec examples/snapshots, and any
# unassigned decision files in docs/decisions/unassigned/*.md) and commit them unless --no-commit.
set -e
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
W=$(git rev-parse --show-toplevel) || exit 2
cd "$W"
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH

C=""
no_commit=""
for a in "$@"; do
    case "$a" in
        --no-commit) no_commit=1 ;;
        *) C=$a ;;
    esac
done
if [ -z "$C" ]; then
    C=$(python3 -I tests/compiler.py)
fi
L=${L:-$HOME/.cache/charmi-tmp/regen}
mkdir -p "$L"

SCOPE=""
if [ "$(uname -s)" = "Linux" ] && command -v systemd-run >/dev/null 2>&1; then
    if ! grep -q '/charmi\.slice/' /proc/self/cgroup 2>/dev/null; then
        SCOPE="systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 --"
    fi
fi

if [ -d docs/decisions/unassigned ]; then
    python3 -I "$S/decisions.py" --root "$W" assign >/dev/null || exit 1
fi

if [ "$C" != "--spec-only" ]; then
    if [ ! -x "$C" ]; then
        # shellcheck disable=SC2086
        "$S/charmc-slot" $SCOPE timeout 2400 uv run python tests/charmc/wasm_build.py > "$L/regen-build.log" 2>&1 \
            || { echo "regen: building charmc failed ($L/regen-build.log)" >&2; tail -5 "$L/regen-build.log" >&2; exit 1; }
        C=$(python3 -I tests/compiler.py)
    fi
    # shellcheck disable=SC2086
    $SCOPE timeout 1800 env CHARMC="$C" uv run python tests/charmc/golden.py --update > "$L/regen-golden.log" 2>&1 \
        || { echo "regen: golden.py --update failed" >&2; tail -5 "$L/regen-golden.log" >&2; exit 1; }
fi

if command -v bun >/dev/null 2>&1; then
    [ -d editors/vscode/node_modules ] || (cd editors/vscode && bun install --frozen-lockfile > /dev/null 2>&1)
    (cd editors/vscode && timeout 300 bun test/extract-spec-examples.ts && timeout 600 bun run test:snap -- -u) \
        > "$L/regen-spec.log" 2>&1 || { echo "regen: vscode spec snapshots failed" >&2; tail -5 "$L/regen-spec.log" >&2; exit 1; }
fi

if [ -n "$no_commit" ]; then
    echo "regen: updated working tree (--no-commit)"
    exit 0
fi

for g in docs/decisions.md docs/decisions/unassigned tests/charmc/goldens.txt tests/charmc/goldens/dumps editors/vscode/test/grammar/spec; do
    [ -e "$g" ] && git add -A -- "$g" 2>/dev/null || true
done
if git diff --cached --quiet; then
    echo "regen: unchanged"
    exit 0
fi
base_short=$(git rev-parse --short origin/master 2>/dev/null || git rev-parse --short HEAD)
git commit -qm "generated test data (goldens, VS Code spec examples) regenerated on $base_short (gate)"
echo "regen: committed $(git rev-parse --short HEAD)"
