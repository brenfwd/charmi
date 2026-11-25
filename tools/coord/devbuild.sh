#!/bin/sh
# devbuild.sh [PREV_CHARMC]  (cwd: any checkout/worktree): ONE -O0 compile of this tree's charmc
# with an existing charmc into build/dev/charmc under charmi.slice + charmc-slot + lld.
# Set CHARMI_DEV_LINK=dynamic for dynamic LLVM linking, or default static so build/dev/charmc is self-contained.
set -e
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
W=$(git rev-parse --show-toplevel) || exit 2
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH
. "$S/lib.sh"
. "$S/trunk.sh"

prev=${1:-}
if [ -z "$prev" ]; then
    prev=$(ls -t "$W"/build/dev/charmc "$W"/build/wasm-bin/*/charmc 2>/dev/null | head -1 || true)
fi
mb=$(cd "$W" && git merge-base HEAD $ORIGIN_TRUNK 2>/dev/null || true)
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
# charmc is fully static: tools/llvm_static_build.py's LLVM over LLVM-libc.
link=$(cd "$W" && python3 -I tools/llvm_config.py --link static) || exit 2
# Private names per run: two `./x dev` in one worktree used to share charmc.prev, and the second run's copy
# rewrote the binary the first was executing (Linux no longer refuses writes to a running executable with
# ETXTBSY), so the first died with SIGSEGV.  build/dev/charmc is replaced only by rename, never written in place.
run=$(mktemp -d "$W/build/dev/run.XXXXXX") || exit 2
trap 'rm -rf "$run"' EXIT
cp -f "$prev" "$run/charmc.prev"

charmi_scope

# shellcheck disable=SC2086
(cd "$W/charmc" && "$S/charmc-slot" $SCOPE timeout 1800 "$run/charmc.prev" build src/main.charmi -O0 \
    --stdlib "$W/std" -o "$run/charmc.new" $link) || { echo "devbuild: FAILED" >&2; exit 1; }
mv -f "$run/charmc.new" "$W/build/dev/charmc"
echo "devbuild: $W/build/dev/charmc (export CHARMC=$W/build/dev/charmc)"
