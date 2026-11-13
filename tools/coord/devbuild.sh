#!/bin/sh
# devbuild.sh [PREV_CHARMC]  (cwd: any checkout/worktree): ONE -O0 compile of this tree's charmc
# with an existing charmc into build/dev/charmc under charmi.slice + charmc-slot + lld (D-2480).
# Set CHARMI_DEV_LINK=dynamic for dynamic LLVM linking, or default static so build/dev/charmc is self-contained.
set -e
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
W=$(git rev-parse --show-toplevel) || exit 2
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH

prev=${1:-}
if [ -z "$prev" ]; then
    prev=$(ls -t "$W"/build/dev/charmc "$W"/build/wasm-bin/*/charmc "$W"/build/chain/head/*/charmc 2>/dev/null | head -1 || true)
fi
mb=$(cd "$W" && git merge-base HEAD origin/master 2>/dev/null || true)
if [ -z "$prev" ] && [ -n "$mb" ] && [ -x "$HOME/.cache/charmi-ci/charmc-O2/$mb/charmc" ]; then
    prev=$HOME/.cache/charmi-ci/charmc-O2/$mb/charmc
fi
if [ -z "$prev" ] && [ -x "$HOME/.cache/charmi-ci/charmc-O2/latest/charmc" ]; then
    prev=$HOME/.cache/charmi-ci/charmc-O2/latest/charmc
fi
if [ -z "$prev" ]; then
    prev=$(ls -t "${CHARMI_WASM_HEAD:-$HOME/.cache/charmi-chain/wasm-head}"/*/charmc \
                 "${CHARMI_WASM_STAGE1_CACHE:-$HOME/.cache/charmi-chain/wasm-stage1}"/*/charmc 2>/dev/null | head -1 || true)
fi
if [ ! -x "$prev" ]; then
    echo "devbuild: no cached charmc found; bootstrapping once via tests/charmc/wasm_build.py..." >&2
    (cd "$W" && uv run python tests/charmc/wasm_build.py) || exit 2
    prev=$(cd "$W" && python3 -I tests/compiler.py)
fi

mkdir -p "$W/build/dev"
link_mode=${CHARMI_DEV_LINK:-static}
link=$(cd "$W" && python3 -I tools/llvm_config.py --link "$link_mode") || exit 2
cp -f "$prev" "$W/build/dev/charmc.prev"

SCOPE=""
if [ "$(uname -s)" = "Linux" ] && command -v systemd-run >/dev/null 2>&1; then
    if ! grep -q '/charmi\.slice/' /proc/self/cgroup 2>/dev/null; then
        SCOPE="systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 --"
    fi
fi

# shellcheck disable=SC2086
(cd "$W/charmc" && "$S/charmc-slot" $SCOPE timeout 1800 "$W/build/dev/charmc.prev" build src/main.charmi -O0 \
    --stdlib "$W/std" -o "$W/build/dev/charmc.new" $link) || { echo "devbuild: FAILED" >&2; exit 1; }
rm -f "$W/build/dev/charmc.prev"
mv -f "$W/build/dev/charmc.new" "$W/build/dev/charmc"
echo "devbuild: $W/build/dev/charmc (export CHARMC=$W/build/dev/charmc)"
