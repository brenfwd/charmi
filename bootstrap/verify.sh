#!/bin/sh
# bootstrap/verify.sh -- the self-hosting bootstrap (spec 8.6 steps 3-5;
# phase 8z, docs/checklists/phase8z-bootstrap.md):
#
#   stage 1: HEAD's charmc (the wasm route)   -> charmc1 (tests/charmc/wasm_build.py, D-1951)
#   stage 2: charmc1 builds charmc            -> OUT/stage2/charmc (+ charmc.ll)
#   stage 3: charmc2 builds charmc            -> OUT/stage3/charmc (+ charmc.ll)
#
# and exits 0 only when stage 2 and stage 3 are byte-identical (the binaries and their unoptimized IR).
#
# Usage: bootstrap/verify.sh [--level O0|O2|Os] [-g] [--keep] [--out DIR] [--stage1 PATH] [--stage2-only]
#   --level   the level of stages 2 and 3 (default O2, the release build);
#             stage 1 is 8b's cached build (normally -O0), whose level does
#             not matter: a deterministic charmc's output cannot depend on it.
#   -g        build stages 2 and 3 with debug info.
#   --keep    accepted for the checklist's interface; the stage directories
#             are always kept (they are the evidence).
#   --out     the output directory (default build/bootstrap).
#   --stage1  start from this charmc instead of building stage 1.
#   --stage2-only  build stage 2 and stop (exit 0 when it built): `./ci.sh
#             --bootstrap --affected` then compares it with stage 1, the
#             wasm route's HEAD charmc, which implies stage 3 (D-1479).
#
# Every stage runs as ${CHARMI_BOOTSTRAP_SCOPE-systemd-run --user --scope -q
# -p MemoryMax=8G -p MemorySwapMax=2G -p OOMPolicy=continue -p CPUWeight=${CHARMI_CPU_WEIGHT:-100} -p IOWeight=${CHARMI_IO_WEIGHT:-100} --} timeout T ...
# (CLAUDE.md; an empty CHARMI_BOOTSTRAP_SCOPE runs without a scope, for the
# unit test).  Stages 2 and 3 run in a scrubbed environment (`env -i` with
# PATH, HOME, TMPDIR, LC_ALL=C, TZ=UTC).  Wall seconds and peak RSS of each
# stage go to OUT/report.txt.  A stage that ends without its result was
# killed (memory, timeout): it is reported as a crash, never waited on;
# see ~/.local/state/charmi-rss-guard.log.
cd "$(dirname "$0")/.." || exit 2
ROOT=$(pwd)

level=O2
debug=""
keep=""
out=build/bootstrap
stage1=""
stage2_only=""
while [ $# -gt 0 ]; do
    case "$1" in
    --level)
        shift
        case "${1:-}" in O0|O2|Os) level=$1 ;; *) echo "bootstrap: --level takes O0, O2 or Os" >&2; exit 2 ;; esac
        ;;
    --level=*)
        level=${1#--level=}
        case "$level" in O0|O2|Os) ;; *) echo "bootstrap: --level takes O0, O2 or Os" >&2; exit 2 ;; esac
        ;;
    -g) debug=-g ;;
    --keep) keep=1 ;;
    --out) shift; out=${1:-}; [ -n "$out" ] || { echo "bootstrap: --out needs a directory" >&2; exit 2; } ;;
    --out=*) out=${1#--out=} ;;
    --stage1) shift; stage1=${1:-}; [ -n "$stage1" ] || { echo "bootstrap: --stage1 needs a path" >&2; exit 2; } ;;
    --stage1=*) stage1=${1#--stage1=} ;;
    --stage2-only) stage2_only=1 ;;
    -h|--help) sed -n '2,33p' "$0"; exit 0 ;;
    *) echo "bootstrap: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done

scope=${CHARMI_BOOTSTRAP_SCOPE-systemd-run --user --scope -q -p MemoryMax=8G -p MemorySwapMax=2G -p OOMPolicy=continue -p CPUWeight=${CHARMI_CPU_WEIGHT:-100} -p IOWeight=${CHARMI_IO_WEIGHT:-100} --}
# no systemd (macOS): no scope unless CHARMI_BOOTSTRAP_SCOPE names one
if [ -z "${CHARMI_BOOTSTRAP_SCOPE+set}" ] && ! command -v systemd-run >/dev/null 2>&1; then scope=""; fi
# systemd-run with no user bus (containers, ssh without a session, cron): as ./x does, warn and run uncapped
if [ -z "${CHARMI_BOOTSTRAP_SCOPE+set}" ] && [ -n "$scope" ] && ! $scope true >/dev/null 2>&1; then
    echo "warning: systemd-run cannot start a user scope (no user bus?); running WITHOUT the 8G memory cap" >&2
    scope=""
