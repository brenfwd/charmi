#!/bin/sh
# bootstrap/wasm_bootstrap.sh -- build charmc from source with nothing but a C
# compiler, sh, clang and LLVM 22's static libraries (docs/bootstrap.md "The
# wasm seed"):
#
#   seed:    charmc for wasm32-wasi, no LLVM: the `seed` entry of third_party/deps.toml
#            (a release asset, fetched and sha256-checked into the deps cache), or $CHARMI_SEED_GZ
#   stage 0: the seed, run by bootstrap/wasm.c (or wasmtime), compiles its own
#            source (charmc/ and std/ at the manifest's commit, from git) to
#            LLVM IR for the host                         -> OUT/stage0/charmc.ll
#   stage 1: clang compiles and links that IR with LLVM   -> OUT/stage1/charmc
#            (cached by the seed's sha256, the host and LLVM: CACHE/<key>/charmc)
#   head:    stage 1 builds this tree's charmc            -> OUT/head/charmc
#   stage 2: head builds charmc                            -> OUT/stage2/charmc
#   stage 3: stage 2 builds charmc                         -> OUT/stage3/charmc
#
# and exits 0 only when stages 2 and 3 are byte-identical.  Stage 1 is the
# seed's commit as a native compiler; charmc/ and std/ use only what that
# commit accepts (docs/bootstrap.md "The wasm seed").  When this
# tree's charmc/ and std/ are the seed's commit's, `head` is stage 1 itself.
# Outside a git checkout (or with --from-tree) stage 0 compiles this tree
# instead, and stage 1 is not cached.
#
# Usage: sh bootstrap/wasm_bootstrap.sh [--out DIR] [--runtime auto|interp|wasmtime] [--level O0|O2] [--stop-after 0|1|head]
#                                       [--from-tree] [--no-cache] [--head-src DIR]
#   --out        the output directory (default build/wasm-bootstrap)
#   --runtime    what runs the seed: `auto` (default, or $CHARMI_WASM_RUNTIME:
#                `wasmtime` when on PATH, else `interp`), `interp`
#                (bootstrap/wasm.c, the trust root; several minutes) or
#                `wasmtime` (about a minute; a third-party binary)
#   --level      the level of head and stages 2 and 3 (default O2, the
#                tests' HEAD level, so stage 2 equals the tests' HEAD charmc)
#   --stop-after stop after stage 0 (the IR; no cache), stage 1 or head (both
#                read and fill the stage-1 cache; `head` always builds
#                OUT/head/charmc, even when the tree is the seed's commit:
#                tests/charmc/wasm_build.py, the tests' charmc)
#   --from-tree  stage 0 compiles this tree's charmc, not the seed's commit
#                (checks that the seed still compiles HEAD; never cached)
#   --no-cache   rebuild stage 1 even when the cache has it
#   --head-src   head compiles DIR/charmc with DIR/std (a source tree outside this checkout: `./x bootstrap`
#                builds the pinned bootstrap commit's charmc this way); stages 2 and 3 too
#   --print-stage1  print the cached stage-1 charmc this tree's seed maps to (even if not built yet) and exit;
#                the seed-compatibility check of tools/preflight.py uses exactly that compiler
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
head_src=""
while [ $# -gt 0 ]; do
    case "$1" in
    --out) shift; out=${1:?--out needs a directory} ;;
    --runtime) shift; runtime=${1:?--runtime needs auto, interp or wasmtime} ;;
    --level) shift; level=${1:?--level needs O0 or O2} ;;
    --stop-after) shift; stop=${1:?--stop-after needs 0, 1 or head} ;;
    --from-tree) from_tree=1 ;;
    --no-cache) use_cache="" ;;
    --print-stage1) print_stage1=1 ;;
    --head-src) shift; head_src=${1:?--head-src needs a directory} ;;
    -h|--help) sed -n '2,44p' "$0"; exit 0 ;;
    *) echo "wasm_bootstrap: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done
if [ -n "$head_src" ]; then
    head_src=$(cd "$head_src" 2> /dev/null && pwd) && [ -f "$head_src/charmc/src/main.charmi" ] \
        || { echo "wasm_bootstrap: --head-src needs a directory holding charmc/ and std/" >&2; exit 2; }
