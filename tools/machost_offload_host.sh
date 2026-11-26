#!/bin/bash
# tools/machost_offload_host.sh -- the remote half of `./x remote` (tools/xcli/remote.py sends it with
# `ssh machost bash -s LANE TIMEOUT_S CAP_GB ARGS...`; never run on the Linux host).
#
# Runs `./x ARGS...` in ~/charmi-ci/offload/LANE (rsynced there by the caller).  Shares the macOS toolchain with
# tools/ci_remote_host.sh (~/.config/charmi/ci-remote.env).  A new lane directory starts from an APFS clone (no extra
# disk) of ~/charmi-ci/wt/build, so it does not rebuild charmc from the seed.  Before each run the lane directories
# are evicted least-recently-used until they total under CAP_GB, skipping any whose run is live (`.running`); only
# ~/charmi-ci/offload/* is ever removed.
# Builds the lane's charmc first (the wasm route, cached host-wide by the tree's hash; a seed whose own commit cannot
# be built for darwin falls back to this tree in bootstrap/wasm_bootstrap.sh); a failed build is
# `offload: REFUSED ...`.  Prints `offload: started` once the lane is ready (no such line = the caller falls back to
# running locally), then `offload: exit N` after the command.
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
# .running holds the pid of the lane's run while it lasts: another lane's eviction never removes a lane in use
echo $$ > "$O/$lane/.running"
trap 'rm -f "$O/$lane/.running"' EXIT
busy() { [ -f "$1/.running" ] && kill -0 "$(cat "$1/.running" 2> /dev/null)" 2> /dev/null; }
# LRU eviction: oldest .last-used first, never this lane nor one running
while [ "$(du -sk "$O" | awk '{print $1}')" -gt $((cap_gb * 1048576)) ]; do
    victim=""
    for f in $(ls -tr "$O"/*/.last-used 2> /dev/null); do
        dir=${f%/.last-used}
        if [ "$dir" != "$O/$lane" ] && ! busy "$dir"; then victim=$dir; break; fi
    done
    [ -n "$victim" ] || break
    echo "offload: evicting $victim"
    rm -rf "$victim"
done
cd "$O/$lane" || { echo "offload: REFUSED no lane directory"; exit 3; }
# Linux caps every build with systemd-run (CLAUDE.md); macOS runs the builds unscoped.
command -v systemd-run > /dev/null || export CHARMI_BOOTSTRAP_SCOPE=
echo "offload: building charmc"
if ! timeout "$tmo" uv run -q python tests/charmc/wasm_build.py > .offload-build.log 2>&1 < /dev/null; then
    grep -v '^ *$' .offload-build.log | tail -15 | sed 's/^/offload-build: /'
    echo "offload: REFUSED the charmc build failed on $(hostname -s): $(grep -v '^ *$' .offload-build.log | tail -1)"
    exit 3
fi
echo "offload: started"
export CHARMI_OFFLOAD=0  # the run here is the offloaded one
timeout "$tmo" ./x "$@" < /dev/null
rc=$?
touch "$O/$lane/.last-used"
echo "offload: exit $rc"
exit 0  # the EXIT trap removes .running
}
main "$@"
