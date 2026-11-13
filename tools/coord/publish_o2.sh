#!/bin/sh
# publish_o2.sh: ensure an -O2 charmc of origin/master is built via wasm_build.py and published at
# ~/.cache/charmi-ci/charmc-O2/<sha>/charmc, with `latest -> <sha>` (D-2482).
# Reuses the -O2 binary already produced by tests/charmc/wasm_build.py instead of compiling -O2 twice!
set -e
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
R=${CHARMI_MASTER_REPO:-$(git rev-parse --show-toplevel 2>/dev/null || echo /home/user/source/charmi)}
W=${CHARMI_O2_WORKTREE:-$(dirname "$R")/charmi-o2}
P=${CHARMI_O2_CACHE:-$HOME/.cache/charmi-ci/charmc-O2}
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH

cd "$R" && git fetch -q origin || exit 2
sha=$(git rev-parse origin/master)
if [ -x "$P/$sha/charmc" ]; then
    ln -sfn "$sha" "$P/latest"
    echo "publish_o2: $sha already published"
    exit 0
fi

[ -d "$W" ] || git worktree add -q --detach "$W" "$sha" || exit 2
cd "$W" && git checkout -q --detach "$sha" && uv sync -q || exit 2

SCOPE=""
if [ "$(uname -s)" = "Linux" ] && command -v systemd-run >/dev/null 2>&1; then
    if ! grep -q '/charmi\.slice/' /proc/self/cgroup 2>/dev/null; then
        SCOPE="systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 --"
    fi
fi

export CHARMI_CHAIN_LINKS=${CHARMI_CHAIN_LINKS:-$HOME/.cache/charmi-chain/links}
# shellcheck disable=SC2086
"$S/charmc-slot" $SCOPE timeout 2400 uv run python tests/charmc/wasm_build.py > "$W/o2-chain.log" 2>&1 \
    || { echo "publish_o2: wasm_build.py failed ($W/o2-chain.log)" >&2; exit 1; }

head_bin=$(python3 -I tests/compiler.py)
[ -x "$head_bin" ] || { echo "publish_o2: missing binary at $head_bin" >&2; exit 1; }

mkdir -p "$P/$sha"
cp -fL "$head_bin" "$P/$sha/charmc.new"
chmod +x "$P/$sha/charmc.new"
mv -f "$P/$sha/charmc.new" "$P/$sha/charmc"
ln -sfn "$sha" "$P/latest"
echo "publish_o2: $P/$sha/charmc (latest, reused wasm-head -O2 build)"

# keep the newest 5
ls -dt "$P"/*/ 2>/dev/null | grep -v '/latest/$' | tail -n +6 | xargs -r rm -rf
