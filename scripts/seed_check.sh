#!/bin/sh
# scripts/seed_check.sh COMMIT [BASE HEAD] -- may COMMIT become a seed link (charmc-seed-N) or wasm seed?  (D-1480, D-2486)
#
# Seeds and checkpoint-N tags are cut only from green commits: COMMIT must be the commit of origin's `green` tag
# (which the post-push master run, tools/master_ci.sh, moves to the newest master whose full tier passed) or one of
# its first-parent ancestors -- or, given the BASE and HEAD of the change that appends it, a commit of that change
# (it is in BASE..HEAD: an ancestor of HEAD that is not BASE's): a lane or `./x seed-step` cuts its seed on its own
# Phase A implementation commit, which the change's gate validates.  BASE is origin/master when the gate starts, so
# the commit need not descend from it: master moving while the seed waits in the queue does not make it foreign.
# It must descend from the commit of BASE's own seed (bootstrap/charmc.wasm.txt), so the chain of seed links stays
# linear when another seed lands first.
# Exit 0 when it is, 1 (saying why) when not, 2 when there is no green tag to check against.
cd "$(dirname "$0")/.." || exit 2
c=${1:?usage: scripts/seed_check.sh COMMIT [BASE HEAD]}
if [ -n "${2:-}" ] && [ -n "${3:-}" ]; then
    tc=$(git rev-parse -q --verify "$c^{commit}") && b=$(git rev-parse -q --verify "$2^{commit}") \
        && ! git merge-base --is-ancestor "$tc" "$b" && git merge-base --is-ancestor "$tc" "$3" && {
        base_seed=$(git show "$b:bootstrap/charmc.wasm.txt" 2>/dev/null | sed -n 's/^commit \([0-9a-f]*\).*/\1/p')
        if [ -n "$base_seed" ] && git cat-file -e "$base_seed^{commit}" 2>/dev/null \
            && ! git merge-base --is-ancestor "$base_seed" "$tc"; then
            echo "seed_check: $c is a commit of the change $2..$3 but does not descend from the commit of $2's seed" \
                "($base_seed): merge origin/master into the lane and cut the seed again" >&2
            exit 1
        fi
        echo "seed_check: $c is a commit of the change $2..$3: its gate validates the seed"; exit 0; }
fi
git fetch -q -f origin "refs/tags/green:refs/tags/green" 2>/dev/null
green=$(git rev-parse -q --verify "refs/tags/green^{commit}") || {
    echo "seed_check: no green tag (git fetch origin tag green; the master run sets it)" >&2; exit 2; }
commit=$(git rev-parse -q --verify "$c^{commit}") || { echo "seed_check: $c is not a commit" >&2; exit 1; }
if git rev-list --first-parent "$green" | grep -qx "$commit"; then
    echo "seed_check: $c ($commit) is green (green = $green)"
    exit 0
fi
echo "seed_check: $c ($commit) is not green: it is not origin's green tag ($green) or a first-parent ancestor of it;" \
    "wait for the master run (~/.cache/charmi-tmp/master-ci/latest), or use ./x seed-step for an in-branch seed" >&2
exit 1
