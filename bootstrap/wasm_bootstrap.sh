#!/bin/sh
# bootstrap/wasm_bootstrap.sh -- build charmc from source with nothing but a C
# compiler, sh, clang and LLVM 22's static libraries (docs/bootstrap.md "The
# wasm seed", decisions D-1949, D-1950):
#
#   seed:    gzip -dc bootstrap/charmc.wasm.gz (charmc for wasm32-wasi, no LLVM)
#   stage 0: the seed, run by bootstrap/wasm.c (or wasmtime), compiles this
#            tree's charmc to LLVM IR for the host        -> OUT/stage0/charmc.ll
#   stage 1: clang compiles and links that IR with LLVM   -> OUT/stage1/charmc
#   stage 2: stage 1 builds charmc                         -> OUT/stage2/charmc
#   stage 3: stage 2 builds charmc                         -> OUT/stage3/charmc
#
# and exits 0 only when stages 2 and 3 are byte-identical.
#
# Usage: sh bootstrap/wasm_bootstrap.sh [--out DIR] [--runtime interp|wasmtime] [--level O0|O2] [--stop-after 0|1]
#   --out        the output directory (default build/wasm-bootstrap)
#   --runtime    what runs the seed: `interp` (default: bootstrap/wasm.c, the
#                trust root; slow) or `wasmtime` (minutes; a third-party binary)
#   --level      the level of stages 2 and 3 (default O0)
#   --stop-after stop after stage 0 (the IR) or stage 1
# Environment: CC (default cc) builds the interpreter and runs the C probes;
# CLANG (default: the clang beside llvm-config, else clang) compiles the IR; LLVM_CONFIG (default: llvm-config-22,
# llvm-config, ~/.local/opt/llvm-22/bin/llvm-config) gives LLVM's libraries;
# CHARMI_LLVM_LINK_ARGS replaces the link words it would compute.  Put the
# whole run in a memory-capped scope on a shared host (CLAUDE.md).
set -u
cd "$(dirname "$0")/.." || exit 2
ROOT=$(pwd)
out=build/wasm-bootstrap
runtime=interp
level=O0
stop=""
while [ $# -gt 0 ]; do
    case "$1" in
    --out) shift; out=${1:?--out needs a directory} ;;
    --runtime) shift; runtime=${1:?--runtime needs interp or wasmtime} ;;
    --level) shift; level=${1:?--level needs O0 or O2} ;;
    --stop-after) shift; stop=${1:?--stop-after needs 0 or 1} ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "wasm_bootstrap: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done
mkdir -p "$out/stage0" "$out/stage1" "$out/stage2" "$out/stage3" || exit 2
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

# -- stage 0: the seed writes this tree's charmc as LLVM IR ----------------------
# Every path is absolute and under a preopened directory: wasi-libc resolves
# "/" and "." alike, so the longer preopens ROOT and OUT are what make the
# absolute paths work (in both runtimes).
args="build $ROOT/charmc/src/main.charmi -O0 --stdlib $ROOT/std --target $triple --emit-llvm-raw=$out/stage0/charmc.ll --stop-after=irbuild -o $out/stage0/unused"
t0=$(now)
case "$runtime" in
interp)
    interp=$out/wasm
    $CC -std=c99 -O2 -o "$interp" bootstrap/wasm.c || die "cannot build bootstrap/wasm.c"
    # shellcheck disable=SC2086
    (cd "$ROOT/charmc" && "$interp" --dir "$ROOT" --dir "$out" --env "CHARMI_C_FACTS=$facts" --env "HOME=$out" --env TZ=UTC --env LC_ALL=C \
        "$seed" $args) || die "stage 0 failed (the seed under bootstrap/wasm.c)"
    ;;
wasmtime)
    command -v wasmtime > /dev/null || die "--runtime wasmtime: no wasmtime on PATH"
    # shellcheck disable=SC2086
    # wasmtime runs wasm calls on the native stack: raise its limit and
    # wasmtime's own (deep recursion in the compiler, D-1950).
    (ulimit -s unlimited 2> /dev/null; cd "$ROOT/charmc" && wasmtime run -W max-memory-size=4294967296 \
        -W max-wasm-stack=${CHARMI_WASM_STACK:-1073741824} --dir "$ROOT" --dir "$out" \
        --env "CHARMI_C_FACTS=$facts" --env "HOME=$out" --env TZ=UTC --env LC_ALL=C "$seed" $args) \
        || die "stage 0 failed (the seed under wasmtime)"
    ;;
*) die "--runtime takes interp or wasmtime" ;;
esac
say "stage 0 (the seed, $runtime): $(( $(now) - t0 )) s"
[ "$stop" = 0 ] && exit 0

# -- stage 1: the host's clang compiles the IR, LLVM is linked in ----------------
if [ -z "${LLVM_CONFIG:-}" ]; then
    for c in llvm-config-22 llvm-config "$HOME/.local/opt/llvm-22/bin/llvm-config"; do
        if command -v "$c" > /dev/null 2>&1 && "$c" --version | grep -q '^22\.'; then LLVM_CONFIG=$c; break; fi
    done
fi
[ -n "${LLVM_CONFIG:-}" ] || die "no llvm-config of LLVM 22 (set LLVM_CONFIG)"
if [ -z "${CLANG:-}" ]; then
    CLANG=clang
    [ -x "$($LLVM_CONFIG --bindir)/clang" ] && CLANG=$($LLVM_CONFIG --bindir)/clang
fi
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
t0=$(now)
$CLANG -c -O1 -Wno-override-module -Wno-frame-larger-than -o "$out/stage1/charmc.o" "$out/stage0/charmc.ll" \
    || die "clang cannot compile the seed's IR"
link_os=""
[ "$(uname -s)" = Linux ] && link_os="-Wl,-z,now -Wl,--build-id=none"
# shellcheck disable=SC2086
$CLANG -o "$out/stage1/charmc" "$out/stage1/charmc.o" -pthread $link_os $llvm_link -lm \
    || die "the link of stage 1 failed"
say "stage 1 (clang): $(( $(now) - t0 )) s"
[ "$stop" = 1 ] && exit 0

# -- stages 2 and 3: charmc builds itself twice; the two must be identical -------
link_args=""
for w in $llvm_link; do link_args="$link_args --link-arg=$w"; done
prev=$out/stage1/charmc
for n in 2 3; do
    t0=$(now)
    # shellcheck disable=SC2086
    (cd "$ROOT/charmc" && env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" LC_ALL=C TZ=UTC \
        "$prev" build src/main.charmi -$level --stdlib "$ROOT/std" -o "$out/stage$n/charmc" $link_args) \
        || die "stage $n failed"
    say "stage $n: $(( $(now) - t0 )) s"
    prev=$out/stage$n/charmc
done
if cmp "$out/stage2/charmc" "$out/stage3/charmc"; then
    say "stage 2 == stage 3: $out/stage2/charmc"
    exit 0
fi
die "stage 2 and stage 3 differ"