fi
# GNU time (`-f %M`, KiB) or BSD time (macOS: `-l`, bytes) for the peak RSS
timekind=""
if [ -x /usr/bin/time ]; then
    if /usr/bin/time -f '%M' -o /dev/null true >/dev/null 2>&1; then
        timekind=gnu
    elif /usr/bin/time -l -o /dev/null true >/dev/null 2>&1; then
        timekind=bsd
    fi
fi
mkdir -p "$out" || exit 2
out=$(cd "$out" && pwd)
report=$out/report.txt
: > "$report"
tmp=${TMPDIR:-/tmp}
mkdir -p "$tmp"

# run NAME TIMEOUT CMD...: one stage in the scope, timed; its wall seconds
# and peak RSS (GNU time when present) go to the report.
run() {
    name=$1; limit=$2; shift 2
    t0=$(date +%s)
    timef=$out/$name.time
    rm -f "$timef"
    if [ "$timekind" = gnu ]; then
        # shellcheck disable=SC2086
        $scope /usr/bin/time -f '%M' -o "$timef" timeout "$limit" "$@"
    elif [ "$timekind" = bsd ]; then
        # (through `sh -c`: BSD time cannot re-raise a SIGKILL it sees and would exit 1)
        # shellcheck disable=SC2086
        $scope /usr/bin/time -l -o "$timef.l" sh -c '"$@"; exit $?' sh timeout "$limit" "$@"
        rc=$?
        [ ! -s "$timef.l" ] || awk '/maximum resident set size/ { print int($1 / 1024) }' "$timef.l" > "$timef"
        rm -f "$timef.l"
        (exit $rc)
    else
        # shellcheck disable=SC2086
        $scope timeout "$limit" "$@"
    fi
    rc=$?
    secs=$(($(date +%s) - t0))
    rss=$(tail -1 "$timef" 2>/dev/null)
    case "$rss" in ''|*[!0-9]*) rss="?" ;; *) rss="$((rss / 1024)) MB" ;; esac
    if [ "$rc" -eq 0 ] && [ -n "$timekind" ] && [ ! -s "$timef" ]; then
        rc=137  # no summary from time: killed before it could write one
    fi
    if [ "$rc" -ne 0 ]; then
        what="exit $rc"
        if [ "$rc" -eq 124 ]; then what="timed out after $limit s"; fi
        if [ "$rc" -ge 128 ]; then what="killed by signal $((rc - 128)) (a crash or the memory cap; see ~/.local/state/charmi-rss-guard.log)"; fi
        echo "$name: FAIL ($what) wall ${secs} s, peak RSS $rss" | tee -a "$report"
        return 1
    fi
    echo "$name: ok, wall ${secs} s, peak RSS $rss" | tee -a "$report"
    return 0
}

# Stage 1: the cached charmc-build (tests/charmc/wasm_build.py: rebuilt only when
# the hash of charmc/, std/ or the wasm seed changed), with the caller's environment (uv).
if [ -z "$stage1" ]; then
    s1log=$out/stage1.log
    if ! (LC_ALL=C TZ=UTC; export LC_ALL TZ; run stage1 "$(awk -v s="${CHARMI_TIMEOUT_SCALE:-1}" 'BEGIN { if (s + 0 < 1) s = 1; print int(600 * s) }')" uv run python tests/charmc/wasm_build.py) > "$s1log" 2>&1; then
        cat "$s1log" >&2
        exit 1
    fi
    cat "$s1log"
    stage1=$(sed -n 's/^\(wasm\|chain\): HEAD charmc //p' "$s1log" | tail -1)
    [ -n "$stage1" ] || { echo "bootstrap: stage 1 printed no charmc path" >&2; exit 1; }
fi
[ -x "$stage1" ] || { echo "bootstrap: stage 1 compiler $stage1 is not executable" >&2; exit 2; }
echo "stage1: $stage1" >> "$report"

