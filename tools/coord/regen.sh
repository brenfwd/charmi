#!/bin/sh
# regen.sh [--no-commit] (cwd: a checkout/worktree):
# Regenerate generated test data (VS Code spec examples/snapshots, and any unassigned decision files in
# docs/decisions/unassigned/*.md) and commit them unless --no-commit.  Needs no charmc: charmc's dump goldens are a
# curated set, updated by hand in the lane that changes them (tests/charmc/golden.py --update).
set -e
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
W=$(git rev-parse --show-toplevel) || exit 2
cd "$W"
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH
. "$S/lib.sh"
. "$S/trunk.sh"

no_commit=""
for a in "$@"; do
    case "$a" in
        --no-commit) no_commit=1 ;;
        *) echo "regen: usage: regen.sh [--no-commit]" >&2; exit 2 ;;
    esac
done
L=${L:-$HOME/.cache/charmi-tmp/regen}
mkdir -p "$L"

charmi_scope

if [ -d docs/decisions/unassigned ]; then
    python3 -I "$S/decisions.py" --root "$W" assign >/dev/null || exit 1
fi

# step_done NAME: one line with the step's seconds (the merge queue's batches spent 30 min here unexplained).
step_start=$(date +%s)
step_done() {
    now=$(date +%s)
    echo "regen: $1 $((now - step_start)) s" >&2
    step_start=$now
}

if command -v bun >/dev/null 2>&1; then
    [ -d editors/vscode/node_modules ] || (cd editors/vscode && bun install --frozen-lockfile > /dev/null 2>&1)
    (cd editors/vscode && timeout 300 bun test/extract-spec-examples.ts && timeout 600 bun run test:snap -- -u) \
        > "$L/regen-spec.log" 2>&1 || { echo "regen: vscode spec snapshots failed" >&2; tail -5 "$L/regen-spec.log" >&2; exit 1; }
    step_done "vscode snapshots"
fi

if [ -n "$no_commit" ]; then
    echo "regen: updated working tree (--no-commit)"
    exit 0
fi

for g in docs/decisions.md docs/decisions/unassigned editors/vscode/test/grammar/spec; do
    [ -e "$g" ] || continue
    git add -A -- "$g" || echo "regen: warning: git add of $g failed" >&2
done
if git diff --cached --quiet; then
    echo "regen: unchanged"
    exit 0
fi
base_short=$(git rev-parse --short $ORIGIN_TRUNK 2>/dev/null || git rev-parse --short HEAD)
git commit -qm "generated test data (VS Code spec examples, decision numbers) regenerated on $base_short (gate)"
echo "regen: committed $(git rev-parse --short HEAD)"
