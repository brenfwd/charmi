#!/bin/sh
# scripts/bootstrap_chain.sh -- build HEAD's charmc from the Python seed through
# the recorded chain of seeds (docs/bootstrap.md "The chain", decisions D-1374).
#
#   bootstrap/chain.txt lists git refs (tags), oldest first.  The first is a
#   charmi0 seed: the charmi0 in that ref's tree builds that tree's charmc.
#   Each later ref's charmc is built by the previous link's charmc.  The last
#   link builds HEAD's charmc (the working tree's charmc/ and std/).
#
# Usage: scripts/bootstrap_chain.sh [--out DIR] [--level O0|O2]
#   --out    the output directory (default build/chain)
#   --level  the level of HEAD's charmc (default O0; the links are always -O0, on macOS -O2: see below)
#
# Prints `chain: HEAD charmc OUT/head/<hash>/charmc` last.  Links are cached in
# OUT/links/<commit>/charmc (a tag never changes), HEAD's charmc in
# OUT/head/<hash of charmc/ and std/, uncommitted changes included>/charmc.
# Every build runs in a memory-capped scope with a timeout (CLAUDE.md):
# ${CHARMI_BOOTSTRAP_SCOPE-systemd-run --user --scope -q -p MemoryMax=8G ...}.
cd "$(dirname "$0")/.." || exit 2
ROOT=$(pwd)
out=build/chain
level=O0
while [ $# -gt 0 ]; do
    case "$1" in
    --out) shift; out=${1:-}; [ -n "$out" ] || { echo "chain: --out needs a directory" >&2; exit 2; } ;;
    --out=*) out=${1#--out=} ;;
    --level) shift; level=${1:-} ;;
    --level=*) level=${1#--level=} ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "chain: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done
case $level in O0|O2|Os) ;; *) echo "chain: --level takes O0, O2 or Os" >&2; exit 2 ;; esac
tmo=$(awk -v s="${CHARMI_TIMEOUT_SCALE:-1}" 'BEGIN { if (s + 0 < 1) s = 1; print int(1800 * s) }')  # a hang guard (D-1478)
scope=${CHARMI_BOOTSTRAP_SCOPE-systemd-run --user --scope -q -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 --}
# no systemd (macOS): no scope unless CHARMI_BOOTSTRAP_SCOPE names one
if [ -z "${CHARMI_BOOTSTRAP_SCOPE+set}" ] && ! command -v systemd-run >/dev/null 2>&1; then scope=""; fi
mkdir -p "$out" || exit 2
out=$(cd "$out" && pwd)
chain=$ROOT/bootstrap/chain.txt
[ -f "$chain" ] || { echo "chain: no $chain" >&2; exit 2; }
link_words=$(uv run python tools/llvm_config.py --link static) || { echo "chain: no LLVM to link" >&2; exit 2; }

# The tree of REF, extracted into DIR (git archive: no .git, no build/).
extract() {
    rm -rf "$2"
    mkdir -p "$2" || return 1
    git -C "$ROOT" archive "$1" | tar -x -C "$2"
}

# macOS (ld64, decisions D-383): every link's charmc/charmi.toml asks for the GNU-only `-Wl,--build-id=none`
# (D-1363; Mach-O has no build-id note, and ld64's LC_UUID is already a hash of the output), which ld64 refuses,
# and the seed's tools/llvm_config.py prints GNU-only link words.  On Darwin the extracted trees get the flag
# left out (and lsp/io.charmi's errno fixed, below) and the seed gets HEAD's llvm_config.py; HEAD is built from a
# copy of charmc/ with the flag left out.
darwin=""
[ "$(uname -s)" = Darwin ] && darwin=1
# Also on Darwin: the links and HEAD are built at -O2, not -O0.  At -O0 AArch64 LLVM selects instructions with
# GlobalISel, which falls back to SelectionDAG for some functions, and on Darwin the two disagree about where the
# pieces of a first-class aggregate argument go on the stack (GlobalISel packs them, SelectionDAG does not), so a
# call between a GlobalISel function and a SelectionDAG one passes garbage (seen as `[0] ** 20` failing to type
# check in charmc-seed-2's build).  The seed (llvmlite) and the links' std.llvm cannot be told otherwise; -O2 never
# uses GlobalISel.  HEAD's std.llvm turns GlobalISel off itself (`-global-isel=0`), so that -O2 HEAD then
# rebuilds HEAD at the level asked for.
link_level=O0
head_level=$level
if [ -n "$darwin" ]; then
    link_level=O2
    [ "$level" != O0 ] || head_level=O2
fi
drop_build_id() {
    sed -e 's/^link_args = \["-Wl,--build-id=none"\]$/link_args = []/' "$1/charmi.toml" > "$1/charmi.toml.mac" &&
        mv "$1/charmi.toml.mac" "$1/charmi.toml"
}
# The links' charmc/src/lsp/io.charmi calls glibc's `__errno_location` (macOS: `__error`) on every OS.
darwin_patch() {
    drop_build_id "$1/charmc" || return 1
    f=$1/charmc/src/lsp/io.charmi
    [ ! -f "$f" ] || { sed -e 's/__errno_location()/__error()/g' "$f" > "$f.mac" && mv "$f.mac" "$f"; }
}

