#!/bin/bash
# Re-apply the r-split-1 split on a fresh trunk tree (run from the repo root, through ./x run).
# Usage: tools/codemods/r-split-1/run.sh [--dry-run]
# --no-verify: a moved text spelling `sema.X.name` gets its import from fixup.py afterwards.
set -e
CC=${CHARMC:-$HOME/.cache/charmi-ci/charmc-O2/latest/charmc}
KIT=tools/codemods/r-split-1
python3 $KIT/stubs.py
for tsv in $KIT/*.tsv; do
  echo "== $tsv"
  "$CC" move --no-verify "$@" --batch "$tsv" charmc/src charmc/tests
done
python3 $KIT/fixup.py
python3 $KIT/baseline.py
./x fmt $(git diff --name-only HEAD -- "*.charmi"; git ls-files --others --exclude-standard -- "*.charmi")