# The LLVM link words (host paths; 8w, D-473), the C compiler, the timeouts.
# (CHARMI_BOOTSTRAP_LINK, when set, replaces the words: the unit test's fake compiler needs none.)
if [ -n "${CHARMI_BOOTSTRAP_LINK+x}" ]; then
    link=$CHARMI_BOOTSTRAP_LINK
else
    link=$(uv run python tools/llvm_config.py --link static) || { echo "bootstrap: no LLVM to link" >&2; exit 2; }
fi
cc_path=${CC:-}
if [ -z "$cc_path" ]; then
    if command -v clang > /dev/null 2>&1; then cc_path=clang; else cc_path=cc; fi
fi
echo "CC: $cc_path ($($cc_path --version 2>/dev/null | head -1))" >> "$report"
# The static LLVM both stages link (the same words for stage 2 and stage 3, D-1365).
if [ -z "${CHARMI_BOOTSTRAP_LINK+x}" ]; then
    echo "LLVM: $(uv run python tools/llvm_config.py --version 2>/dev/null)" >> "$report"
fi
case $level in O0) limit=${CHARMI_BOOTSTRAP_TIMEOUT:-1800} ;; *) limit=${CHARMI_BOOTSTRAP_TIMEOUT:-3600} ;; esac
# a hang guard: CHARMI_TIMEOUT_SCALE (D-1478) scales the default
[ -n "${CHARMI_BOOTSTRAP_TIMEOUT:-}" ] || limit=$(awk -v s="${CHARMI_TIMEOUT_SCALE:-1}" -v n="$limit" 'BEGIN { if (s + 0 < 1) s = 1; print int(n * s) }')

# -g: the checkout's path is mapped away, so that a moved checkout gives the
# same debug info (D-1364; charmc's --debug-prefix-map, longest prefix wins).
maps=""
if [ -n "$debug" ]; then
    maps="--debug-prefix-map=$ROOT/std=<std> --debug-prefix-map=$ROOT=."
fi

# stage N PREV: PREV builds charmc into OUT/stageN in a scrubbed environment,
# without the build cache (CHARMI_NO_CACHE=1, D-2000): when stage 2 equals the
# compiler that built it, stage 3 would otherwise be a hit of stage 2's entry,
# and the comparison would not show a compile that is not deterministic.
stage() {
    n=$1; prev=$2
    d=$out/stage$n
    rm -rf "$d"
    mkdir -p "$d" || return 2
    # shellcheck disable=SC2086
    (cd "$ROOT/charmc" && run "stage$n" "$limit" env -i PATH="$PATH" HOME="$HOME" TMPDIR="$tmp" CC="$cc_path" LC_ALL=C TZ=UTC CHARMI_NO_CACHE=1 \
        "$prev" build src/main.charmi "-$level" $debug $maps --emit-llvm="$d/charmc.ll" -o "$d/charmc" $link) \
        > "$d/build.log" 2>&1
    rc=$?
    cat "$d/build.log"
    return $rc
}

stage 2 "$stage1" || exit 1
if [ -n "$stage2_only" ]; then
    echo "bootstrap: stage 2 built (--stage2-only: no stage 3)" | tee -a "$report"
    exit 0
fi
stage 3 "$out/stage2/charmc" || exit 1

# No .note.gnu.build-id (charmc/charmi.toml link_args, D-1363).
if command -v readelf > /dev/null 2>&1 && readelf -n "$out/stage3/charmc" 2>/dev/null | grep -q "GNU_BUILD_ID"; then
    echo "bootstrap: WARN: stage 3 carries a .note.gnu.build-id" | tee -a "$report"
fi
# The binaries and the unoptimized IR (--emit-llvm): at -O2 LLVM could hide a difference in what charmc generated
# behind identical optimized code (D-1872).
if cmp "$out/stage2/charmc" "$out/stage3/charmc" > "$out/cmp.txt" 2>&1 &&
        cmp "$out/stage2/charmc.ll" "$out/stage3/charmc.ll" >> "$out/cmp.txt" 2>&1; then
    echo "bootstrap: PASS (stage 2 == stage 3, -$level${debug:+ -g})" | tee -a "$report"
    exit 0
fi
echo "bootstrap: FAIL: stage 2 and stage 3 differ: $(cat "$out/cmp.txt")" | tee -a "$report"
python3 -I tools/bootstrap_diff.py "$out/stage2" "$out/stage3" | head -80 | tee -a "$report"
exit 1
