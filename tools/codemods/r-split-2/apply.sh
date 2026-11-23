#!/bin/bash
# Re-apply the r-split-2 split on a tree before the split (run from the repo root, through ./x run).
# Usage: tools/codemods/r-split-2/apply.sh [--dry-run]
set -e
CC=${CHARMC:-$HOME/.cache/charmi-ci/charmc-O2/latest/charmc}
for d in $(cut -f2 tools/codemods/r-split-2/moves.tsv | sort -u); do
  [ -e "$d" ] || printf '// %s: part of the former %s split (see docs/checklists/w23-r-split-2.md).\n' \
    "$(basename "$d" .charmi)" "$(basename "$d" .charmi | sed 's/_.*//')" > "$d"
done
"$CC" move --no-verify "$@" --batch tools/codemods/r-split-2/moves.tsv charmc/src
python3 tools/codemods/r-split-2/qualify_conflicts.py
python3 tools/codemods/r-split-2/path_imports.py
python3 tools/codemods/r-split-2/pub_fields.py Prechecked RtSpec TypedSpec Types+mut UntakenResolver+mut BoundSite DotSym \
  EnumInfo+mut StructInfo+mut KindCache+mut Remapper+mut Code+mut Texts+mut Expansion
