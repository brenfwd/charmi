#!/bin/sh
# regen.sh [--no-commit] (cwd: a checkout/worktree):
# Regenerate generated files (the vendored-recipe table charmc/src/backend/staticlink/recipes.charmi, VS Code spec snapshots, and any unassigned decision files in
# docs/decisions/unassigned/*.md) and commit them unless --no-commit.  Needs no charmc: charmc's dump goldens are a
# curated set, updated by hand in the lane that changes them (tests/charmc/golden.py --update).
# Unassigned decision notes are numbered here (tools/coord/decisions.py assign).  A commit holds only regen's own
# outputs.
set -e
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$S/vcs.sh"  # git or jj checkouts (tools/vcs.py)
W=$(vcs root) || exit 2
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

outputs="docs/decisions.md docs/decisions/unassigned editors/vscode/test/grammar/spec charmc/src/backend/staticlink/recipes.charmi"

if [ -d docs/decisions/unassigned ]; then
    python3 -I "$S/decisions.py" --root "$W" assign >/dev/null || exit 1
fi

# step_done NAME: one line with the step's seconds (30 min once went here unexplained).
step_start=$(date +%s)
step_done() {
    now=$(date +%s)
    echo "regen: $1 $((now - step_start)) s" >&2
    step_start=$now
}

python3 -I "$S/../cdep_build.py" recipes || { echo "regen: the vendored-recipe table failed" >&2; exit 1; }
step_done "vendored recipes"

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

if [ "$(vcs kind)" = jj ]; then  # no index: commit exactly the outputs that exist (jj tracks new files itself)
    present=""
    for g in $outputs; do [ -e "$g" ] && present="$present $g"; done
    base_short=$(vcs short $ORIGIN_TRUNK 2>/dev/null || vcs short HEAD)
    # shellcheck disable=SC2086
    if [ -z "$present" ] || ! vcs commit "generated test data (VS Code spec examples, decision numbers) regenerated on $base_short" $present 2>/dev/null; then
        echo "regen: unchanged"
        exit 0
    fi
    echo "regen: committed $(vcs short HEAD)"
    exit 0
fi
staged=""
for g in $outputs; do
    [ -e "$g" ] || continue
    git add -A -- "$g" || echo "regen: warning: git add of $g failed" >&2
    # git rejects a pathspec it knows nothing of (an empty, untracked docs/decisions/unassigned).
    [ -n "$(vcs git ls-files -- "$g"; git ls-tree --name-only HEAD -- "$g")" ] && staged="$staged $g"
done
# shellcheck disable=SC2086  # $staged: paths without spaces
if [ -z "$staged" ] || git diff --cached --quiet -- $staged; then
    echo "regen: unchanged"
    exit 0
fi
base_short=$(vcs git rev-parse --short $ORIGIN_TRUNK 2>/dev/null || vcs git rev-parse --short HEAD)
# shellcheck disable=SC2086
git commit -qm "generated test data (VS Code spec examples, decision numbers) regenerated on $base_short" -- $staged
echo "regen: committed $(vcs git rev-parse --short HEAD)"
