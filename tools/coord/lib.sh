# Shared shell helpers for tools/coord/*.sh and ./x (POSIX sh; source with `. "$S/lib.sh"`).
# no -e: sourced; the sourcing script owns the shell options

# charmi_scope [nested]: set SCOPE to the command prefix that runs a command inside charmi.slice (MemoryMax=8G, see
# CLAUDE.md), or to "" when no wrapper is wanted or possible.  The prefix is empty off Linux, without systemd-run,
# when already inside charmi.slice (unless `nested`: a second scope with its own cap), and, with a warning, when
# systemd-run exists but cannot start a scope (no user bus: ssh without a session, containers, cron).
# CHARMI_CGROUP_FILE overrides /proc/self/cgroup (tests).
charmi_scope() {
    SCOPE=""
    [ "$(uname -s)" = "Linux" ] || return 0
    command -v systemd-run >/dev/null 2>&1 || return 0
    # CHARMI_MEMORY_MAX: a raised cap for one full-LTO link of charmc or clang (tools/xcli/scope.py MEMORY_MAX_CHOICES).
    _charmi_mem="${CHARMI_MEMORY_MAX:-8G}"
    case "$_charmi_mem" in 8G|10G|12G|14G) ;; *) echo "CHARMI_MEMORY_MAX=$_charmi_mem is not one of 8G 10G 12G 14G" >&2; return 1 ;; esac
    if [ "${1:-}" != nested ] && [ "$_charmi_mem" = 8G ] && grep -q '/charmi\.slice/' "${CHARMI_CGROUP_FILE:-/proc/self/cgroup}" 2>/dev/null; then
        return 0
    fi
    # CHARMI_CPU_WEIGHT / CHARMI_IO_WEIGHT: lane work defaults to 100 (tools/xcli/scope.py LANE_WEIGHT); the train's
    # runner asks for 10000, so lane builds do not slow the one gate everyone waits on.
    # OOMPolicy=continue: a process over the cap is killed alone (its test fails with 137); by default systemd then
    # stops the whole scope, and a gate ended as "VERIFY full=143" with no failing test (2026-11-15).
    _charmi_props="-p MemoryMax=$_charmi_mem -p MemorySwapMax=2G -p OOMPolicy=continue -p CPUWeight=${CHARMI_CPU_WEIGHT:-100} -p IOWeight=${CHARMI_IO_WEIGHT:-100}"
    # shellcheck disable=SC2086
    if systemd-run --user --scope -q --slice=charmi.slice $_charmi_props -- true >/dev/null 2>&1; then
        SCOPE="systemd-run --user --scope -q --slice=charmi.slice $_charmi_props --"
    else
        echo "warning: systemd-run cannot start a user scope (no user bus?); running WITHOUT the $_charmi_mem memory cap" >&2
    fi
}

# ci_paths BASE HEAD: the paths changed between BASE and HEAD that some CI stage can read, by tools/affected.py's
# mapping (docs/spec/index.md is read by tests, docs/notes.md is not).  Run in the worktree.  When affected.py is missing
# or too old to know --ci-paths, every changed path counts: never skip CI by mistake.
ci_paths() {
    if [ -f tools/affected.py ] && _ci=$(python3 -I tools/affected.py --ci-paths --base "$1" --head "$2" 2>/dev/null); then
        [ -z "$_ci" ] || printf '%s\n' "$_ci"
    else
        git diff --name-only "$1" "$2"
    fi
}
