#!/bin/sh
# publish_o2.sh: ensure an -O2 charmc of origin/<trunk> is built via wasm_build.py and published at
# ~/.cache/charmi-ci/charmc-O2/<sha>/charmc, with `latest -> <sha>`.
# Reuses the -O2 binary already produced by tests/charmc/wasm_build.py instead of compiling -O2 twice!
set -e
# $0 may be a symlink (~/.local/share/charmi-coord/publish_o2.sh): resolve it to find the repo's tools/coord.
S=$(CDPATH= cd -- "$(dirname -- "$(readlink -f -- "$0")")" && pwd)
. "$S/vcs.sh"  # git or jj checkouts (tools/vcs.py)
R=${CHARMI_MASTER_REPO:-$(vcs root 2>/dev/null || echo /home/user/source/charmi)}
W=${CHARMI_O2_WORKTREE:-$(dirname "$R")/charmi-o2}
P=${CHARMI_O2_CACHE:-$HOME/.cache/charmi-ci/charmc-O2}
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH
. "$S/lib.sh"
. "$S/trunk.sh"

cd "$R" && vcs fetch origin || exit 2
# CHARMI_O2_SHA: a commit to build instead of the trunk's (the queue runner prebuilds a wave's head while its tests
# run, so the autopilot's install after the landing finds the binary published).
sha=$(vcs git rev-parse "${CHARMI_O2_SHA:-$ORIGIN_TRUNK}")
# One build at a time (they share the worktree $W): a second waits, then finds the first's binary.
mkdir -p "$P"
exec 9>"$P/.lock"
flock 9
if [ -x "$P/$sha/charmc" ]; then
    [ -n "${CHARMI_O2_SHA:-}" ] || ln -sfn "$sha" "$P/latest"
    echo "publish_o2: $sha already published"
    exit 0
fi

[ -d "$W" ] || vcs git-worktree-add "$W" "$sha" || exit 2  # its own git worktree in either mode
cd "$W" && git checkout -q --detach "$sha" && uv sync -q || exit 2

charmi_scope

# shellcheck disable=SC2086
"$S/charmc-slot" $SCOPE timeout 2400 uv run python tests/charmc/wasm_build.py > "$W/o2-chain.log" 2>&1 \
    || { echo "publish_o2: wasm_build.py failed ($W/o2-chain.log)" >&2; exit 1; }

head_bin=$(python3 -I tests/compiler.py)
[ -x "$head_bin" ] || { echo "publish_o2: missing binary at $head_bin" >&2; exit 1; }

mkdir -p "$P/$sha"
cp -fL "$head_bin" "$P/$sha/charmc.new"
chmod +x "$P/$sha/charmc.new"
mv -f "$P/$sha/charmc.new" "$P/$sha/charmc"
[ -n "${CHARMI_O2_SHA:-}" ] || ln -sfn "$sha" "$P/latest"  # a prebuild is not the trunk's yet
echo "publish_o2: $P/$sha/charmc (latest, reused wasm-head -O2 build)"

# keep the newest 5
ls -dt "$P"/*/ 2>/dev/null | grep -v '/latest/$' | tail -n +6 | xargs -r rm -rf
