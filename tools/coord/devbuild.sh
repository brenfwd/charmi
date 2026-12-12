#!/bin/sh
# devbuild.sh [PREV_CHARMC]  (cwd: any checkout/worktree): ONE -O0 compile of this tree's charmc
# with an existing charmc into build/dev/charmc under charmi.slice + charmc-slot + lld.
# Set CHARMI_DEV_LINK=dynamic for dynamic LLVM linking, or default static so build/dev/charmc is self-contained.
set -e
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$S/vcs.sh"  # git or jj checkouts (tools/vcs.py)
W=$(vcs root) || exit 2
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH
. "$S/lib.sh"
. "$S/trunk.sh"

# The stamp build/dev/charmc.src (tools/xcli/common.py dev_stamp): `src` = this tree's charmc/src content key, taken
# before the compile reads it; `base` = its merge base with the trunk; `head` = the commit it was built from.
src_key=$(cd "$W" && vcs git ls-files -s -- charmc/src | sha256sum | cut -c1-64)
mb=$(cd "$W" && vcs git merge-base HEAD $ORIGIN_TRUNK 2>/dev/null || true)
head=$(cd "$W" && vcs git rev-parse HEAD 2>/dev/null || true)
mkdir -p "$W/build/dev"
# Private names per run: two `./x dev` in one worktree used to share charmc.prev, and the second run's copy
# rewrote the binary the first was executing (Linux no longer refuses writes to a running executable with
# ETXTBSY), so the first died with SIGSEGV.  build/dev/charmc is replaced only by rename, never written in place.
run=$(mktemp -d "$W/build/dev/run.XXXXXX") || exit 2
trap 'rm -rf "$run"' EXIT
# The binary is dated at the start of the run, so a charmc/src edit made while it compiles is newer than it
# (stale_source); the stamp key (the index) does not see an uncommitted edit.
touch "$run/start"
prev=${1:-}
# The dev compiler is reused only when it was built from an ancestor of HEAD.  Any other one (a worktree reset
# to another merge keeps the last merge's build) may carry another branch's language change and reject this
# tree's charmc/src: ergo-lang-1, binary-size-regress, ergo-overflow (2026-12-06, I0002 on `fmt.cli.main`), whose
# stale compiler had the same trunk base, so a base comparison did not catch it.  The trunk's build comes first then.
dev_head=$(sed -n 's/^head //p' "$W/build/dev/charmc.src" 2>/dev/null || true)
dev_ok=
if [ -n "$dev_head" ] && (cd "$W" && vcs git merge-base --is-ancestor "$dev_head" HEAD 2>/dev/null); then
    dev_ok=1
fi
if [ -z "$prev" ] && [ -z "$dev_ok" ]; then
    for trunk_build in "$HOME/.cache/charmi-ci/charmc-O2/${mb:-none}/charmc" "$HOME/.cache/charmi-ci/charmc-O2/latest/charmc"; do
        if [ -x "$trunk_build" ]; then
            prev=$trunk_build
            break
        fi
    done
fi
if [ -z "$prev" ]; then  # an ancestor's dev build, else a stale one beats bootstrapping from wasm
    prev=$(ls -t "$W"/build/dev/charmc "$W"/build/wasm-bin/*/charmc 2>/dev/null | head -1 || true)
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

# charmc is fully static: tools/llvm_static_build.py's LLVM over LLVM-libc.
link=$(cd "$W" && python3 -I tools/llvm_config.py --link static) || exit 2
cp -f "$prev" "$run/charmc.prev"

charmi_scope

# compile_with: the one -O0 compile of this tree's charmc with $run/charmc.prev.
compile_with() {
    # shellcheck disable=SC2086
    (cd "$W/charmc" && "$S/charmc-slot" $SCOPE timeout 1800 "$run/charmc.prev" build src/main.charmi -O0 \
        --stdlib "$W/std" -o "$run/charmc.new" $link)
}
if ! compile_with; then
    # A cached compiler picked above can be older than this tree's charmc/ (a lint name in charmc/charmi.toml or a
    # language change it does not know: X0104 on `unused-import`, 2026-12-12).  The wasm route's HEAD charmc is
    # built from this tree by the seed, so it always accepts it: retry once with that one.
    [ -z "${1:-}" ] || { echo "devbuild: FAILED with $1" >&2; exit 1; }
    echo "devbuild: the cached charmc $prev failed; retrying with the wasm route's HEAD charmc" >&2
    (cd "$W" && uv run python tests/charmc/wasm_build.py) >&2 || { echo "devbuild: FAILED" >&2; exit 1; }
    prev=$(cd "$W" && python3 -I tests/compiler.py)
    cp -f "$prev" "$run/charmc.prev"
    compile_with || { echo "devbuild: FAILED (also with $prev)" >&2; exit 1; }
fi
printf 'src %s\nbase %s\nhead %s\n' "$src_key" "$mb" "$head" > "$run/charmc.src"
touch -r "$run/start" "$run/charmc.new"
mv -f "$run/charmc.new" "$W/build/dev/charmc"
mv -f "$run/charmc.src" "$W/build/dev/charmc.src"
echo "devbuild: $W/build/dev/charmc (export CHARMC=$W/build/dev/charmc)"
