#!/bin/bash
# r-split-3: re-run after a reset to origin/<trunk>.  prep (renames, pub fields), one `charmc move --batch` over
# every plan (gen.py turns each *.plan into a TSV; the stubs it makes are the destinations), then post (name
# clashes `charmc move` cannot resolve) and fix_private.py (fields and methods the moved code now reaches).
#   ./x run -- bash tools/codemods/r-split-3/run.sh [PLAN...] && bash tools/codemods/r-split-3/loop.sh
set -e
D=$(dirname "$0"); R=$(cd "$D/../../.." && pwd); cd "$R"
C=${CHARMC:-$HOME/.cache/charmi-ci/charmc-O2/latest/charmc}
python3 "$D/prep.py"
plans=("$@")
[ ${#plans[@]} -gt 0 ] || plans=("$D"/*.plan)
: > "$D/all.tsv"
for p in "${plans[@]}"; do
  python3 "$D/gen.py" "$p" > "${p%.plan}.tsv"
  cat "${p%.plan}.tsv" >> "$D/all.tsv"
done
"$C" move --no-verify --batch "$D/all.tsv" | grep -v '^made ' || true
python3 "$D/post.py"
