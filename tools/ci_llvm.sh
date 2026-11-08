#!/bin/sh
# ci.sh's `llvm` stage (phase 8a item 9, decisions D-479): std.llvm against
# the pinned LLVM 22.1 that tools/llvm_config.py finds.
#
#   tools/ci_llvm.sh            the full tier: --check, then (CHARMI_LLVM_STAGE=1)
#                               tests/unit/test_std_llvm.py -- the regeneration
#                               diff, the hand declarations, parity with llvmlite,
#                               the qemu run, LeakSanitizer -- and tests/llvm's
#                               `test` blocks at -O0
#   tools/ci_llvm.sh --quick    the quick tier: --check only
#   tools/ci_llvm.sh --full     `./ci.sh --charmc-full`: also tests/llvm at -O2,
#                               tests/llvm linked `--link dynamic` and the
#                               fallback-21 parse test
#
# Without LLVM 22.1 it prints `llvm: skipped (no LLVM 22.1; set
# CHARMI_LLVM_CONFIG)` and passes; with CHARMI_REQUIRE_LLVM=1 (which
# `--charmc-full` sets) it fails instead.
cd "$(dirname "$0")/.." || exit 2
# charmc is the compiler (D-1374): ci.sh's $CHARMC, else the bootstrap chain's HEAD charmc.
cc=${CHARMC:-$(python3 -I -c 'import sys; sys.path.insert(0, "tests"); import compiler; print(compiler.charmc_binary())')}
mode=${1:-}
check=$(uv run python tools/llvm_config.py --check) || { echo "$check"; exit 1; }
echo "$check"
case $check in
    "llvm: skipped"*) exit 0 ;;
esac
if [ "$mode" = "--quick" ]; then
    exit 0
fi
words=$(uv run python tools/llvm_config.py --link static) || exit 1
status=0
CHARMI_LLVM_STAGE=1 uv run --group bindgen python -m unittest tests.unit.test_std_llvm || status=1
(cd tests/llvm && "$cc" test $words) || status=1
if [ "$mode" = "--full" ]; then
    CHARMI_LLVM_STAGE=1 CHARMI_LLVM_FULL=1 uv run --group bindgen python -m unittest \
        tests.unit.test_std_llvm.ParityTests || status=1
    (cd tests/llvm && "$cc" test -O2 $words) || status=1
    dyn=$(uv run python tools/llvm_config.py --link dynamic) || exit 1
    (cd tests/llvm && "$cc" test $dyn) || status=1
    CHARMI_LLVM_STAGE=1 CHARMI_LLVM_FALLBACK_TEST=1 uv run --group bindgen python -m unittest \
        tests.unit.test_std_llvm.FallbackTests || status=1
fi
exit $status
