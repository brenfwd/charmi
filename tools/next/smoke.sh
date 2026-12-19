#!/bin/bash
# Smoke test: run each example with charmi-next on both back ends and compare stdout (and exit 0) to the golden,
# the example's own `// expect-output:` block (`// expect-output-linux:` first).  The installed old charmc is only an
# informational column: it is not the oracle (docs/spec/ is).
# Usage: tools/next/smoke.sh EXAMPLES_DIR OUT_TSV [NAME-PREFIX...]    (run it as `./x run -- tools/next/smoke.sh ...`)
# Columns: example, backend, OK|DIFF against the golden, exit codes, old charmc vs golden (old=same|differs|none), first error line.
ex=$(cd "$1" && pwd); out=$2; shift 2
old=${OLD_CHARMC:-$HOME/source/cp-next/build/bin/charmc}; new=${CHARMI_NEXT:-$HOME/.local/bin/charmi-next}
here=$(cd "$(dirname "$0")/../.." && pwd); t=$(mktemp -d /tmp/smoke.XXXXXX); : > "$out"
golden() { python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import check; g = check.expected_output_here(open(sys.argv[2]).read()); sys.stdout.write("" if g is None else g)' "$here/examples" "$1"; }
for f in "$ex"/*.charmi; do
  n=$(basename "$f" .charmi)
  [ $# -gt 0 ] && ! printf '%s\n' "$@" | grep -qxF -e "${n%%_*}" -e "$n" && continue
  golden "$f" > "$t/$n.golden"
  if [ -x "$old" ]; then
    (cd "$t" && timeout 120 "$old" run "$f" </dev/null >"$t/$n.old" 2>/dev/null); eo=$?
    if [ $eo -eq 0 ] && cmp -s "$t/$n.golden" "$t/$n.old"; then o=same; else o=differs; fi
  else o=none; fi
  for be in native llvm; do
    (cd "$t" && timeout 180 "$new" run --backend $be "$f" </dev/null >"$t/$n.$be" 2>"$t/$n.$be.err"); en=$?
    if [ $en -eq 0 ] && cmp -s "$t/$n.golden" "$t/$n.$be"; then v=OK; else v=DIFF; fi
    printf '%s\t%s\t%s\tnew=%s\told=%s\t%s\n' "$n" "$be" "$v" "$en" "$o" \
      "$(grep -m1 -E 'error|internal|not implemented' "$t/$n.$be.err" | cut -c1-120)" >> "$out"
  done
done
echo "DONE logs=$t" >> "$out"
