#!/bin/sh
# 11x phase B (D-1831): `fn || (` -> `fn (` in the trees `charmc fmt --check` covers, one file at a time (token-only;
# re-runnable after a rebase).  std needs the charmc-seed link that accepts `fn (` closures (see STATE.md).
W=$(git rev-parse --show-toplevel) || exit 2
cd "$W" || exit 2
for f in $(grep -rl --include='*.charmi' --include='*.in' 'fn || (' std examples tests/run tests/reject tests/test tests/fmt); do
    sed -i 's/fn || (/fn (/g' "$f"
done
