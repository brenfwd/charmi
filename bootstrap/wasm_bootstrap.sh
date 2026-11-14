#!/bin/sh
# bootstrap/wasm_bootstrap.sh -- build charmc from source with nothing but a C
# compiler, sh, clang and LLVM 22's static libraries (docs/bootstrap.md "The
# wasm seed", decisions D-1949, D-1950):
#
#   seed:    gzip -dc bootstrap/charmc.wasm.gz (charmc for wasm32-wasi, no LLVM)
#   stage 0: the seed, run by bootstrap/wasm.c (or wasmtime), compiles its own
#            source (charmc/ and std/ at the manifest's commit, from git) to
#            LLVM IR for the host                         -> OUT/stage0/charmc.ll
#   stage 1: clang compiles and links that IR with LLVM   -> OUT/stage1/charmc
#            (cached by the seed's sha256, the host and LLVM: CACHE/<key>/charmc)
#   links:   stage 1 builds each link of bootstrap/chain.txt after the seed's
#            commit, each the next (cached by commit; normally none: the seed
#            is refreshed instead, D-1953)                 -> LINKS/<commit>-O2/charmc
#   head:    the last of them builds this tree's charmc   -> OUT/head/charmc
#   stage 2: head builds charmc                            -> OUT/stage2/charmc
#   stage 3: stage 2 builds charmc                         -> OUT/stage3/charmc
#
# and exits 0 only when stages 2 and 3 are byte-identical.  Stage 1 is the
# seed's commit as a native compiler, so it plays the part of the chain's last
# link (docs/bootstrap.md "The chain"): it only has to build HEAD.  When this
# tree's charmc/ and std/ are the seed's commit's, `head` is stage 1 itself.
# Outside a git checkout (or with --from-tree) stage 0 compiles this tree
# instead, and stage 1 is not cached.
#
# Usage: sh bootstrap/wasm_bootstrap.sh [--out DIR] [--runtime auto|interp|wasmtime] [--level O0|O2] [--stop-after 0|1|head]
#                                       [--from-tree] [--no-cache]
#   --out        the output directory (default build/wasm-bootstrap)
#   --runtime    what runs the seed: `auto` (default, or $CHARMI_WASM_RUNTIME:
#                `wasmtime` when on PATH, else `interp`), `interp`
#                (bootstrap/wasm.c, the trust root; about 6 minutes) or
#                `wasmtime` (about 16 s; a third-party binary)
#   --level      the level of head and stages 2 and 3 (default O2, the
#                chain's HEAD level, so stage 2 equals the chain's HEAD charmc)
#   --stop-after stop after stage 0 (the IR; no cache), stage 1 or head (both
#                read and fill the stage-1 cache; `head` always builds
#                OUT/head/charmc, even when the tree is the seed's commit:
#                tests/charmc/wasm_build.py, the tests' charmc, D-1951)
#   --from-tree  stage 0 compiles this tree's charmc, not the seed's commit
#                (checks that the seed still compiles HEAD; never cached)
#   --no-cache   rebuild stage 1 even when the cache has it
#   --print-stage1  print the cached stage-1 charmc this tree's seed maps to (even if not built yet) and exit;
#                the seed-compatibility check of tools/preflight.py uses exactly that compiler (D-3276)
# Environment: CC (default cc) builds the interpreter and runs the C probes;
# CLANG (default: the clang beside llvm-config, else clang) compiles the IR; LLVM_CONFIG (default: llvm-config-22,
# llvm-config, ~/.local/opt/llvm-22/bin/llvm-config, Homebrew's llvm@22) gives LLVM's libraries;
# CHARMI_LLVM_LINK_ARGS replaces the link words it would compute.  Put the
# whole run in a memory-capped scope on a shared host (CLAUDE.md).
set -u
cd "$(dirname "$0")/.." || exit 2
ROOT=$(pwd)
export PATH="$HOME/.local/bin:$PATH"
out=build/wasm-bootstrap
runtime=${CHARMI_WASM_RUNTIME:-auto}
level=O2
stop=""
from_tree=""
use_cache=1
print_stage1=""
while [ $# -gt 0 ]; do
    case "$1" in
    --out) shift; out=${1:?--out needs a directory} ;;
    --runtime) shift; runtime=${1:?--runtime needs auto, interp or wasmtime} ;;
    --level) shift; level=${1:?--level needs O0 or O2} ;;
    --stop-after) shift; stop=${1:?--stop-after needs 0, 1 or head} ;;
    --from-tree) from_tree=1 ;;
    --no-cache) use_cache="" ;;
    --print-stage1) print_stage1=1 ;;
    -h|--help) sed -n '2,42p' "$0"; exit 0 ;;
    *) echo "wasm_bootstrap: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done
