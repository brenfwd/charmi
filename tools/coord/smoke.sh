#!/bin/sh
# tools/coord/smoke.sh [CHECK...] -- the cheap checks of what only master-ci ran before (2026-11-27: one P0202 and one
# F0204 broke seven of its stages, each visible in seconds):
#
#   std-link  `charmc test std` builds one binary of all std's tests (P0202: test_main or a fiber stack over 8 MiB)
#   wasm      examples/01_hello.charmi and docs/by-example/46-webassembly.charmi build for wasm32-wasi (F0204: a std
#             module the target lacks), and hello runs under wasmtime when it is installed
#   static    examples/01_hello.charmi links statically against LLVM-libc and runs
#
# Each prints `SMOKE <check> PASS|FAIL|SKIP <s> s`; a failure also prints `FAIL     smoke/<check>` and the compiler's
# first error lines (the queue attributes a red by those names).  Exit 1 when a check failed; a missing WASI SDK,
# LLVM-libc cache or wasmtime skips what needs it.  CHARMC is the compiler (default build/dev/charmc); run under
# `./x run --` (charmi.slice).
CHARMC=${CHARMC:-build/dev/charmc}
CACHE=${XDG_CACHE_HOME:-$HOME/.cache}
WASI_SDK=${CHARMI_WASI_SDK:-$CACHE/charmc/wasi-sdk}
LIBC_CACHE=${CHARMI_LLVM_LIBC_CACHE:-$CACHE/charmc/llvm-libc}
TMP=$(mktemp -d "${TMPDIR:-/tmp}/charmi-smoke.XXXXXX") || exit 2
trap 'rm -rf "$TMP"' EXIT
failed=0

SKIPPED=77
# check NAME: runs the function NAME (output to $TMP/NAME.out) and reports it; it returns $SKIPPED, printing why, to skip.
check() {
    name=$1
    t0=$(date +%s)
    "$(echo "$name" | tr - _)" > "$TMP/$name.out" 2>&1
    rc=$?
    secs=$(( $(date +%s) - t0 ))
    if [ "$rc" = "$SKIPPED" ]; then echo "SMOKE $name SKIP $secs s ($(cat "$TMP/$name.out"))"; return 0; fi
    echo "SMOKE $name $([ $rc = 0 ] && echo PASS || echo FAIL) $secs s"
    [ "$rc" = 0 ] && return 0
    echo "FAIL     smoke/$name"
    grep -m8 -e 'error\[' -e 'error:' -e 'panicked' "$TMP/$name.out" || tail -n 8 "$TMP/$name.out"
    failed=1
}

std_link() { "$CHARMC" test std --filter "no such test anywhere"; }

wasm() {
    [ -f "$WASI_SDK/bin/clang" ] || { echo "no WASI SDK in $WASI_SDK"; return $SKIPPED; }
    for src in examples/01_hello.charmi docs/by-example/46-webassembly.charmi; do
        "$CHARMC" build "$src" --target wasm32-wasi -o "$TMP/$(basename "$src" .charmi).wasm" || return 1
    done
    ! command -v wasmtime > /dev/null || wasmtime "$TMP/01_hello.wasm"
}

static() {
    [ -d "$LIBC_CACHE" ] || { echo "no LLVM-libc in $LIBC_CACHE"; return $SKIPPED; }
    "$CHARMC" build examples/01_hello.charmi --static -o "$TMP/hello" && "$TMP/hello"
}

[ $# -gt 0 ] || set -- std-link wasm static
for name; do
    case $name in
        std-link | wasm | static) check "$name" ;;
        *) echo "smoke: unknown check $name (std-link wasm static)" >&2; exit 2 ;;
    esac
done
exit $failed