fi
head_root=${head_src:-$ROOT}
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
# Linux: `-llvm`, the fully static LLVM-libc target (charmc refuses every other Linux environment).
case "$(uname -s)-$(uname -m)" in
Linux-x86_64) triple=x86_64-unknown-linux-llvm ;;
Linux-aarch64|Linux-arm64) triple=aarch64-unknown-linux-llvm ;;
Darwin-arm64|Darwin-aarch64) triple=aarch64-apple-darwin ;;
*) die "no charmc target for $(uname -s) $(uname -m)" ;;
esac

# -- the seed --------------------------------------------------------------------
seed=$out/charmc.wasm
seed_gz=${CHARMI_SEED_GZ:-}
if [ -z "$seed_gz" ]; then
    command -v python3 > /dev/null 2>&1 || die "fetching the seed needs python3 (or set CHARMI_SEED_GZ to a charmc.wasm.gz)"
    seed_gz=$(python3 tools/deps.py fetch seed) || die "cannot fetch the wasm seed (./x deps fetch seed)"
fi
gzip -dc "$seed_gz" > "$seed" || die "cannot decompress $seed_gz"
want=$(sed -n 's/^sha256 //p' bootstrap/charmc.wasm.txt)
got=$( (sha256sum "$seed" 2>/dev/null || shasum -a 256 "$seed") | cut -d' ' -f1)
[ "$got" = "$want" ] || die "the seed's sha256 is $got, bootstrap/charmc.wasm.txt says $want"

# -- the C facts the seed cannot ask a preprocessor for (driver.charmi given_c_facts)
probe=$out/probe
mkdir -p "$probe"
# On Linux charmc is fully static: the facts are LLVM-libc's, so the probes see its headers only and link over it.
probe_cc=$CC
probe_libs=""
static_libc=""
if [ "$(uname -s)" = Linux ] && command -v python3 > /dev/null 2>&1 \
        && probe_head=$(python3 -I tools/llvm_config.py --probe-cflags 2> /dev/null) \
        && probe_libs=$(python3 -I tools/llvm_config.py --probe-libs 2> /dev/null); then
    probe_cc="${CLANG:-clang} $probe_head"
    static_libc=1
fi
# Never the host's C library on Linux: LLVM-libc only (CLAUDE.md).
[ "$(uname -s)" = Linux ] && [ -z "$static_libc" ] \
    && die "a Linux bootstrap needs python3 and the vendored libraries (make vendored: LLVM-libc, aws-lc, ...): Charmi never builds against the host's C library"
# Stage 0 builds for the static `-llvm` target, which names an LLVM-libc even when it only writes IR: the seed
# gets it as $CHARMI_LLVM_LIBC in a preopened directory (WASI sees no other path, and cannot build one).
stage0_libc=""
vendored_link=""
vendored_dirs=""
if [ -n "$static_libc" ]; then
    libc_dir=$(python3 -I tools/llvm_config.py --libc-dir) || die "no LLVM-libc for stage 0 (make vendored)"
    stage0_libc="--dir $libc_dir --env CHARMI_LLVM_LIBC=$libc_dir"
    # Stages 1 and HEAD link with the same pinned LLVM-libc: a cached stage 1 picks one with its own (older) rule.
    export CHARMI_LLVM_LIBC="$libc_dir"
fi
# macOS: the vendored `host` entries (libSystem), as tools/vendored.py builds them.
if [ -n "$static_libc" ] || { [ "$(uname -s)" = Darwin ] && command -v python3 > /dev/null 2>&1; }; then
    # charmc's std.crypto is aws-lc: charmc's driver adds its archives to a link, stage 1's clang link names them.
    vendored_link=$(python3 -I tools/llvm_config.py --vendored-libs) || die "no aws-lc for stage 1 (make vendored)"
    # A vendored dependency newer than the seed (BLAKE2): stage 1 passes HEAD's `@link("blake2")` as a bare `-l`.
    vendored_dirs=$(python3 -I tools/llvm_config.py --vendored-dirs) || die "tools/llvm_config.py --vendored-dirs failed"
fi
errno_fn=$(printf '#include <errno.h>\ncharmi_errno errno\n' | $probe_cc -E -P - 2>/dev/null \
    | sed -n 's/^charmi_errno[^A-Za-z_]*\([A-Za-z_][A-Za-z_0-9]*\).*/\1/p' | tail -1)