case "$stop" in ""|0|1|head) ;; *) echo "wasm_bootstrap: --stop-after takes 0, 1 or head" >&2; exit 2 ;; esac
case "$runtime" in
auto)
    if command -v wasmtime > /dev/null 2>&1; then runtime=wasmtime; else runtime=interp; fi
    ;;
interp|wasmtime) ;;
*) echo "wasm_bootstrap: --runtime takes auto, interp or wasmtime" >&2; exit 2 ;;
esac
case "$level" in O0|O2) ;; *) echo "wasm_bootstrap: --level takes O0 or O2" >&2; exit 2 ;; esac
mkdir -p "$out/stage0" "$out/stage1" "$out/head" "$out/stage2" "$out/stage3" || exit 2
out=$(cd "$out" && pwd)
CC=${CC:-cc}
say() { echo "wasm_bootstrap: $*" >&2; }
die() { say "$*"; exit 1; }
now() { date +%s; }

# -- the host --------------------------------------------------------------------
case "$(uname -s)-$(uname -m)" in
Linux-x86_64) triple=x86_64-unknown-linux-gnu ;;
Linux-aarch64|Linux-arm64) triple=aarch64-unknown-linux-gnu ;;
Darwin-arm64|Darwin-aarch64) triple=aarch64-apple-darwin ;;
*) die "no charmc target for $(uname -s) $(uname -m)" ;;
esac

# -- the seed --------------------------------------------------------------------
seed=$out/charmc.wasm
gzip -dc bootstrap/charmc.wasm.gz > "$seed" || die "cannot decompress bootstrap/charmc.wasm.gz"
want=$(sed -n 's/^sha256 //p' bootstrap/charmc.wasm.txt)
got=$( (sha256sum "$seed" 2>/dev/null || shasum -a 256 "$seed") | cut -d' ' -f1)
[ "$got" = "$want" ] || die "the seed's sha256 is $got, bootstrap/charmc.wasm.txt says $want"

# -- the C facts the seed cannot ask a preprocessor for (driver.charmi given_c_facts)
probe=$out/probe
mkdir -p "$probe"
errno_fn=$(printf '#include <errno.h>\ncharmi_errno errno\n' | $CC -E -P - 2>/dev/null \
    | sed -n 's/^charmi_errno[^A-Za-z_]*\([A-Za-z_][A-Za-z_0-9]*\).*/\1/p' | tail -1)
[ -n "$errno_fn" ] || die "cannot find what <errno.h> makes of errno"
# The rules of charmc's cheaders.charmi: glibc's name is the _np one; elsewhere
# the standard name when <spawn.h> declares it.
spawn_h=$(printf '#define _GNU_SOURCE 1\n#include <spawn.h>\n' | $CC -E - 2>/dev/null)
if [ "$(uname -s)" = Linux ] || ! printf '%s' "$spawn_h" | grep -q 'posix_spawn_file_actions_addchdir *('; then
    chdir_fn=posix_spawn_file_actions_addchdir_np
else
    chdir_fn=posix_spawn_file_actions_addchdir
fi
cat > "$probe/layout.c" <<'EOF'
#define _GNU_SOURCE 1
#include <stddef.h>
#include <stdio.h>
#include <sys/stat.h>
#include <pthread.h>
#if defined(__APPLE__)
#define M st_mtimespec
#else
#define M st_mtim
#endif
#define Z(f) sizeof(((struct stat *)0)->f)
int main(void) {
    printf("%zu,%zu,%zu,%zu,%zu,%zu,%zu,%zu,%zu,%zu,%zu\n", sizeof(struct stat), offsetof(struct stat, st_mode),
           Z(st_mode), offsetof(struct stat, st_size), Z(st_size), offsetof(struct stat, M.tv_sec), Z(M.tv_sec),
           offsetof(struct stat, M.tv_nsec), Z(M.tv_nsec), sizeof(pthread_mutex_t), sizeof(pthread_cond_t));
    return 0;
}
EOF
$CC -o "$probe/layout" "$probe/layout.c" || die "cannot compile the struct stat probe"
layout=$("$probe/layout") || die "the struct stat probe failed"
free_sized=0
printf '#define _GNU_SOURCE 1\n#include <stdlib.h>\n' | $CC -E - 2>/dev/null | grep -q 'free_sized *(' && free_sized=1
facts="errno=$errno_fn spawn_chdir=$chdir_fn layout=$layout free_sized=$free_sized"
say "C facts: $facts"

