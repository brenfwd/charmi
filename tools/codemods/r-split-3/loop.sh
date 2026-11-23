#!/bin/bash
# r-split-3, after run.sh: `./x q check`, then fix_private.py and fix_linear.py over its log, until they change
# nothing; prints the errors left (by count).   bash tools/codemods/r-split-3/loop.sh
D=$(dirname "$0"); cd "$D/../../.."
for i in $(seq 1 40); do
  ./x q -t 600 check >/dev/null 2>&1
  L=$(ls -t build/q/*-check.log | head -1)
  n=$( (python3 "$D/fix_private.py" "$L"; python3 "$D/fix_linear.py" "$L") | wc -l)
  echo "pass $i: $n"; [ "$n" -eq 0 ] && break
done
L=$(ls -t build/q/*-check.log | head -1)
./x fmt charmc/src >/dev/null
grep -o 'error\[[A-Z0-9]*\]: .*' "$L" | sort | uniq -c | sort -rn | head -40; tail -2 "$L"