[ -n "$errno_fn" ] || die "cannot find what <errno.h> makes of errno"
# The rules of charmc's cheaders.charmi: the standard name when <spawn.h> declares it (LLVM-libc), else
# the _np one (macOS).
spawn_h=$(printf '#define _GNU_SOURCE 1\n#include <spawn.h>\n' | $probe_cc -E - 2>/dev/null)
if ! printf '%s' "$spawn_h" | grep -q 'posix_spawn_file_actions_addchdir *('; then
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
# shellcheck disable=SC2086
$probe_cc -o "$probe/layout" "$probe/layout.c" $probe_libs || die "cannot compile the struct stat probe"
layout=$("$probe/layout") || die "the struct stat probe failed"
free_sized=0
printf '#define _GNU_SOURCE 1\n#include <stdlib.h>\n' | $probe_cc -E - 2>/dev/null | grep -q 'free_sized *(' && free_sized=1
facts="errno=$errno_fn spawn_chdir=$chdir_fn layout=$layout free_sized=$free_sized"
say "C facts: $facts"

# -- which source stage 0 compiles: the seed's own commit, or this tree ---------
commit=$(sed -n 's/^commit \([0-9a-f]*\).*/\1/p' bootstrap/charmc.wasm.txt)
seed_tree=$(sed -n 's/^tree \([0-9a-f]*\).*/\1/p' bootstrap/charmc.wasm.txt)
cur_tree=""
if command -v python3 > /dev/null 2>&1 && [ -f tools/chain_hash.py ]; then
    cur_tree=$(python3 -I tools/chain_hash.py --tree 2> /dev/null || true)
fi
src=$ROOT
tree_matched_cache=""
if [ -z "$from_tree" ]; then
    if [ -n "$commit" ] && git cat-file -e "$commit^{commit}" 2> /dev/null; then
        src=$out/seed-src
        rm -rf "$src" && mkdir -p "$src" || die "cannot make $src"
        # charmc/charmi.toml names the lint plugin (`[fmt] plugins`), which every compile of charmc/ reads.
        seed_paths="charmc std"
        if git cat-file -e "$commit:tools/lint-plugin" 2> /dev/null; then seed_paths="$seed_paths tools/lint-plugin"; fi
        # shellcheck disable=SC2086 # seed_paths is a list of paths without spaces
        git archive -o "$out/seed-src.tar" "$commit" $seed_paths && tar -x -C "$src" -f "$out/seed-src.tar" \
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
if [ -z "$from_tree" ] && [ -z "$head_src" ] && [ -z "$(git status --porcelain -- charmc std 2> /dev/null)" ]; then
    if git diff --quiet "$commit" HEAD -- charmc std 2> /dev/null || [ -n "$tree_matched_cache" ]; then
        same_as_seed=1
    fi
fi

# -- the LLVM of stage 1 -----------------------------------------------------------
# tools/llvm_static_build.py's entry (LLVM main; on Linux over LLVM-libc, on macOS over libSystem): charmc is
# fully static, its clang and lld archives in.
if [ -z "${LLVM_CONFIG:-}" ] && command -v python3 > /dev/null 2>&1; then
    LLVM_CONFIG=$(python3 -I tools/llvm_config.py --config 2> /dev/null) || LLVM_CONFIG=""
fi
if [ -z "${LLVM_CONFIG:-}" ]; then
    for c in llvm-config-22 llvm-config "$HOME/.local/opt/llvm-22/bin/llvm-config" \
             /opt/homebrew/opt/llvm@22/bin/llvm-config /usr/local/opt/llvm@22/bin/llvm-config; do
        if command -v "$c" > /dev/null 2>&1 && "$c" --version | grep -q '^22\.'; then LLVM_CONFIG=$c; break; fi
    done
fi
[ -n "${LLVM_CONFIG:-}" ] || die "no llvm-config (run \`make vendored\`, or set LLVM_CONFIG)"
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
    # charmc's own words (the `--link-arg=` prefix taken off for clang): stage 1 is a clang driver link of a fully
    # static program (`--link cc`: LLVM-libc's start files and archives too); the later stages take `--link static`.
    llvm_link=$(CHARMI_LLVM_CONFIG=$LLVM_CONFIG python3 -I tools/llvm_config.py --link cc | sed 's/--link-arg=//g') \
        || die "tools/llvm_config.py failed"
    later_link=$(CHARMI_LLVM_CONFIG=$LLVM_CONFIG python3 -I tools/llvm_config.py --link static) \
        || die "tools/llvm_config.py failed"
