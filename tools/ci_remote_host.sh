#!/bin/bash
# tools/ci_remote_host.sh -- the remote half of `./ci.sh --remote=HOST:STAGE,...` (tools/ci_remote.sh sends it
# with `ssh HOST bash -s`; it is never run on the Linux host).
#
#   bash -s init               the bare repository ~/charmi-ci/repo.git (tools/ci_remote.sh pushes the commit there)
#   bash -s run SHA STAGES SCALE
#       checks the host (on AC power), takes ~/charmi-ci/run.lock (one run at a time: the performance stage wants a
#       quiet machine), checks SHA out in the worktree ~/charmi-ci/wt (its build/ caches and .venv persist
#       between runs, as master-ci's worktree), and runs `./ci.sh --only=STAGES` there.  Prints `ci-remote: ran`
#       before ci.sh and `ci-remote: exit N` after it; a line `ci-remote: REFUSED <why>` (and no `ran`) when the host
#       cannot take the run, which makes the Linux side run the stages itself.
#
# Host setup (once): ~/.config/charmi/ci-remote.env, sourced first, puts the toolchain on PATH (uv, zig, bun;
# `flock` and `timeout`: Homebrew's util-linux and coreutils on macOS), and `make vendored` builds the pinned static
# LLVM (leave CHARMI_LLVM_CONFIG unset: it overrides that entry).
# no -e: rc=$? keeps ci.sh's status, and the script prints its own `ci-remote: exit N` verdict
set -u
# The script arrives on stdin and bash reads stdin as it runs: everything is in main, parsed before it runs, and ci.sh
# gets /dev/null, so no child of ci.sh can swallow the rest of the script.
main() {
D=$HOME/charmi-ci
R=$D/repo.git
W=$D/wt
[ -f "$HOME/.config/charmi/ci-remote.env" ] && . "$HOME/.config/charmi/ci-remote.env"
refuse() { echo "ci-remote: REFUSED $*"; exit 3; }
mode=${1:-}
case $mode in
init)
    mkdir -p "$D" || exit 2
    [ -d "$R" ] || git init -q --bare "$R" || exit 2
    echo "ci-remote: repo $R"
    exit 0 ;;
run) ;;
*) echo "usage: ci_remote_host.sh init | run SHA STAGES SCALE" >&2; exit 2 ;;
esac
sha=${2:?SHA}; stages=${3:?STAGES}; scale=${4:-1}
# tools/ci_remote.sh's push; the worktree below holds the commit once it is checked out
trap 'git -C "$R" update-ref -d "refs/heads/ci/$sha" 2>/dev/null' EXIT
wait_s=${CHARMI_CI_REMOTE_WAIT:-900}
for tool in flock timeout git uv; do
    command -v "$tool" > /dev/null || refuse "no $tool on PATH (set it in ~/.config/charmi/ci-remote.env)"
done
# A laptop on battery is not a CI host (heavy runs drain it and throttle the CPU the performance budgets time).
if command -v pmset > /dev/null && pmset -g batt | grep -q "Battery Power"; then
    refuse "$(hostname -s) is on battery ($(pmset -g batt | grep -o '[0-9]*%' | head -1))"
fi
exec 7> "$D/run.lock"
flock -w "$wait_s" 7 || refuse "another run held $(hostname -s) for ${wait_s} s"
if [ ! -e "$W/.git" ]; then
    git -C "$R" worktree add -q --detach "$W" "$sha" || refuse "git worktree add failed"
fi
cd "$W" || refuse "no worktree $W"
git checkout -q -f --detach "$sha" && git clean -q -fd || refuse "checkout of $sha failed"
uv sync -q > /dev/null 2>&1 || refuse "uv sync failed"
# Linux caps every build with systemd-run (CLAUDE.md); a host without it runs the builds unscoped.
command -v systemd-run > /dev/null || export CHARMI_BOOTSTRAP_SCOPE=
export CHARMI_TIMEOUT_SCALE=$scale
echo "ci-remote: ran $sha on $(hostname -s) ($(uname -sm), $(sysctl -n hw.ncpu 2>/dev/null || nproc) CPUs," \
    "load $(uptime | sed 's/.*load averages*: //'))"
t0=$(date +%s)
timeout "$(awk -v s="$scale" 'BEGIN { if (s + 0 < 1) s = 1; print int(3600 * s) }')" ./ci.sh "--only=$stages" < /dev/null
rc=$?
echo "ci-remote: exit $rc ($(( $(date +%s) - t0 )) s)"
}
main "$@" < /dev/null
exit
