#!/bin/sh
# The soak test (spec 11 Phase 6.1 item 8; decisions D-422), run by hand:
# the server and 50 bots for an hour, both built at -O2 with --leak-check.
#
#   examples/minecraft/scripts/soak.sh            # 50 bots, 3600 s
#   SOAK_BOTS=10 SOAK_SECONDS=120 examples/minecraft/scripts/soak.sh
#
# The server's stdin is a FIFO this script holds open (its end would stop
# the server).  Every minute it logs the server's RSS, open descriptors,
# its `status` line and the tick overruns logged so far; at the end it
# sends `stop` and checks: the bots and the server exit 0, nothing on
# either's stderr (no leak line), equal connection counters.  The log is
# in $OUT (default: a new directory under /tmp).
#
# Under the repository's memory rule run it inside a capped scope:
#   systemd-run --user --scope -q -p MemoryMax=8G -p MemorySwapMax=2G -- examples/minecraft/scripts/soak.sh
set -eu

BOTS=${SOAK_BOTS:-50}
SECONDS_TOTAL=${SOAK_SECONDS:-3600}
PORT=${SOAK_PORT:-25599}
HERE=$(cd "$(dirname "$0")/.." && pwd)
OUT=${OUT:-$(mktemp -d /tmp/charmi-mc-soak-XXXXXX)}
mkdir -p "$OUT"
cd "$HERE"

echo "soak: $BOTS bots for $SECONDS_TOTAL s on port $PORT; log in $OUT"
${CHARMC:-charmc} build -O2 --leak-check -o "$OUT/minecraft"
(cd bot && ${CHARMC:-charmc} build -O2 --leak-check -o "$OUT/bot")

mkfifo "$OUT/console"
"$OUT/minecraft" --port "$PORT" --world "$OUT/world" --max-players $((BOTS + 10)) < "$OUT/console" > "$OUT/server.out" 2> "$OUT/server.err" &
server=$!
exec 3> "$OUT/console"  # hold the FIFO open
sleep 1
start=$(date +%s)
timeout $((SECONDS_TOTAL + 120)) "$OUT/bot" --port "$PORT" --bots "$BOTS" --seconds "$SECONDS_TOTAL" \
    > "$OUT/bots.out" 2> "$OUT/bots.err" &
bots=$!

minute=0
while kill -0 "$bots" 2>/dev/null; do
    sleep 60
    minute=$((minute + 1))
    rss=$(awk '/^VmRSS:/ { print $2 }' "/proc/$server/status" 2>/dev/null || echo "?")
    fds=$(ls "/proc/$server/fd" 2>/dev/null | wc -l)
    echo status >&3
    sleep 1
    st=$(grep '^status: ' "$OUT/server.out" | tail -1)
    over=$(grep -c '^tick: .* behind' "$OUT/server.out" || true)
    echo "minute $minute: RSS ${rss} kB, fds $fds, overrun logs $over, $st" | tee -a "$OUT/soak.log"
done
set +e
wait "$bots"
bots_rc=$?
echo stop >&3
exec 3>&-
wait "$server"
server_rc=$?
set -e
elapsed=$(($(date +%s) - start))

fail=0
[ "$bots_rc" -eq 0 ] || { echo "soak: the bots exited $bots_rc"; fail=1; }
[ "$server_rc" -eq 0 ] || { echo "soak: the server exited $server_rc"; fail=1; }
[ ! -s "$OUT/bots.err" ] || { echo "soak: the bots wrote to stderr:"; cat "$OUT/bots.err"; fail=1; }
[ ! -s "$OUT/server.err" ] || { echo "soak: the server wrote to stderr:"; cat "$OUT/server.err"; fail=1; }
last=$(tail -1 "$OUT/server.out")
opened=$(echo "$last" | sed -n 's/^connections: opened \([0-9]*\), disconnected \([0-9]*\)$/\1/p')
closed=$(echo "$last" | sed -n 's/^connections: opened \([0-9]*\), disconnected \([0-9]*\)$/\2/p')
if [ -z "$opened" ] || [ "$opened" != "$closed" ]; then
    echo "soak: bad connection counters: $last"
    fail=1
fi
grep '^ticks: \|^world: chunks' "$OUT/server.out" | tee -a "$OUT/soak.log"
tail -1 "$OUT/bots.out" | tee -a "$OUT/soak.log"
echo "soak: $elapsed s, $(grep -c 'lost connection: too slow' "$OUT/server.out" || true) too-slow kicks" | tee -a "$OUT/soak.log"
if [ "$fail" -eq 0 ]; then echo "soak: OK"; else echo "soak: FAILED"; fi
exit "$fail"
