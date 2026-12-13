#!/bin/bash
# landb.sh — batched landing onto origin/rewrite with jj (colocated ~/source/cp-rw).
#
# Queue a lane:   landb.sh add REF "Merge rw-x: ..."     (REF: a commit id, a git branch or a jj bookmark)
# Land the queue: landb.sh run                            (serialized by a lock; a no-op on an empty queue)
#
# A run takes every queued lane and merges them one after another onto rewrite@origin, one two-parent merge
# per lane (so a bisect can name the lane).  A lane whose merge conflicts is left out of the batch and reported
# (CONFLICT REF files); jj records the conflict instead of aborting, so the rest still land.  The batch's tip
# then runs every check once; green pushes it all.  A red batch of more than one lane is retried one lane at a
# time, so one bad lane never holds back the others.
set -o pipefail
S=/tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad
Q=$S/landb.queue
L=$S/landb-logs
mkdir -p "$L"
cd ~/source/cp-rw || exit 1

if [ "$1" = add ]; then
  printf '%s\t%s\n' "$2" "$3" >> "$Q"; echo "QUEUED $2"; exit 0
fi
[ "$1" = run ] || { echo "usage: landb.sh add REF MSG | run"; exit 2; }

exec 9>"$S/land.lock"; flock 9
[ -s "$Q" ] || { echo "EMPTY"; exit 0; }
BATCH=$(cat "$Q"); : > "$Q"

if [ ! -d .jj ]; then
  jj git init --colocate >/dev/null 2>&1 || { echo "JJ INIT FAILED"; exit 1; }
  jj bookmark track rewrite@origin >/dev/null 2>&1
fi

change_of() { jj log --ignore-working-copy --no-graph -r "$1" -T 'change_id.short(12)' 2>/dev/null; }

# checks REV: run every check on REV checked out in @; prints the failing stage, returns nonzero on red.
checks() {
  ./x next check > $L/check.log 2>&1 || { echo "CHECK RED"; grep -A3 '^error' $L/check.log | head -12; return 1; }
  ./x next lint > $L/lint.log 2>&1 || { echo "LINT RED"; tail -5 $L/lint.log; return 1; }
  ./x next fmt > $L/fmt.log 2>&1 || { echo "FMT RED"; tail -5 $L/fmt.log; return 1; }
  CHARMI_NO_CACHE=1 ./x next test > $L/test.log 2>&1 || { echo "TEST RED"; grep -E 'FAILED|expect failed|error' $L/test.log | head -6; return 1; }
  ./x preflight > $L/pre.log 2>&1 || { echo "PREFLIGHT RED"; tail -5 $L/pre.log; return 1; }
}

# merge_lanes BASE LINES...: merge each lane onto the previous merge; sets TIP and MERGED (the lanes taken).
merge_lanes() {
  local prev=$1; shift
  MERGED=()
  CREATED=()
  for line in "$@"; do
    local ref=${line%%$'\t'*} msg=${line#*$'\t'}
    if [ -z "$(change_of "$ref")" ]; then echo "UNKNOWN $ref"; continue; fi
    if [ -n "$(jj log --ignore-working-copy --no-graph -r "($ref) & ::($prev)" -T '"x"')" ]; then
      echo "ALREADY $ref"; continue
    fi
    jj new --quiet "$prev" "$ref" -m "$msg" 2>/dev/null || { echo "MERGE FAILED $ref"; continue; }
    local c; c=$(change_of @)
    if [ -n "$(jj log --no-graph -r @ -T 'if(conflict, "C")')" ]; then
      echo "CONFLICT $ref: $(jj resolve --list 2>/dev/null | awk '{print $1}' | tr '\n' ' ')"
      jj new --quiet "$prev" && jj abandon --quiet "$c"
      continue
    fi
    prev=$c; MERGED+=("$line"); CREATED+=("$c")
  done
  TIP=$prev
}

# drop_created: move @ back to the trunk and abandon the merges this run made (never a lane's own commits).
drop_created() {
  jj new --quiet 'rewrite@origin'
  [ ${#CREATED[@]} -eq 0 ] || jj abandon --quiet "${CREATED[@]}"
}

push_tip() {
  jj new --quiet "$TIP" >/dev/null   # leave @ an empty child so the pushed merges stay untouched
  jj bookmark set --quiet rewrite -r "$TIP" || { echo "BOOKMARK FAILED"; return 1; }
  jj git push -b rewrite >/dev/null 2>&1 || { echo "PUSH FAILED"; return 1; }
  echo "PUSHED $(jj log --ignore-working-copy --no-graph -r "$TIP" -T 'commit_id.short(9)') $(grep -h 'test result' $L/test.log | tail -1)"
}

jj git fetch >/dev/null 2>&1
mapfile -t LINES <<< "$BATCH"
merge_lanes 'rewrite@origin' "${LINES[@]}"
[ ${#MERGED[@]} -gt 0 ] || { jj new --quiet 'rewrite@origin'; exit 1; }
jj edit --quiet "$TIP"
if checks; then
  for m in "${MERGED[@]}"; do echo "LANDED ${m%%$'\t'*}"; done
  push_tip; exit $?
fi
drop_created
[ ${#MERGED[@]} -gt 1 ] || { echo "RED ${MERGED[0]%%$'\t'*}"; exit 1; }

echo "BATCH RED: landing one at a time"
for m in "${MERGED[@]}"; do
  jj git fetch >/dev/null 2>&1
  merge_lanes 'rewrite@origin' "$m"
  [ ${#MERGED[@]} -gt 0 ] || continue
  jj edit --quiet "$TIP"
  if checks; then echo "LANDED ${m%%$'\t'*}"; push_tip; else echo "RED ${m%%$'\t'*}"; drop_created; fi
done
