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
# `brew install openssl@3`, then pass its library directory, e.g.
#   CHARMI_SMOKE_LINK_ARGS="--link-arg -L$(brew --prefix openssl@3)/lib" tools/target_smoke.sh
# ).
#
# Usage: tools/target_smoke.sh [extra tests/run_tests.py arguments]
# Exit status: 0 when all three parts pass, else the first failing part's.
cd "$(dirname "$0")/.." || exit 2
echo "target_smoke: $(uname -s) $(uname -m), $(uv run python -c 'from charmi0 import targets; print(targets.host_triple_guess())')"
status=0
note() { if [ "$status" -eq 0 ] && [ "$1" -ne 0 ]; then status=$1; fi; }
uv run python tests/run_tests.py -k run/ "$@"
note $?
uv run python examples/check.py
note $?
# shellcheck disable=SC2086
uv run charmi0 test std ${CHARMI_SMOKE_LINK_ARGS:-}
note $?
if [ $status -eq 0 ]; then
    echo "target_smoke: PASS"
else
    echo "target_smoke: FAIL (status $status)"
fi
exit $status
