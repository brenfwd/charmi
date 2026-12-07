#!/bin/sh
# rebase_auto.sh [--no-fetch] [TARGET_REF]  (cwd: a clean checkout/worktree):
# Rebase onto TARGET_REF (default: origin/<trunk>; merge for integration branches with merges),
# automatically resolving non-semantic conflicts:
#   - generated files (tests/charmc/goldens.txt, editors/vscode/test/grammar/spec/*)
#   - append-only logs (docs/decisions.md, docs/backlog.md) keeping both sides
#   - tree-verified Wasm seed manifests (bootstrap/charmc.wasm.txt restamped via tools/wasm_seed.py --restamp)
# Any real code conflict aborts cleanly (exit 1, listing the conflicting file).
set -e
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$S/trunk.sh"
. "$S/vcs.sh"  # git or jj checkouts (tools/vcs.py)
no_fetch=""
target=""
for a in "$@"; do
    case "$a" in
        --no-fetch) no_fetch=1 ;;
        *) target=$a ;;
    esac
done
target=${target:-$ORIGIN_TRUNK}

if [ -z "$no_fetch" ] && vcs git remote get-url origin >/dev/null 2>&1; then
    case "$target" in
        origin/*) vcs fetch origin || exit 2 ;;
    esac
fi

target_sha=$(vcs git rev-parse --verify "$target^{commit}") || { echo "rebase_auto: unknown target $target" >&2; exit 2; }
if [ "$(vcs git merge-base HEAD "$target_sha")" = "$target_sha" ]; then
    exit 0
fi
if [ "$(vcs kind)" = jj ] && [ -n "$(vcs git rev-list --merges "$target_sha..HEAD")" ]; then
    # jj, a batch (merge changes above the target; the queue runner's checkout): the target is merged in as one more
    # merge change, generated files settled, never a rebase (the lanes' commits are immutable remote bookmarks).
    python3 - "$S" "$(vcs root)" "$(vcs git rev-parse HEAD)" "$target_sha" "$target" <<'PY' || exit 1
import sys
coord, root, head, target, name = sys.argv[1:6]
sys.path.insert(0, coord)
import merge_queue
commit, change, bad, _ = merge_queue.jj_merge(root, head, target, f"Merge {name}")
if bad:
    merge_queue.jj_abandon(root, change)
    sys.exit(f"rebase_auto: real conflict in {' '.join(bad)}")
merge_queue.jj_checkout(root, commit)
print(f"rebase_auto: merged {target[:9]}")
PY
    exit 0
fi
if [ "$(vcs kind)" = jj ]; then
    # jj: the lane's commits move onto the target and the rebase always succeeds; a conflicted change is recorded,
    # not aborted, and listed for a resolve (`jj new <change>`, fix, `jj squash`; the jj skill).
    vcs rebase HEAD "$target_sha" || exit 2
    left=$(vcs conflicts "$target_sha..")
    [ -z "$left" ] || { echo "rebase_auto: rebased onto $(vcs short "$target_sha"); conflicted changes to resolve: $left"; exit 1; }
    echo "rebase_auto: rebased onto $(vcs short "$target_sha")"
    exit 0
fi
gd=$(vcs git rev-parse --git-dir)

resolve_conflict_file() {
    mode=$1 # "merge" (ours=HEAD, theirs=target) or "rebase" (ours=target, theirs=commit)
    f=$2
    case "$f" in
        tests/charmc/goldens.txt|editors/vscode/test/grammar/spec/*)
            if vcs git cat-file -e "$target_sha:$f" 2>/dev/null; then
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
if [ -n "$(vcs git rev-list --merges "$target_sha..HEAD")" ]; then
    if git merge -q --no-edit "$target_sha" >/dev/null 2>&1; then
        echo "rebase_auto: merged $(vcs git rev-parse --short "$target_sha")"
        exit 0
    fi
    for f in $(vcs git diff --name-only --diff-filter=U); do
        if ! resolve_conflict_file merge "$f"; then
            echo "rebase_auto: real conflict in $f"
            git merge --abort
            exit 1
        fi
    done
    if git commit -q --no-edit; then
        echo "rebase_auto: merged $(vcs git rev-parse --short "$target_sha") (generated files and logs resolved; regenerate)"
        exit 0
    fi
    git merge --abort
    exit 1
fi

if git rebase -q "$target_sha" >/dev/null 2>&1; then
    echo "rebase_auto: rebased onto $(vcs git rev-parse --short "$target_sha")"
else
    n=0
    while [ -d "$gd/rebase-merge" ] || [ -d "$gd/rebase-apply" ]; do
        n=$((n + 1))
        if [ "$n" -gt 200 ]; then
            git rebase --abort
            echo "rebase_auto: too many steps"
            exit 1
        fi
        for f in $(vcs git diff --name-only --diff-filter=U); do
            if ! resolve_conflict_file rebase "$f"; then
                echo "rebase_auto: real conflict in $f"
                git rebase --abort
                exit 1
            fi
        done
        if [ -n "$(vcs git diff --name-only --diff-filter=U)" ]; then
            git rebase --abort
            echo "rebase_auto: unresolved"
            exit 1
        fi
        # a stop at the next conflicting commit is normal (the loop resolves it); say what git said anyway
        if ! continued=$(GIT_EDITOR=true git rebase --continue 2>&1); then
            echo "rebase_auto: rebase --continue stopped: $(printf '%s\n' "$continued" | tail -1)" >&2
        fi
    done
    if [ "$(vcs git merge-base HEAD "$target_sha")" != "$target_sha" ]; then
        echo "rebase_auto: failed"
        exit 1
    fi
    echo "rebase_auto: rebased onto $(vcs git rev-parse --short "$target_sha") (generated files and logs resolved; regenerate)"
fi

# Restamp bootstrap/charmc.wasm.txt if this branch refreshed the wasm seed on an in-branch Phase A commit whose
# rebased SHA moved while its `tree` hash stayed identical.
if vcs git diff --name-only "$target_sha" HEAD | grep -qx bootstrap/charmc.wasm.txt && [ -f tools/wasm_seed.py ]; then
    mc=$(sed -n 's/^commit \([0-9a-f]*\).*/\1/p' bootstrap/charmc.wasm.txt)
    if [ -n "$mc" ] && ! vcs git merge-base --is-ancestor "$mc" HEAD 2>/dev/null; then
        sc=$(vcs git log -1 --format=%H "$target_sha..HEAD" -- bootstrap/charmc.wasm.txt)
        if [ -n "$sc" ] && [ "$sc" = "$(vcs head)" ] && python3 -I tools/wasm_seed.py --restamp HEAD^ >/dev/null 2>&1; then
            git add bootstrap/charmc.wasm.txt
            git commit --amend -q --no-edit
            echo "rebase_auto: restamped bootstrap/charmc.wasm.txt onto $(vcs git rev-parse --short HEAD^)"
        fi
    fi
fi
