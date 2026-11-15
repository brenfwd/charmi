#!/bin/sh
# ci.sh's `static` stage (phase 7d, decisions D-453; phase 7e, D-459): static
# executables against LLVM-libc, and std.crypto against OpenSSL built from source
# for it.  The LLVM-libc build (tools/llvm_libc_build.py with the
# patch series tools/llvm-libc-patches, D-456; about 100 s and 5.9 GB
# peak for both architectures) and the OpenSSL build (tools/openssl_build.py,
# libcrypto.a for both architectures, about 75 s each at -j4 in a 150 MB
# scope; the 53 MB source tarball is downloaded once and needs perl and the
# `gnumake` wheel) fill the cache; both are NOT part of the default run.  With
# the caches this stage runs tests/unit/test_static.py's RealLibcTests (hello,
# threads, fibers, sockets, name resolution, spawn, files, epoll and deep
# recursion on x86-64 and, under qemu, AArch64; each checked to be a real static
# executable: static-PIE by default, phase 7f, D-503; a `--no-pie` subset keeps
# 7d's ET_EXEC),
# tests/unit/test_static_pie.py's RealPieTests (ASLR, RELRO, RELA and RELR links,
# the refused inputs), tests/unit/test_openssl.py's RealOpensslTests (every std.crypto
# program, the exit/thread/fiber programs, the undefined-symbol audit, the
# static-PIE link), tests/unit/test_c_malloc.py's RealCMallocTests (`--c-malloc=charmi`, phase 7g,
# D-513: the malloc contract, threads, `--leak-check=all`, some of the programs above and the
# std.crypto programs with Charmi's allocator for C, both architectures), tests/unit/test_phase7h.py's
# StaticTests (the process allocator from 8 threads, Scudo and `--c-malloc=charmi`, phase 7h), the header probes
# against the install, the AArch64 std tests under qemu, `charmc test std --static` natively
# (the crypto modules included; again with `--c-malloc=charmi`)
# and examples/minecraft's server and bots built `--static`.  Without the caches
# it prints why it skipped and passes -- unless CHARMI_CI=1 (CI mode), where it
# builds them (or fails: a missing tarball or perl is a failing stage), and
# CHARMI_STATIC_BUILD=1 builds them in a developer run too.  Run in CLAUDE.md's
# memory-capped scope like all of ci.sh; the builds use `-j $CHARMI_CI_JOBS`.
cd "$(dirname "$0")/.." || exit 2
# scaled N: a wall-clock hang timeout of N seconds times CHARMI_TIMEOUT_SCALE (at least 1; D-1478)
scaled() { awk -v s="${CHARMI_TIMEOUT_SCALE:-1}" -v n="$1" 'BEGIN { if (s + 0 < 1) s = 1; print int(n * s) }'; }
# charmc is the compiler (D-1374): ci.sh's $CHARMC, else the bootstrap chain's HEAD charmc.
cc=${CHARMC:-$(python3 -I -c 'import sys; sys.path.insert(0, "tests"); import compiler; print(compiler.charmc_binary())')}

have_libc() {
    uv run python -c '
import sys
sys.path.insert(0, "tools")
import staticlink
sys.exit(0 if all(staticlink.find_libc(a, None)[0] != "" for a in ("x86_64", "aarch64")) else 1)
'
}

have_openssl() {
    uv run python -c '
import sys
sys.path.insert(0, "tools")
import staticlink
ok = True
for a in ("x86_64", "aarch64"):
    libc = staticlink.find_libc(a, None)[0]
    ok = ok and libc != "" and staticlink.find_openssl(a, libc, None)[0] != ""
sys.exit(0 if ok else 1)
'
}

want_build() {
    [ "${CHARMI_CI:-}" = 1 ] || [ "${CHARMI_STATIC_BUILD:-}" = 1 ]
}

if ! have_libc; then
    if want_build; then
        echo "static: building LLVM-libc into ${CHARMI_LLVM_LIBC_CACHE:-the default cache} (tools/llvm_libc_build.py)"
        timeout "$(scaled 5400)" uv run python tools/llvm_libc_build.py --arch all || {
            echo "static: the LLVM-libc build failed" >&2
            exit 1
        }
    else
        echo "static: SKIPPED -- no LLVM-libc in ${CHARMI_LLVM_LIBC_CACHE:-the cache}."
        echo "static: build it once with \`uv run python tools/llvm_libc_build.py\` (about two minutes), or set"
        echo "static: CHARMI_STATIC_BUILD=1 to build it here; CHARMI_CI=1 makes a missing cache a failure."
        exit 0
    fi
fi

if ! have_openssl; then
    if want_build; then
        echo "static: building OpenSSL's libcrypto against LLVM-libc (tools/openssl_build.py)"
        timeout "$(scaled 3000)" uv run python tools/openssl_build.py --arch all || {
            echo "static: the OpenSSL build failed (it needs perl, the gnumake wheel and, once, the network)" >&2
            exit 1
        }
    else
        echo "static: SKIPPED -- no OpenSSL entry in ${CHARMI_LLVM_LIBC_CACHE:-the cache}."
        echo "static: build it once with \`uv run python tools/openssl_build.py\` (about two minutes; needs perl),"
        echo "static: or set CHARMI_STATIC_BUILD=1 to build it here; CHARMI_CI=1 makes a missing entry a failure."
        exit 0
    fi
fi

status=0
CHARMI_STATIC= timeout "$(scaled 3000)" uv run python -m unittest \
    tests.unit.test_static.RealLibcTests \
    tests.unit.test_static_pie.RealPieTests \
    tests.unit.test_openssl.RealOpensslTests \
tests.unit.test_std_tls.StaticTlsTests \
    tests.unit.test_c_malloc.RealCMallocTests \
    tests.unit.test_phase7h.StaticTests \
    tests.unit.test_cross.ProbeTests.test_sys_constants_match_llvm_libc_headers \
    tests.unit.test_cross.StdTests.test_std_tests_run_on_aarch64_linux_static || status=1
echo "static: charmc test std --static (x86-64, native)"
timeout "$(scaled 3000)" "$cc" test std --static || status=1
echo "static: charmc test std --static --c-malloc=charmi (x86-64, native; std.heap.cmalloc serves C)"
timeout "$(scaled 3000)" "$cc" test std --static --c-malloc=charmi || status=1
echo "static: examples/minecraft --static (server and bots; tests/minecraft)"
CHARMI_MC_STATIC=1 timeout "$(scaled 3000)" uv run python -m unittest discover -s tests/minecraft -p 'test_[!l]*.py' || status=1
CHARMI_MC_STATIC=1 timeout "$(scaled 3000)" uv run python -m unittest discover -s tests/minecraft -p test_load.py || status=1
exit $status