# -- which source stage 0 compiles: the seed's own commit, or this tree ---------
commit=$(sed -n 's/^commit \([0-9a-f]*\).*/\1/p' bootstrap/charmc.wasm.txt)
seed_tree=$(sed -n 's/^tree \([0-9a-f]*\).*/\1/p' bootstrap/charmc.wasm.txt)
cur_tree=""
if command -v python3 > /dev/null 2>&1 && [ -f scripts/chain_hash.py ]; then
    cur_tree=$(python3 -I scripts/chain_hash.py --tree 2> /dev/null || true)
fi
src=$ROOT
tree_matched_cache=""
if [ -z "$from_tree" ]; then
    if [ -n "$commit" ] && git cat-file -e "$commit^{commit}" 2> /dev/null; then
        src=$out/seed-src
        rm -rf "$src" && mkdir -p "$src" || die "cannot make $src"
        git archive -o "$out/seed-src.tar" "$commit" charmc std && tar -x -C "$src" -f "$out/seed-src.tar" \
            && [ -f "$src/charmc/src/main.charmi" ] || die "cannot extract charmc/ and std/ of $commit"
    elif [ -n "$seed_tree" ] && [ -n "$cur_tree" ] && [ "$seed_tree" = "$cur_tree" ]; then
        say "seed commit ${commit:-?} rewritten, but charmc/ + std/ tree ($seed_tree) matches: stage 0 uses this tree"
        tree_matched_cache=1
    else
        say "no git history with the seed's commit ${commit:-?}: stage 0 compiles this tree"
        from_tree=1
    fi
fi
same_as_seed=""
if [ -z "$from_tree" ] && [ -z "$(git status --porcelain -- charmc std 2> /dev/null)" ]; then
    if git diff --quiet "$commit" HEAD -- charmc std 2> /dev/null || [ -n "$tree_matched_cache" ]; then
        same_as_seed=1
    fi
fi

# -- the LLVM of stage 1 -----------------------------------------------------------
if [ -z "${LLVM_CONFIG:-}" ]; then
    for c in llvm-config-22 llvm-config "$HOME/.local/opt/llvm-22/bin/llvm-config" \
             /opt/homebrew/opt/llvm@22/bin/llvm-config /usr/local/opt/llvm@22/bin/llvm-config; do
        if command -v "$c" > /dev/null 2>&1 && "$c" --version | grep -q '^22\.'; then LLVM_CONFIG=$c; break; fi
    done
fi
[ -n "${LLVM_CONFIG:-}" ] || die "no llvm-config of LLVM 22 (set LLVM_CONFIG)"
if [ "$(uname -s)" = Darwin ] && [ -z "${SDKROOT:-}" ] && command -v xcrun > /dev/null 2>&1; then
    sdk=$(xcrun --show-sdk-path 2> /dev/null || true)
    [ -n "$sdk" ] && SDKROOT=$sdk && export SDKROOT
fi
if [ -z "${CLANG:-}" ]; then
    CLANG=clang
    [ -x "$($LLVM_CONFIG --bindir)/clang" ] && CLANG=$($LLVM_CONFIG --bindir)/clang
fi

# The LLVM link words: stage 1's link, and the --link-arg words of the later stages.
components="core irreader target passes analysis bitwriter support x86codegen x86asmparser x86desc x86info aarch64codegen aarch64asmparser aarch64desc aarch64info webassemblycodegen webassemblydesc webassemblyinfo"
if [ -n "${CHARMI_LLVM_LINK_ARGS:-}" ]; then
    llvm_link=$CHARMI_LLVM_LINK_ARGS
elif command -v python3 > /dev/null 2>&1; then
    # charmc's own words (the `--link-arg=` prefix taken off for clang).
    llvm_link=$(CHARMI_LLVM_CONFIG=$LLVM_CONFIG python3 -I tools/llvm_config.py --link static | sed 's/--link-arg=//g') \
        || die "tools/llvm_config.py failed"
