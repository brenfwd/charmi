#!/bin/sh
# ci.sh's `static` stage (phase 7d, decisions D-453): static executables
# against LLVM-libc.  The LLVM-libc build (tools/llvm_libc_build.py with the
# patch series tools/llvm-libc-patches, D-456; about 100 s at -j16 and 5.9 GB
# peak for both architectures, NOT part of the default run) fills the
# cache; with it this stage runs tests/unit/test_static.py's RealLibcTests
# (hello, threads, fibers, sockets, name resolution, spawn, files, epoll and
# deep recursion on x86-64 and, under qemu, AArch64; each checked to be a real
# static executable), the header probes against the install, the AArch64 std
# tests under qemu, and `charmi0 test std --static` natively.  Without the
# cache it prints why it skipped and passes -- unless CHARMI_CI=1 (CI mode),
# where it builds the cache (or fails), and CHARMI_STATIC_BUILD=1 builds it in
# a developer run too.  Run in CLAUDE.md's memory-capped scope like all of
# ci.sh; the build uses `ninja -j $CHARMI_CI_JOBS`.
cd "$(dirname "$0")/.." || exit 2

have_cache() {
    uv run python -c '
import sys
from charmi0 import staticlink
sys.exit(0 if all(staticlink.find_libc(a, None)[0] != "" for a in ("x86_64", "aarch64")) else 1)
'
}

if ! have_cache; then
    if [ "${CHARMI_CI:-}" = 1 ] || [ "${CHARMI_STATIC_BUILD:-}" = 1 ]; then
        echo "static: building LLVM-libc into ${CHARMI0_LLVM_LIBC_CACHE:-the default cache} (tools/llvm_libc_build.py)"
        timeout 5400 uv run python tools/llvm_libc_build.py --arch all || {
            echo "static: the LLVM-libc build failed" >&2
            exit 1
        }
    else
        echo "static: SKIPPED -- no LLVM-libc in ${CHARMI0_LLVM_LIBC_CACHE:-the cache}."
        echo "static: build it once with \`uv run python tools/llvm_libc_build.py\` (about two minutes), or set"
        echo "static: CHARMI_STATIC_BUILD=1 to build it here; CHARMI_CI=1 makes a missing cache a failure."
        exit 0
    fi
fi

status=0
CHARMI_STATIC= timeout 3000 uv run python -m unittest \
    tests.unit.test_static.RealLibcTests \
    tests.unit.test_cross.ProbeTests.test_sys_constants_match_llvm_libc_headers \
    tests.unit.test_cross.StdTests.test_std_tests_run_on_aarch64_linux_static || status=1
echo "static: charmi0 test std --static (x86-64, native)"
timeout 3000 uv run charmi0 test std --static || status=1
exit $status
