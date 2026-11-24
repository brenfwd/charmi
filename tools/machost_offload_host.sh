#!/bin/bash
# tools/machost_offload_host.sh -- the remote half of `./x remote` (tools/xcli/remote.py sends it with
# `ssh machost bash -s LANE TIMEOUT_S CAP_GB ARGS...`; never run on the Linux host).
#
# Runs `./x ARGS...` in ~/charmi-ci/offload/LANE (rsynced there by the caller).  Shares the macOS toolchain with
# tools/ci_remote_host.sh (~/.config/charmi/ci-remote.env).  A new lane directory starts from an APFS clone (no extra
# disk) of ~/charmi-ci/wt/build, so it does not rebuild charmc from the seed.  Before each run the lane directories
# are evicted least-recently-used until they total under CAP_GB; only ~/charmi-ci/offload/* is ever removed.
# Prints `offload: started` once the lane is ready (no such line = the caller falls back to running locally),
# then `offload: exit N` after the command.
set -u
main() {
D=$HOME/charmi-ci
O=$D/offload
[ -f "$HOME/.config/charmi/ci-remote.env" ] && . "$HOME/.config/charmi/ci-remote.env"
lane=${1:?LANE}; tmo=${2:?TIMEOUT_S}; cap_gb=${3:?CAP_GB}; shift 3
case $lane in *[!A-Za-z0-9._-]* | "" | .*) echo "offload: REFUSED bad lane name"; exit 3 ;; esac
for tool in timeout uv; do
    command -v "$tool" > /dev/null || { echo "offload: REFUSED no $tool on PATH"; exit 3; }
done
free_kb=$(df -k "$HOME" | awk 'NR==2 {print $4}')
[ "${free_kb:-0}" -gt 10485760 ] || { echo "offload: REFUSED under 10 GB free on machost"; exit 3; }
mkdir -p "$O/$lane" || exit 3
if [ ! -d "$O/$lane/build" ] && [ -d "$D/wt/build" ]; then
    cp -cR "$D/wt/build" "$O/$lane/build" 2> /dev/null || rm -rf "$O/$lane/build"
fi
touch "$O/$lane/.last-used"
# LRU eviction: oldest .last-used first, never this lane
while [ "$(du -sk "$O" | awk '{print $1}')" -gt $((cap_gb * 1048576)) ]; do
    victim=$(ls -tr "$O"/*/.last-used 2> /dev/null | sed 's|/\.last-used$||' | grep -v "^$O/$lane\$" | head -1)
    [ -n "$victim" ] || break
    echo "offload: evicting $victim"
    rm -rf "$victim"
done
echo "offload: started"
cd "$O/$lane" && timeout "$tmo" ./x "$@" < /dev/null
rc=$?
touch "$O/$lane/.last-used"
echo "offload: exit $rc"
exit 0
}
main "$@"