else
    # shellcheck disable=SC2086
    llvm_link="$($LLVM_CONFIG --ldflags) $($LLVM_CONFIG --link-static --libs $components) $($LLVM_CONFIG --link-static --system-libs) -lc++"  # macOS without python3: libSystem's libc++
fi
link_os="-pthread -lm"  # the host's C library: only where Linux's LLVM-libc archives (in $llvm_link) are not used
[ "$(uname -s)" = Linux ] && link_os="-Wl,-z,now -Wl,--build-id=none"

# -- the stage-1 cache: a function of the seed, the host and LLVM -----------------
# KEYVER names the recipe below (bump it when stage 0's or stage 1's commands change).
KEYVER=3
sha() { (sha256sum 2> /dev/null || shasum -a 256) | cut -d' ' -f1; }
# ours PATH: PATH is this user's and not writable by every user (group-writable is allowed, as tools/deps.py does).
ours() { [ -O "$1" ] && [ -z "$(find "$1" -prune -perm -0002)" ]; }
# stage1_cached: the cached stage 1 is copied to OUT only when its entry is ours and the copy's sha256 is the one
# recorded when it was cached (tools/stage1_cache.py checks the same before preflight or ./x runs it): a planted or
# half-written binary is rebuilt, never run.
stage1_cached() {
    [ -x "$cache/charmc" ] && [ -f "$cache/charmc.sha256" ] || return 1
    ours "$cache" && ours "$cache/charmc" && ours "$cache/charmc.sha256" || return 1
    cp "$cache/charmc" "$out/stage1/charmc" || return 1
    [ "$(sha < "$out/stage1/charmc")" = "$(cat "$cache/charmc.sha256")" ] && return 0
    rm -f "$out/stage1/charmc"
    return 1
}
cache=""
cached=""
if [ -z "$from_tree" ] && [ -n "$use_cache" ] && [ "$stop" != 0 ]; then
    key=$(printf '%s\n' "$KEYVER" "$want" "$triple" "$facts" "$($LLVM_CONFIG --version)" "$($LLVM_CONFIG --prefix)" \
        "$CLANG" "$($CLANG --version | head -1)" "$llvm_link" "$link_os" | sha | cut -c1-16)
    cache=${CHARMI_WASM_STAGE1_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/charmi-chain/wasm-stage1}/$key
    [ -n "$print_stage1" ] && { echo "$cache/charmc"; exit 0; }
    if stage1_cached; then
        cached=1
        say "stage 0 and stage 1: cached ($cache/charmc)"
    elif [ -e "$cache/charmc" ]; then
        say "stage 1 cache $cache is not this user's or does not match its sha256: rebuilding"
    fi
fi

# -- stage 0: the seed writes charmc as LLVM IR -----------------------------------
# Every path is absolute and under a preopened directory: WASI resolves
# "/" and "." alike, so the longer preopens ROOT and OUT are what make the
# absolute paths work (in both runtimes).
# stage0: the seed compiles $src's charmc; its status is the seed's.
stage0() {
    args="build $src/charmc/src/main.charmi -O0 --stdlib $src/std --target $triple --emit-llvm-raw=$out/stage0/charmc.ll --stop-after=irbuild -o $out/stage0/unused"
    case "$runtime" in
    interp)
        # shellcheck disable=SC2086
        (cd "$src/charmc" && "$interp" --dir "$ROOT" --dir "$out" $stage0_libc --env "CHARMI_C_FACTS=$facts" --env "HOME=$out" --env TZ=UTC --env LC_ALL=C \
            "$seed" $args) ;;
    wasmtime)
        # shellcheck disable=SC2086
        # wasmtime runs wasm calls on the native stack: raise its limit and
        # wasmtime's own (deep recursion in the compiler).
        (ulimit -s unlimited 2> /dev/null; cd "$src/charmc" && wasmtime run -W max-memory-size=4294967296 \
            -W max-wasm-stack=${CHARMI_WASM_STACK:-1073741824} --dir "$ROOT" --dir "$out" $stage0_libc \
            --env "CHARMI_C_FACTS=$facts" --env "HOME=$out" --env TZ=UTC --env LC_ALL=C "$seed" $args) ;;
    esac
}
if [ -z "$cached" ]; then
t0=$(now)
case "$runtime" in
interp)
    interp=$out/wasm
    $CC -std=c99 -O2 -o "$interp" bootstrap/wasm.c || die "cannot build bootstrap/wasm.c"
    ;;