else
    # shellcheck disable=SC2086
    llvm_link="$($LLVM_CONFIG --ldflags) $($LLVM_CONFIG --link-static --libs $components) $($LLVM_CONFIG --link-static --system-libs) -lstdc++"
fi
link_os=""
[ "$(uname -s)" = Linux ] && link_os="-Wl,-z,now -Wl,--build-id=none"

# -- the stage-1 cache: a function of the seed, the host and LLVM -----------------
# KEYVER names the recipe below (bump it when stage 0's or stage 1's commands change).
KEYVER=1
sha() { (sha256sum 2> /dev/null || shasum -a 256) | cut -d' ' -f1; }
cache=""
if [ -z "$from_tree" ] && [ -n "$use_cache" ] && [ "$stop" != 0 ]; then
    key=$(printf '%s\n' "$KEYVER" "$want" "$triple" "$facts" "$($LLVM_CONFIG --version)" "$($LLVM_CONFIG --prefix)" \
        "$CLANG" "$($CLANG --version | head -1)" "$llvm_link" "$link_os" | sha | cut -c1-16)
    cache=${CHARMI_WASM_STAGE1_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/charmi-chain/wasm-stage1}/$key
    [ -n "$print_stage1" ] && { echo "$cache/charmc"; exit 0; }
    if [ -x "$cache/charmc" ]; then
        cp "$cache/charmc" "$out/stage1/charmc" || die "cannot copy $cache/charmc"
        say "stage 0 and stage 1: cached ($cache/charmc)"
    fi
fi

# -- stage 0: the seed writes charmc as LLVM IR -----------------------------------
# Every path is absolute and under a preopened directory: wasi-libc resolves
# "/" and "." alike, so the longer preopens ROOT and OUT are what make the
# absolute paths work (in both runtimes).
args="build $src/charmc/src/main.charmi -O0 --stdlib $src/std --target $triple --emit-llvm-raw=$out/stage0/charmc.ll --stop-after=irbuild -o $out/stage0/unused"
if [ -z "$cache" ] || [ ! -x "$cache/charmc" ]; then
t0=$(now)
case "$runtime" in
interp)
    interp=$out/wasm
    $CC -std=c99 -O2 -o "$interp" bootstrap/wasm.c || die "cannot build bootstrap/wasm.c"
    # shellcheck disable=SC2086
    (cd "$src/charmc" && "$interp" --dir "$ROOT" --dir "$out" --env "CHARMI_C_FACTS=$facts" --env "HOME=$out" --env TZ=UTC --env LC_ALL=C \
        "$seed" $args) || die "stage 0 failed (the seed under bootstrap/wasm.c)"
    ;;
wasmtime)
    command -v wasmtime > /dev/null || die "--runtime wasmtime: no wasmtime on PATH"
    # shellcheck disable=SC2086
    # wasmtime runs wasm calls on the native stack: raise its limit and
    # wasmtime's own (deep recursion in the compiler, D-1950).
    (ulimit -s unlimited 2> /dev/null; cd "$src/charmc" && wasmtime run -W max-memory-size=4294967296 \
        -W max-wasm-stack=${CHARMI_WASM_STACK:-1073741824} --dir "$ROOT" --dir "$out" \
        --env "CHARMI_C_FACTS=$facts" --env "HOME=$out" --env TZ=UTC --env LC_ALL=C "$seed" $args) \
        || die "stage 0 failed (the seed under wasmtime)"
    ;;
*) die "--runtime takes interp or wasmtime" ;;
esac
say "stage 0 (the seed, $runtime): $(( $(now) - t0 )) s"
[ "$stop" = 0 ] && exit 0

fi

# -- stage 1: the host's clang compiles the IR, LLVM is linked in ----------------
if [ -z "$cache" ] || [ ! -x "$cache/charmc" ]; then
t0=$(now)
$CLANG -c -O1 -Wno-override-module -Wno-frame-larger-than -o "$out/stage1/charmc.o" "$out/stage0/charmc.ll" \
    || die "clang cannot compile the seed's IR"
# shellcheck disable=SC2086
$CLANG -o "$out/stage1/charmc" "$out/stage1/charmc.o" -pthread $link_os $llvm_link -lm \
    || die "the link of stage 1 failed"
