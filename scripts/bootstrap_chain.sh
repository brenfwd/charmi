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
#   --level  the level of HEAD's charmc (default O2, scripts/chain_hash.py's HEAD_LEVEL: the charmc the tests
#            and the tools run, D-1872)
#
# The charmc links are built at -O2 (D-1872: an -O2 link builds HEAD in about half the time); the Python seed's
# charmc at its own build.py's -O0.  A deterministic charmc's output does not depend on its own level.
#
# Prints `chain: HEAD charmc OUT/head/<hash>/charmc` last.  Links are cached in
# LINKS/<commit>/charmc (the seed) and LINKS/<commit>-O2/charmc (a tag never changes), LINKS being
# $CHARMI_CHAIN_LINKS or ~/.cache/charmi-chain/links (shared by every checkout on the host; `local` means OUT/links), HEAD's charmc in
# OUT/head/<hash of charmc/ and std/, uncommitted changes included>/charmc.
# Every build runs in a memory-capped scope with a timeout (CLAUDE.md):
# ${CHARMI_BOOTSTRAP_SCOPE-systemd-run --user --scope -q -p MemoryMax=8G ...}.
cd "$(dirname "$0")/.." || exit 2
ROOT=$(pwd)
out=build/chain
level=O2
link_level=O2
while [ $# -gt 0 ]; do
    case "$1" in
    --out) shift; out=${1:-}; [ -n "$out" ] || { echo "chain: --out needs a directory" >&2; exit 2; } ;;
    --out=*) out=${1#--out=} ;;
    --level) shift; level=${1:-} ;;
    --level=*) level=${1#--level=} ;;
    -h|--help) sed -n '2,23p' "$0"; exit 0 ;;
    *) echo "chain: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done
case $level in O0|O2|Os) ;; *) echo "chain: --level takes O0, O2 or Os" >&2; exit 2 ;; esac
tmo=$(awk -v s="${CHARMI_TIMEOUT_SCALE:-1}" 'BEGIN { if (s + 0 < 1) s = 1; print int(1800 * s) }')  # a hang guard (D-1478)
scope=${CHARMI_BOOTSTRAP_SCOPE-systemd-run --user --scope -q -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 --}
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

# Links are cached in CHARMI_CHAIN_LINKS (default ~/.cache/charmi-chain/links, D-1872: every checkout on the
# host shares them; they assume the host's one LLVM); a link is built under a per-link lock and appears only
# when complete.  A tag never changes, so a link is built once per host, not once per worktree (D-1480);
# CHARMI_CHAIN_LINKS=local keeps them in OUT/links.
links=${CHARMI_CHAIN_LINKS:-${XDG_CACHE_HOME:-$HOME/.cache}/charmi-chain/links}
[ "$links" = local ] && links=$out/links
mkdir -p "$links" || exit 2
prev=""
first=1
for ref in $(grep -v '^[[:space:]]*#' "$chain" | awk 'NF { print $1 }'); do
    sha=$(git -C "$ROOT" rev-parse -q --verify "$ref^{commit}") || {
        echo "chain: unknown ref $ref (a shallow or --no-tags clone? run git fetch --tags)" >&2; exit 1; }
    d=$links/$sha
    [ -n "$first" ] || d=$d-$link_level
    if [ ! -x "$d/charmc" ]; then
        exec 8>"$d.lock"
        flock 8
    fi
    if [ -x "$d/charmc" ]; then
        echo "chain: $ref ($sha) cached"
    else
        src=$d/src
        extract "$ref" "$src" || { echo "chain: cannot extract $ref" >&2; exit 1; }
        t0=$(date +%s)
        if [ -n "$first" ]; then
            # the Python seed: its own charmi0 builds its own charmc (8b's build.py, -O0)
            (cd "$src" && LC_ALL=C TZ=UTC $scope timeout "$tmo" uv run --quiet python tests/charmc/build.py) \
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
    # shellcheck disable=SC2086
    (cd "$ROOT/charmc" && $scope timeout "$tmo" env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
        LC_ALL=C TZ=UTC "$prev" build src/main.charmi "-$level" --stdlib "$ROOT/std" -o "$h/charmc.part" $link_words) \
        > "$h/build.log" 2>&1 || { cat "$h/build.log" >&2; echo "chain: the last link failed to build HEAD" >&2; exit 1; }
    mv "$h/charmc.part" "$h/charmc"
    echo "chain: HEAD built in $(($(date +%s) - t0)) s"
    # keep the three newest HEAD builds
    ls -1dt "$out"/head/*/ 2>/dev/null | tail -n +4 | xargs rm -rf
fi
# build/bin/charmi and build/bin/charmc: stable links to HEAD's binary for PATH (one program under both names,
# D-2018; std is found through the link's target)
[ "$level" != O0 ] || { mkdir -p "$ROOT/build/bin" && ln -sfn "$h/charmc" "$ROOT/build/bin/charmi" && ln -sfn "$h/charmc" "$ROOT/build/bin/charmc"; } || true
echo "chain: HEAD charmc $h/charmc"
