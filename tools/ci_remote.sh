#!/bin/sh
# tools/ci_remote.sh HOST STAGES OUTDIR -- run some of ./ci.sh's stages on another machine (`./ci.sh
# --remote=HOST:STAGE,...` or CHARMI_CI_REMOTE; ./ci.sh starts this in the background and reads OUTDIR).
#
# Pushes HEAD (and the seed tags bootstrap/chain.txt names) over ssh to HOST:charmi-ci/repo.git, then runs
# tools/ci_remote_host.sh there (sent on stdin: the remote needs no checkout of its own), which checks the commit out
# in a worktree of its own, builds HEAD's charmc through the chain and runs `./ci.sh --only=STAGES`.  Writes
#     OUTDIR/out     that run's whole output (ci.sh prints every stage's log under a `==== ci.sh: LABEL` header)
#     OUTDIR/status  `ran` when the remote ci.sh ran to its end, else `failed: <why>`
#     OUTDIR/done    last, when both are complete
# A stage whose header is missing from OUTDIR/out (no connection, the host refused, the chain build failed there,
# the timeout) is run by ./ci.sh locally: never skipped.
#
# CHARMI_CI_REMOTE_TIMEOUT (seconds, default 3600 x CHARMI_TIMEOUT_SCALE) bounds the whole remote run.
host=$1 stages=$2 out=$3
mkdir -p "$out" || exit 2
here=$(cd "$(dirname "$0")/.." && pwd)
SSH="ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=30 -o ServerAliveCountMax=4"
finish() {
    echo "$1" > "$out/status"
    : > "$out/done"
    exit 0
}
scale=${CHARMI_TIMEOUT_SCALE:-1}
tmo=${CHARMI_CI_REMOTE_TIMEOUT:-$(awk -v s="$scale" 'BEGIN { if (s + 0 < 1) s = 1; print int(3600 * s) + 600 }')}
sha=$(git -C "$here" rev-parse HEAD) || finish "failed: no HEAD"
t0=$(date +%s)
timeout 60 $SSH "$host" bash -s init < "$here/tools/ci_remote_host.sh" > "$out/init.log" 2>&1 \
    || finish "failed: cannot reach $host ($(tail -1 "$out/init.log"))"
# The seed tags: the remote's chain build resolves bootstrap/chain.txt's refs in its repository.
tags=$(grep -v '^[[:space:]]*#' "$here/bootstrap/chain.txt" | awk 'NF { printf "+refs/tags/%s:refs/tags/%s\n", $1, $1 }')
# shellcheck disable=SC2086
GIT_SSH_COMMAND=$SSH timeout 900 git -C "$here" push -q "$host:charmi-ci/repo.git" "+$sha:refs/heads/ci/$sha" $tags \
    > "$out/push.log" 2>&1 || finish "failed: git push to $host ($(tail -1 "$out/push.log"))"
echo "ci-remote: $sha pushed to $host in $(( $(date +%s) - t0 )) s" > "$out/out"
timeout "$tmo" $SSH "$host" bash -s run "$sha" "$stages" "$scale" < "$here/tools/ci_remote_host.sh" >> "$out/out" 2>&1
rc=$?
if grep -q '^ci-remote: exit ' "$out/out"; then
    finish ran
fi
why=$(sed -n 's/^ci-remote: REFUSED //p' "$out/out" | head -1)
[ -n "$why" ] || why="ssh exit $rc$([ $rc = 124 ] && echo ", timed out after $tmo s"): $(tail -1 "$out/out")"
finish "failed: $why"