say "stage 1 (clang): $(( $(now) - t0 )) s"
if [ -n "$cache" ]; then
    # charmc.tmp.$$: two checkouts filling the cache at once each move a whole file into place.
    mkdir -p "$cache" && cp "$out/stage1/charmc" "$cache/charmc.tmp.$$" && mv "$cache/charmc.tmp.$$" "$cache/charmc" \
        || say "cannot cache stage 1 in $cache (going on)"
fi
fi
if [ "$stop" = 1 ]; then
    say "stage 1: $out/stage1/charmc"
    exit 0
fi

# -- links: the chain's links after the seed's commit (D-1951, D-1953) ------------
# Since D-1953 (the seed fits wasm32's 4 GiB again after D-1964) a new construct in charmc/ or std/ refreshes the
# seed instead of cutting a link, so no link comes after the seed's commit and this step builds nothing.  It stays
# for a seed older than the chain's last link (a checkout of an older tree, or a link cut for the audit): stage 1
# builds, in order, each link of bootstrap/chain.txt whose commit comes after the seed's (the same tags as the chain,
# cached by commit in LINKS/<commit>-O2/charmc: $CHARMI_WASM_LINKS or ~/.cache/charmi-chain/wasm-links), and the last
# builds HEAD.
link_args=""
for w in $llvm_link; do link_args="$link_args --link-arg=$w"; done
prev=$out/stage1/charmc
if [ -z "$from_tree" ]; then
    links=${CHARMI_WASM_LINKS:-${XDG_CACHE_HOME:-$HOME/.cache}/charmi-chain/wasm-links}
    for ref in $(sed 's/#.*//' bootstrap/chain.txt | awk 'NF { print $1 }'); do
        lsha=$(git rev-parse -q --verify "$ref^{commit}") || die "no commit for the chain's $ref (git fetch --tags)"
        [ "$lsha" != "$commit" ] && git merge-base --is-ancestor "$commit" "$lsha" || continue
        d=$links/$lsha-O2
        if [ ! -x "$d/charmc" ]; then
            t0=$(now)
            lsrc=$out/link-src
            rm -rf "$lsrc" && mkdir -p "$lsrc" "$d" || die "cannot make $lsrc"
            git archive "$lsha" charmc std | tar -x -C "$lsrc" || die "cannot extract charmc/ and std/ of $ref"
            # shellcheck disable=SC2086
            (cd "$lsrc/charmc" && env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" LC_ALL=C TZ=UTC \
                "$prev" build src/main.charmi -O2 --stdlib "$lsrc/std" -o "$d/charmc.part.$$" $link_args) \
                || die "link $ref: the previous compiler cannot build it"
            mv "$d/charmc.part.$$" "$d/charmc" || die "cannot move $d/charmc into place"
            rm -rf "$lsrc"
            say "link $ref ($lsha): $(( $(now) - t0 )) s"
        else
            say "link $ref: cached ($d/charmc)"
        fi
        prev=$d/charmc
        same_as_seed=""
    done
fi

# -- head, stages 2 and 3: the last link builds HEAD, which builds itself twice ---
nocache=CHARMI_NO_CACHE=1
[ "$stop" = head ] && nocache=""
stages="head 2 3"
[ "$stop" = head ] && stages=head
[ -n "$same_as_seed" ] && [ "$stop" != head ] && stages="2 3" && say "head: this tree's charmc/ and std/ are the seed's commit's: stage 1 is HEAD's charmc"
for n in $stages; do
    dir=$out/stage$n
    [ "$n" = head ] && dir=$out/head
    t0=$(now)
    # shellcheck disable=SC2086
    # Without charmc's build cache (CHARMI_NO_CACHE=1, as scripts/bootstrap.sh): every stage compiles.  `--stop-after
    # head` (the tests' charmc) uses it, as scripts/bootstrap_chain.sh's HEAD build does.
    (cd "$ROOT/charmc" && env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" LC_ALL=C TZ=UTC $nocache \
        "$prev" build src/main.charmi -$level --stdlib "$ROOT/std" -o "$dir/charmc" $link_args) \
        || die "$n failed"
    case "$n" in head) say "head: $(( $(now) - t0 )) s" ;; *) say "stage $n: $(( $(now) - t0 )) s" ;; esac
    prev=$dir/charmc
done
if [ "$stop" = head ]; then
    say "head: $out/head/charmc"
    exit 0
fi
if cmp "$out/stage2/charmc" "$out/stage3/charmc"; then
    say "stage 2 == stage 3: $out/stage2/charmc"
    exit 0
fi
die "stage 2 and stage 3 differ"
