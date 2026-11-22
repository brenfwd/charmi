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
. "$S/lib.sh"
. "$S/trunk.sh"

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

if [ "$C" != "--spec-only" ]; then
    if [ ! -x "$C" ]; then
        # The host's vendored entries first (LLVM-libc, aws-lc, libc++, charmc's static LLVM): a recipe change leaves
        # none for llvm_config.py, and stage 0 fails "not tools/llvm_static_build.py's entry" (train 2026-11-17).
        # Idempotent and locked (tools/cache_entry.py); the same command as ci.sh and `make vendored`.
        # shellcheck disable=SC2086
        $SCOPE uv run --group libcbuild python tools/vendored.py --targets host > "$L/regen-vendored.log" 2>&1 \
            || { echo "regen: vendored libraries failed ($L/regen-vendored.log)" >&2; tail -5 "$L/regen-vendored.log" >&2; exit 1; }
        step_done vendored
        # shellcheck disable=SC2086
        "$S/charmc-slot" $SCOPE timeout 2400 uv run python tests/charmc/wasm_build.py > "$L/regen-build.log" 2>&1 \
            || { echo "regen: building charmc failed ($L/regen-build.log)" >&2; tail -5 "$L/regen-build.log" >&2; exit 1; }
        C=$(python3 -I tests/compiler.py)
        step_done build
    fi
    # shellcheck disable=SC2086
    $SCOPE timeout 1800 env CHARMC="$C" uv run python tests/charmc/golden.py --update > "$L/regen-golden.log" 2>&1 \
        || { echo "regen: golden.py --update failed" >&2; tail -5 "$L/regen-golden.log" >&2; exit 1; }
    step_done goldens
fi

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

for g in docs/decisions.md docs/decisions/unassigned tests/charmc/goldens.txt tests/charmc/goldens/dumps editors/vscode/test/grammar/spec; do
    [ -e "$g" ] || continue
    git add -A -- "$g" || echo "regen: warning: git add of $g failed" >&2
done
if git diff --cached --quiet; then
    echo "regen: unchanged"
    exit 0
fi
base_short=$(git rev-parse --short $ORIGIN_TRUNK 2>/dev/null || git rev-parse --short HEAD)
git commit -qm "generated test data (goldens, VS Code spec examples) regenerated on $base_short (gate)"
echo "regen: committed $(git rev-parse --short HEAD)"
