#!/bin/sh
# rebase_auto.sh [--no-fetch] [TARGET_REF]  (cwd: a clean checkout/worktree):
# Rebase onto TARGET_REF (default: origin/<trunk>; merge for integration branches with merges),
# automatically resolving non-semantic conflicts:
#   - generated files (tests/charmc/goldens.txt, tests/charmc/goldens/dumps/*, editors/vscode/test/grammar/spec/*)
#   - append-only logs (docs/decisions.md, docs/backlog.md) keeping both sides
#   - tree-verified Wasm seed manifests (bootstrap/charmc.wasm.txt restamped via tools/wasm_seed.py --restamp)
# Any real code conflict aborts cleanly (exit 1, listing the conflicting file).
set -e
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$S/trunk.sh"
no_fetch=""
target=""
for a in "$@"; do
    case "$a" in
        --no-fetch) no_fetch=1 ;;
        *) target=$a ;;
    esac
done
target=${target:-$ORIGIN_TRUNK}

if [ -z "$no_fetch" ] && git remote get-url origin >/dev/null 2>&1; then
    case "$target" in
        origin/*) git fetch -q origin || exit 2 ;;
    esac
fi

target_sha=$(git rev-parse --verify "$target^{commit}") || { echo "rebase_auto: unknown target $target" >&2; exit 2; }
if [ "$(git merge-base HEAD "$target_sha")" = "$target_sha" ]; then
    exit 0
fi
gd=$(git rev-parse --git-dir)

resolve_conflict_file() {
    mode=$1 # "merge" (ours=HEAD, theirs=target) or "rebase" (ours=target, theirs=commit)
    f=$2
    case "$f" in
        tests/charmc/goldens.txt|tests/charmc/goldens/dumps/*|editors/vscode/test/grammar/spec/*)
            if git cat-file -e "$target_sha:$f" 2>/dev/null; then
                if [ "$mode" = "merge" ]; then
                    git checkout -q --theirs -- "$f"
                else
                    git checkout -q --ours -- "$f"
                fi
                git add -- "$f"
            else
                git rm -q -f -- "$f"
            fi
            return 0
            ;;
        docs/decisions.md|docs/backlog.md)
            if [ ! -f "$f" ] || grep -q '^|||||||' "$f"; then
                echo "rebase_auto: diff3/delete conflict in $f" >&2
                return 1
            fi
            python3 -I -c '
import sys
p = sys.argv[1]
out, inside = [], False  # `=======` (a markdown heading underline) is a marker only between <<<<<<< and >>>>>>>
with open(p, encoding="utf-8") as fh:
    for ln in fh:
        if ln.startswith("<<<<<<< "):
            inside = True
        elif inside and ln.rstrip("\n") == "=======":
            pass
        elif inside and ln.startswith(">>>>>>> "):
            inside = False
        else:
            out.append(ln)
with open(p, "w", encoding="utf-8") as fh:
    fh.writelines(out)
' "$f"
            git add -- "$f"
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

# Integration branch (has merge commits above target): merge target, never rebase.
if [ -n "$(git rev-list --merges "$target_sha..HEAD")" ]; then
    if git merge -q --no-edit "$target_sha" >/dev/null 2>&1; then
        echo "rebase_auto: merged $(git rev-parse --short "$target_sha")"
        exit 0
    fi
    for f in $(git diff --name-only --diff-filter=U); do
        if ! resolve_conflict_file merge "$f"; then
            echo "rebase_auto: real conflict in $f"
            git merge --abort
            exit 1
        fi
    done
    if git commit -q --no-edit; then
        echo "rebase_auto: merged $(git rev-parse --short "$target_sha") (generated files and logs resolved; regenerate)"
        exit 0
    fi
    git merge --abort
    exit 1
fi

if git rebase -q "$target_sha" >/dev/null 2>&1; then
    echo "rebase_auto: rebased onto $(git rev-parse --short "$target_sha")"
else
    n=0
    while [ -d "$gd/rebase-merge" ] || [ -d "$gd/rebase-apply" ]; do
        n=$((n + 1))
        if [ "$n" -gt 200 ]; then
            git rebase --abort
            echo "rebase_auto: too many steps"
            exit 1
        fi
        for f in $(git diff --name-only --diff-filter=U); do
            if ! resolve_conflict_file rebase "$f"; then
                echo "rebase_auto: real conflict in $f"
                git rebase --abort
                exit 1
            fi
        done
        if [ -n "$(git diff --name-only --diff-filter=U)" ]; then
            git rebase --abort
            echo "rebase_auto: unresolved"
            exit 1
        fi
        # a stop at the next conflicting commit is normal (the loop resolves it); say what git said anyway
        if ! continued=$(GIT_EDITOR=true git rebase --continue 2>&1); then
            echo "rebase_auto: rebase --continue stopped: $(printf '%s\n' "$continued" | tail -1)" >&2
        fi
    done
    if [ "$(git merge-base HEAD "$target_sha")" != "$target_sha" ]; then
        echo "rebase_auto: failed"
        exit 1
    fi
    echo "rebase_auto: rebased onto $(git rev-parse --short "$target_sha") (generated files and logs resolved; regenerate)"
fi

# Restamp bootstrap/charmc.wasm.txt if this branch refreshed the wasm seed on an in-branch Phase A commit whose
# rebased SHA moved while its `tree` hash stayed identical (D-2486).
if git diff --name-only "$target_sha" HEAD | grep -qx bootstrap/charmc.wasm.txt && [ -f tools/wasm_seed.py ]; then
    mc=$(sed -n 's/^commit \([0-9a-f]*\).*/\1/p' bootstrap/charmc.wasm.txt)
    if [ -n "$mc" ] && ! git merge-base --is-ancestor "$mc" HEAD 2>/dev/null; then
        sc=$(git log -1 --format=%H "$target_sha..HEAD" -- bootstrap/charmc.wasm.txt)
        if [ -n "$sc" ] && [ "$sc" = "$(git rev-parse HEAD)" ] && python3 -I tools/wasm_seed.py --restamp HEAD^ >/dev/null 2>&1; then
            git add bootstrap/charmc.wasm.txt
            git commit --amend -q --no-edit
            echo "rebase_auto: restamped bootstrap/charmc.wasm.txt onto $(git rev-parse --short HEAD^)"
        fi
    fi
fi
