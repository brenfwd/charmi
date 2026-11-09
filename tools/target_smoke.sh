#!/bin/sh
# tools/target_smoke.sh -- build and run the run-test corpus, the examples
# and std's tests on THIS machine, natively, comparing every program's
# output with what it expects (phase 6h, decisions D-386).
#
# It is the runtime check of a target that ./ci.sh cannot run here: the
# repository has no hosted CI, and macOS behaviour stays unverified until
# someone runs this script on a Mac (aarch64, macOS 11 or later) and records
# the result in docs/decisions.md (D-386).  On Linux it repeats what ./ci.sh
# already runs.  Needs uv and a C compiler (`cc` / clang; on macOS the Xcode
# command-line tools), plus OpenSSL 3 for the std.crypto programs (macOS:
# `brew install openssl@3`; charmi0 finds Homebrew's keg-only library itself,
# decisions D-515, else set CHARMI_OPENSSL_LIBDIR).  bindgen tests need
# libclang (macOS: the command-line tools' libclang.dylib is found, D-516).
#
# CHARMI_SMOKE_STATIC=1 (Linux only, phase 7d, decisions D-453) adds a fourth
# part: the static hello (`--static`, LLVM-libc, static-PIE and `--no-pie`; build the cache first with
# `uv run python tools/llvm_libc_build.py`) and std's tests built and run
# statically (`charmc test std --static`).
#
# Usage: tools/target_smoke.sh [extra tests/run_tests.py arguments]
# Exit status: 0 when all parts pass, else the first failing part's.
cd "$(dirname "$0")/.." || exit 2
echo "target_smoke: $(uname -s) $(uname -m), $(uv run python -c 'import platform, sys; print(platform.machine().lower(), sys.platform)')"
status=0
summary=""
note() {
    if [ "$status" -eq 0 ] && [ "$1" -ne 0 ]; then status=$1; fi
    if [ "$1" -eq 0 ]; then r=PASS; else r="FAIL ($1)"; fi
    summary="$summary
  $2: $r"
}
uv run python tests/run_tests.py -k run/ "$@"
note $? "corpus (tests/run)"
uv run python examples/check.py
note $? "examples"
# shellcheck disable=SC2086
"$(uv run python tests/compiler.py)" test std ${CHARMI_SMOKE_LINK_ARGS:-}
note $? "std tests"
if [ "${CHARMI_SMOKE_STATIC:-}" = 1 ]; then
    out=$(mktemp -d "${TMPDIR:-/tmp}/charmi-smoke.XXXXXX")
    "$(uv run python tests/compiler.py)" build examples/01_hello.charmi --static -o "$out/hello" && "$out/hello"
    note $? "static hello"
    # the non-PIE static executable too (phase 7f, D-503; the default is static-PIE)
    "$(uv run python tests/compiler.py)" build examples/01_hello.charmi --static --no-pie -o "$out/hello-exec" && "$out/hello-exec"
    note $? "static hello --no-pie"
    rm -rf "$out"
    "$(uv run python tests/compiler.py)" test std --static
    note $? "std tests --static"
fi
echo "target_smoke summary ($(uname -s) $(uname -m)):$summary"
if [ $status -eq 0 ]; then
    echo "target_smoke: PASS"
else
    echo "target_smoke: FAIL (status $status)"
fi
exit $status