wasmtime) command -v wasmtime > /dev/null || die "--runtime wasmtime: no wasmtime on PATH" ;;
*) die "--runtime takes interp or wasmtime" ;;
esac
if ! stage0; then
    # The seed's commit can hold code for this host's target that the seed rejects (macOS-only charmi code is
    # compiled only on a Mac): this tree, kept in the seed's language, is the fallback; refresh the seed.
    [ -z "$from_tree" ] || die "stage 0 failed (the seed under $runtime)"
    say "stage 0 of the seed's commit ${commit:-?} failed for $triple: compiling this tree instead (refresh the seed)"
    src=$ROOT from_tree=1 same_as_seed="" cache=""
    stage0 || die "stage 0 failed (the seed under $runtime)"
fi
say "stage 0 (the seed, $runtime): $(( $(now) - t0 )) s"
[ "$stop" = 0 ] && exit 0

fi

# -- stage 1: the host's clang compiles the IR, LLVM is linked in ----------------
if [ -z "$cached" ]; then
t0=$(now)
$CLANG -c -O1 -Wno-override-module -Wno-frame-larger-than -o "$out/stage1/charmc.o" "$out/stage0/charmc.ll" \
    || die "clang cannot compile the seed's IR"
# shellcheck disable=SC2086
$CLANG -o "$out/stage1/charmc" "$out/stage1/charmc.o" $vendored_link $link_os $llvm_link \
    || die "the link of stage 1 failed"
say "stage 1 (clang): $(( $(now) - t0 )) s"
if [ -n "$cache" ]; then
    # charmc.tmp.$$: two checkouts filling the cache at once each move a whole file into place.
    # The hash is written before the binary: a reader between the two moves sees a mismatch and rebuilds.
    mkdir -p "$cache" && chmod go-w "$cache" && sha < "$out/stage1/charmc" > "$cache/charmc.sha256.tmp.$$" \
        && mv "$cache/charmc.sha256.tmp.$$" "$cache/charmc.sha256" \
        && cp "$out/stage1/charmc" "$cache/charmc.tmp.$$" && mv "$cache/charmc.tmp.$$" "$cache/charmc" \
        || say "cannot cache stage 1 in $cache (going on)"
fi
fi
if [ "$stop" = 1 ]; then
    say "stage 1: $out/stage1/charmc"
    exit 0
fi

link_args=${later_link:-}
if [ -z "$link_args" ]; then
    for w in $llvm_link; do link_args="$link_args --link-arg=$w"; done
fi
for w in $vendored_dirs; do link_args="$link_args --link-arg=$w"; done
prev=$out/stage1/charmc

# -- head, stages 2 and 3: stage 1 builds HEAD, which builds itself twice ---------
nocache=CHARMI_NO_CACHE=1
[ "$stop" = head ] && nocache=""
stages="head 2 3"
[ "$stop" = head ] && stages=head
[ -n "$same_as_seed" ] && [ "$stop" != head ] && stages="2 3" && say "head: this tree's charmc/ and std/ are the seed's commit's: stage 1 is HEAD's charmc"
# The seed's commit splits -O2 code generation only when asked (`CHARMI_CODEGEN_SPLIT=auto`); this tree
# splits by default at -O2.  The head build asks for it, so that the wasm route's HEAD charmc
# is byte-identical to stage 2 (ci.sh --bootstrap).  A no-op once the seed's commit has that default.
head_split=""
[ "$level" = O2 ] && head_split=CHARMI_CODEGEN_SPLIT=auto
for n in $stages; do
    dir=$out/stage$n
    split=""
    [ "$n" = head ] && dir=$out/head && split=$head_split
    t0=$(now)
    # shellcheck disable=SC2086
    # Without charmc's build cache (CHARMI_NO_CACHE=1, as bootstrap/verify.sh): every stage compiles.  `--stop-after
    # head` (the tests' charmc) uses it.
    # SDKROOT (macOS, set above): an upstream clang finds no SDK without it.
    (cd "$head_root/charmc" && env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" ${SDKROOT:+SDKROOT=$SDKROOT} LC_ALL=C TZ=UTC $nocache $split \
        "$prev" build src/main.charmi -$level --stdlib "$head_root/std" -o "$dir/charmc" $link_args) \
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
