#!/bin/sh
# scripts/seed_check.sh COMMIT [BASE HEAD] -- may COMMIT become a seed link (charmc-seed-N)?  (decisions D-1480)
#
# Seeds and checkpoint-N tags are cut only from green commits: COMMIT must be the commit of origin's `green` tag
# (which the post-push master run, tools/master_ci.sh, moves to the newest master whose full tier passed) or one of
# its first-parent ancestors -- or, given the BASE and HEAD of the change that appends it, a commit of that change
# (BASE is an ancestor of it, it is an ancestor of HEAD, it is not BASE): a Phase 11 lane cuts its seed on its own
# implementation commit, which the change's full gate validates by building the chain through it.  Exit 0 when it is, 1 (saying why) when not, 2 when there is no green tag to check
# against.  docs/bootstrap.md "Cutting a later seed" runs it before `git tag`; gate.sh runs it on every link a
# change appends to bootstrap/chain.txt.
cd "$(dirname "$0")/.." || exit 2
c=${1:?usage: scripts/seed_check.sh COMMIT [BASE HEAD]}
if [ -n "${2:-}" ] && [ -n "${3:-}" ]; then
    tc=$(git rev-parse -q --verify "$c^{commit}") && b=$(git rev-parse -q --verify "$2^{commit}") && [ "$tc" != "$b" ] \
        && git merge-base --is-ancestor "$b" "$tc" && git merge-base --is-ancestor "$tc" "$3" && {
        echo "seed_check: $c is a commit of the change $2..$3: its full gate builds the chain through it"; exit 0; }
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
    "wait for the master run (~/.cache/charmi-tmp/master-ci/latest) or cut the seed from a green commit" >&2
exit 1