# Links are cached in CHARMI_CHAIN_LINKS (default OUT/links); several worktrees may share one directory: a
# link is built under a per-link lock and appears only when complete.
links=${CHARMI_CHAIN_LINKS:-$out/links}
mkdir -p "$links" || exit 2
prev=""
first=1
for ref in $(grep -v '^[[:space:]]*#' "$chain" | awk 'NF { print $1 }'); do
    sha=$(git -C "$ROOT" rev-parse -q --verify "$ref^{commit}") || {
        echo "chain: unknown ref $ref (a shallow or --no-tags clone? run git fetch --tags)" >&2; exit 1; }
    d=$links/$sha
    if [ ! -x "$d/charmc" ]; then
        exec 8>"$links/$sha.lock"
        # flock(1) is util-linux; without it (macOS) worktrees sharing a links directory are not serialised
        if command -v flock >/dev/null 2>&1; then flock 8; fi
    fi
    if [ -x "$d/charmc" ]; then
        echo "chain: $ref ($sha) cached"
    else
        src=$d/src
        extract "$ref" "$src" || { echo "chain: cannot extract $ref" >&2; exit 1; }
        if [ -n "$darwin" ]; then
            darwin_patch "$src" || exit 1
            [ -z "$first" ] || cp "$ROOT/tools/llvm_config.py" "$src/tools/llvm_config.py" || exit 1
        fi
        t0=$(date +%s)
        if [ -n "$first" ]; then
            # the Python seed: its own charmi0 builds its own charmc (8b's build.py, -O0)
            (cd "$src" && CHARMC_OPT=-$link_level LC_ALL=C TZ=UTC $scope timeout "$tmo" uv run --quiet python tests/charmc/build.py) \
                > "$d/build.log" 2>&1 || { cat "$d/build.log" >&2; echo "chain: $ref: charmi0 failed to build charmc" >&2; exit 1; }
            built=$(grep -o 'build/charmc/[0-9a-f]*/charmc' "$d/build.log" | tail -1)
            cp "$src/$built" "$d/charmc.part" || exit 1
        else
            # shellcheck disable=SC2086
            (cd "$src/charmc" && $scope timeout "$tmo" env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
                LC_ALL=C TZ=UTC "$prev" build src/main.charmi "-$link_level" --stdlib "$src/std" -o "$d/charmc.part" $link_words) \
                > "$d/build.log" 2>&1 || { cat "$d/build.log" >&2; echo "chain: $ref: the previous link failed to build it" >&2; exit 1; }
        fi
        mv "$d/charmc.part" "$d/charmc" || exit 1
        rm -rf "$src"
        echo "chain: $ref ($sha) built in $(($(date +%s) - t0)) s"
    fi
    exec 8>&-
    prev=$d/charmc
    first=""
done
[ -n "$prev" ] || { echo "chain: $chain lists no link" >&2; exit 2; }

# HEAD: the last link builds the working tree's charmc.
hash=$(python3 -I "$ROOT/scripts/chain_hash.py" "$level")
h=$out/head/$hash
if [ -x "$h/charmc" ]; then
    echo "chain: HEAD cached"
else
    mkdir -p "$h" || exit 2
    t0=$(date +%s)
    cdir=$ROOT/charmc
    if [ -n "$darwin" ]; then
        cdir=$h/src
        rm -rf "$cdir" && mkdir -p "$cdir" && cp -R "$ROOT/charmc/src" "$ROOT/charmc/testdata" "$ROOT/charmc/charmi.toml" "$cdir/" &&
            drop_build_id "$cdir" || exit 1
    fi
    # shellcheck disable=SC2086
    (cd "$cdir" && $scope timeout "$tmo" env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
        LC_ALL=C TZ=UTC "$prev" build src/main.charmi "-$head_level" --stdlib "$ROOT/std" -o "$h/charmc.part" $link_words) \
        > "$h/build.log" 2>&1 || { cat "$h/build.log" >&2; echo "chain: the last link failed to build HEAD" >&2; exit 1; }
    if [ -n "$darwin" ]; then
        # That -O2 HEAD (from the copy) builds HEAD again from charmc/ at the level asked for, as stage 2 of
        # scripts/bootstrap.sh would: ./ci.sh --bootstrap compares the two.
        # (Written as `charmc`: ld64's ad-hoc signature names the file, so `charmc.part` would differ.)
        rm -rf "$cdir" "$h/part"
        mv "$h/charmc.part" "$h/charmc.pre" && mkdir "$h/part" || exit 1
        # shellcheck disable=SC2086
        (cd "$ROOT/charmc" && $scope timeout "$tmo" env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
            LC_ALL=C TZ=UTC "$h/charmc.pre" build src/main.charmi "-$level" --stdlib "$ROOT/std" -o "$h/part/charmc" \
            $link_words) >> "$h/build.log" 2>&1 ||
            { cat "$h/build.log" >&2; echo "chain: HEAD failed to build itself" >&2; exit 1; }
        mv "$h/part/charmc" "$h/charmc.part" && rm -rf "$h/charmc.pre" "$h/part" || exit 1
    fi
    mv "$h/charmc.part" "$h/charmc"
    echo "chain: HEAD built in $(($(date +%s) - t0)) s"
    # keep the three newest HEAD builds
    ls -1dt "$out"/head/*/ 2>/dev/null | tail -n +4 | xargs rm -rf
fi
echo "chain: HEAD charmc $h/charmc"
