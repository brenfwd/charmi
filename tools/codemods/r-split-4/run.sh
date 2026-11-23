#!/bin/bash
# Re-apply the r-split-4 split on a fresh trunk tree (run from the repo root, through ./x run).
# Usage: tools/codemods/r-split-4/run.sh [--dry-run]
set -e
CC=${CHARMC:-$HOME/.cache/charmi-ci/charmc-O2/latest/charmc}
KIT=tools/codemods/r-split-4
python3 $KIT/stubs.py
for tsv in $KIT/*.tsv; do
  echo "== $tsv"
  "$CC" move --no-verify "$@" --batch "$tsv" charmc/src charmc/tests
done
python3 $KIT/fixup.py
python3 $KIT/visibility.py
# style-lint reads tracked files only: the new modules are added (intent-to-add) before it runs.
git add -N $(git ls-files --others --exclude-standard -- "charmc/*.charmi")
./x fmt $(git diff --name-only HEAD -- "*.charmi")
python3 $KIT/lint_fixes.py
./x fmt $(git diff --name-only HEAD -- "*.charmi")
python3 $KIT/baseline.py
./x style-lint --update
