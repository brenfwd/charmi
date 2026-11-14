#!/bin/sh
# ./x -- Ergonomic, memory-safe developer & swarm CLI for Charmi (D-2480).
#
# Automatically prepends user tool directories (~/.local/bin, ~/.bun/bin, ~/.cargo/bin)
# to PATH and enters the Linux `charmi.slice` 8G cgroup scope idempotently (never nesting;
# clean no-op on macOS / non-systemd hosts).
set -e

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$ROOT/tools/coord/lib.sh"
PATH="$HOME/.local/bin:$HOME/.bun/bin:$HOME/.cargo/bin:$PATH"
export PATH

usage() {
    cat <<'EOF'
Usage: ./x <command> [args...]

Inner loop (auto-capped in charmi.slice on Linux):
  ./x check [args...]          Fast type-check of charmc/src/main.charmi (~8s, no link)
  ./x dev [prev_charmc]        Build -O0 build/dev/charmc under charmc-slot + lld (~90s)
  ./x fmt [--check] [paths...] Format Charmi trees (or check formatting with --check)
  ./x test [targets...]        Run targeted unittest modules, run_tests.py (-k ...), or quick tier
  ./x preflight [args...]      10s fail-fast check: scratch/*, fmt --check, and $STAGE1 check
  ./x regen [--spec-only]      Regenerate dump goldens, VS Code spec snapshots, and decisions
  ./x run [--] <cmd...>        Run any command inside PATH + idempotent charmi.slice 8G scope

Bootstrap, landing & coordination:
  ./x seed-step [-m MSG]       Refresh bootstrap/charmc.wasm.{gz,txt} + warm stage 1 on Phase A
  ./x rebase [target_ref]      Rebase onto origin/master auto-resolving goldens/logs/manifests
  ./x gate [smoke|full|co]     Run pre-merge gate (two 8G scopes: affected CI + bootstrap)
  ./x land [auto|smoke|full]   Gate and push to origin/master with optimistic rebase retry
  ./x queue [lanes...]         Merge, gate, and auto-bisect a 1-4 lane micro-batch
  ./x clean-wave [lanes...]    Archive STATE.md and prune merged remote branches & worktrees
  ./x decision <new|assign>    Manage conflict-free notes in docs/decisions/unassigned/
  ./x doctor [--clean-tmp]     Check required/optional toolchain, lld/wasmtime, slice & /tmp

Small-output navigation for agents (.agents/skills/charmi-nav):
  ./x map [DIR] [-k PAT]       Files of DIR (default charmc/src): line counts and header summaries
  ./x outline FILE [-k PAT]    Declarations (or Markdown headings) of a file with line ranges
  ./x sym NAME [paths...]      Where NAME is defined; prints the body when there is one definition
  ./x sig NAME [paths...]      Signature, kind and doc comment of NAME's definitions, from the language server
  ./x hover FILE:LINE[:WORD]   Types and signatures of the names on a line (locals, fields, calls)
  ./x def FILE:LINE[:WORD]     The same, and where each name is defined (methods and Self resolved)
  ./x uses NAME [paths...]     Every use of NAME, each with the declaration it is in
  ./x todo [CHECKLIST]         Open items of a checklist (11c, phase12a, a path); no argument: all with open items
  ./x st                       One screen of lane state: branch, commits, dirty files, compiler, last gate
  ./x try [run|check|test] [FILE]  Compile and run a small program (FILE or stdin), time-limited, output capped
  ./x d D-1479 [...] | -k PAT  Print decisions by number, or search decision titles
  ./x doc NAME [heading...]    One section of docs/NAME.md (spec, internals, std, ...); no heading lists them
  ./x grep [-i] [-F] [-w] [-l|-c] REGEX [paths...]  Regex search grouped by file, each hit with its declaration, capped at ~60 hits; -l/-c (exclusive) list files, most hits first
  ./x changed [BASE]           Files changed since BASE (default: merge-base with origin/master): +/- and declarations
  ./x q [-t SECS] <cmd...>     Run an ./x subcommand (or `-- command`) with output in build/q/*.log;
                               print only exit status, failure lines and the tail
  ./x why [LANE|LOGDIR]        Why a gate failed: verdict, failed stages, distinct failure lines
EOF
}

cmd=${1:-help}
[ $# -gt 0 ] && shift

case "$cmd" in
    help|-h|--help)
        usage
        exit 0
        ;;
esac

# Enter charmi.slice idempotently for single-scope compile/test subcommands on Linux.
# (`gate`, `land`, and `queue` spawn two parallel 8G scopes via tools/coord/gate.sh, so they are not wrapped in one outer 8G scope.)
enter_slice_if_needed() {
    if [ "${CHARMI_X_NO_SLICE:-}" = "1" ]; then
        return 0
    fi
    charmi_scope
    if [ -n "$SCOPE" ]; then
        # shellcheck disable=SC2086
        exec $SCOPE "$ROOT/x" "$cmd" "$@"
    fi
}

# Find the fastest already-built charmc binary for check/fmt without triggering a full -O2 HEAD build unless nothing exists.
find_fast_charmc() {
    if [ -n "${CHARMC:-}" ] && [ -x "$CHARMC" ]; then
        echo "$CHARMC"
        return 0
    fi
    if [ -x "$ROOT/build/dev/charmc" ]; then
        echo "$ROOT/build/dev/charmc"
        return 0
    fi
    cand=$(python3 -I "$ROOT/tests/compiler.py" 2>/dev/null || true)
    if [ -n "$cand" ] && [ -x "$cand" ]; then
        echo "$cand"
        return 0
    fi
    cand=$(ls -t "${CHARMI_WASM_HEAD:-$HOME/.cache/charmi-chain/wasm-head}"/*/charmc \
                 "$HOME/.cache/charmi-ci/charmc-O2/latest/charmc" \
                 "${CHARMI_WASM_STAGE1_CACHE:-$HOME/.cache/charmi-chain/wasm-stage1}"/*/charmc 2>/dev/null | head -1 || true)
    if [ -n "$cand" ] && [ -x "$cand" ]; then
        echo "$cand"
        return 0
    fi
    (cd "$ROOT" && "$ROOT/tools/coord/charmc-slot" uv run python tests/charmc/wasm_build.py >&2)
    python3 -I "$ROOT/tests/compiler.py"
}

# Find the compiler to run tests against (`build/dev/charmc` if built, else `tests/compiler.py`, bootstrapping if absent).
ensure_test_charmc() {
    if [ -n "${CHARMC:-}" ] && [ -x "$CHARMC" ]; then
        return 0
    fi
    if [ "${CHARMI_USE_WASM_HEAD:-}" != "1" ] && [ -x "$ROOT/build/dev/charmc" ]; then
        CHARMC="$ROOT/build/dev/charmc"
        export CHARMC
        stale=$(find "$ROOT/charmc/src" -name '*.charmi' -newer "$CHARMC" 2>/dev/null | head -1)
        if [ -n "$stale" ]; then
            echo "x: warning: build/dev/charmc is older than charmc/src (e.g. ${stale#"$ROOT"/}); tests run the OLD compiler: ./x dev" >&2
        fi
        return 0
    fi
    cand=$(python3 -I "$ROOT/tests/compiler.py" 2>/dev/null || true)
    if [ -z "$cand" ] || [ ! -x "$cand" ]; then
        (cd "$ROOT" && "$ROOT/tools/coord/charmc-slot" uv run python tests/charmc/wasm_build.py)
        cand=$(python3 -I "$ROOT/tests/compiler.py")
    fi
    CHARMC="$cand"
    export CHARMC
}

# `test_foo` -> `tests.unit.test_foo` (the one tests/*/test_foo.py); an error on none or several.
resolve_test_module() {
    found=""
    count=0
    for f in "$ROOT"/tests/*/"$1".py; do
        [ -f "$f" ] || continue
        found="$found $(basename "$(dirname "$f")")"
        count=$((count + 1))
    done
    if [ "$count" -eq 1 ]; then
        echo "tests.${found# }.$1"
        return 0
    fi
    if [ "$count" -eq 0 ]; then
        echo "x test: no module tests/*/$1.py (a corpus filter is -k PATTERN)" >&2
    else
        echo "x test: $1 is ambiguous; name one of:$(for d in $found; do printf ' tests.%s.%s' "$d" "$1"; done)" >&2
    fi
    return 1
}

case "$cmd" in
    sig|hover|def)
        enter_slice_if_needed "$@"
        exec python3 -I "$ROOT/.agents/skills/charmi-nav/scripts/lspq.py" "$cmd" "$@"
        ;;
    map|outline|sym|uses|d|doc|todo|st|try|q|why|grep|changed)
        exec python3 -I "$ROOT/.agents/skills/charmi-nav/scripts/ctx.py" "$cmd" "$@"
        ;;
    doctor)
        exec python3 -I "$ROOT/tools/doctor.py" "$@"
        ;;
    decision|decisions)
        exec python3 -I "$ROOT/tools/coord/decisions.py" --root "$ROOT" "$@"
        ;;
    rebase)
        cd "$ROOT"
        exec sh "$ROOT/tools/coord/rebase_auto.sh" "$@"
        ;;
    clean-wave)
        exec python3 -I "$ROOT/tools/coord/clean_wave.py" --root "$ROOT" "$@"
        ;;
    gate)
        cd "$ROOT"
        exec sh "$ROOT/tools/coord/gate.sh" "$@"
        ;;
    land|gatepush)
        cd "$ROOT"
        exec sh "$ROOT/tools/coord/gatepush.sh" "$@"
        ;;
    queue)
        cd "$ROOT"
        exec python3 -I "$ROOT/tools/coord/merge_queue.py" --root "$ROOT" "$@"
        ;;
    preflight)
        enter_slice_if_needed "$@"
        cd "$ROOT"
        exec python3 -I "$ROOT/tools/preflight.py" "$@"
        ;;
    dev|devbuild)
        enter_slice_if_needed "$@"
        cd "$ROOT"
        exec sh "$ROOT/tools/coord/devbuild.sh" "$@"
        ;;
    regen)
        enter_slice_if_needed "$@"
        cd "$ROOT"
        exec sh "$ROOT/tools/coord/regen.sh" "$@"
        ;;
    seed-step)
        enter_slice_if_needed "$@"
        cd "$ROOT"
        exec python3 -I "$ROOT/tools/coord/seed_step.py" --root "$ROOT" "$@"
        ;;
    check)
        enter_slice_if_needed "$@"
        cc=$(find_fast_charmc)
        if [ $# -eq 0 ]; then
            cd "$ROOT/charmc"
            exec "$cc" check src/main.charmi --stdlib "$ROOT/std"
        fi
        has_charmi_file=""
        for a in "$@"; do
            case "$a" in *.charmi) has_charmi_file=1 ;; esac
        done
        if [ -n "$has_charmi_file" ]; then
            exec "$cc" check "$@"
        fi
        cd "$ROOT/charmc"
        exec "$cc" check src/main.charmi --stdlib "$ROOT/std" "$@"
        ;;
    fmt)
        enter_slice_if_needed "$@"
        cc=$(find_fast_charmc)
        cd "$ROOT"
        flags=""
        paths=""
        for a in "$@"; do
            case "$a" in
                -*) flags="$flags $a" ;;
                *) paths="$paths $a" ;;
            esac
        done
        if [ -z "$paths" ]; then
            paths="std examples tests/run tests/reject tests/test tests/fmt charmc"
        fi
        # shellcheck disable=SC2086
        exec "$cc" fmt $flags $paths
        ;;
    test)
        enter_slice_if_needed "$@"
        cd "$ROOT"
        if [ $# -eq 0 ]; then
            exec "$ROOT/ci.sh" --quick
        fi
        # If arguments name Python unittest modules/files (and no run_tests.py-only flags), run unittest directly.
        all_unittest=1
        mod_args=""
        want_value=0
        for a in "$@"; do
            if [ "$want_value" -eq 1 ]; then
                # The value of `-k PATTERN` (unittest's name filter): keep it with its flag.
                mod_args="$mod_args '$(printf '%s' "$a" | sed "s/'/'\\\\''/g")'"
                want_value=0
                continue
            fi
            case "$a" in
                -k)
                    mod_args="$mod_args $a"
                    want_value=1
                    ;;
                -v|--verbose|-f|--failfast|-b|--buffer)
                    mod_args="$mod_args $a"
                    ;;
                tests.*.py|tests/*/*.py)
                    m=$(printf '%s' "$a" | sed 's/\.py$//; s#/#.#g')
                    mod_args="$mod_args $m"
                    ;;
                tests.*)
                    mod_args="$mod_args $a"
                    ;;
                test_*)
                    name=${a%.py}
                    case "$name" in
                        */*|*.*) all_unittest=0; break ;;
                    esac
                    m=$(resolve_test_module "$name") || exit 2
                    mod_args="$mod_args $m"
                    ;;
                *)
                    all_unittest=0
                    break
                    ;;
            esac
        done
        # If `-k` was the only flag with a corpus filter like `./x test -k foo`, route to run_tests.py unless a `tests.*` module was also named.
        has_dotted_mod=0
        for a in $mod_args; do
            case "$a" in tests.*) has_dotted_mod=1 ;; esac
        done
        if [ "$all_unittest" -eq 1 ] && [ "$has_dotted_mod" -eq 1 ]; then
            if [ -n "${CHARMI_X_DRY_RUN:-}" ]; then echo "unittest$mod_args"; exit 0; fi
            ensure_test_charmc
            eval "exec uv run --group bindgen python -m unittest $mod_args"
        fi
        if [ -n "${CHARMI_X_DRY_RUN:-}" ]; then echo "run_tests $*"; exit 0; fi
        ensure_test_charmc
        exec uv run --group bindgen python tests/run_tests.py "$@"
        ;;
    run)
        if [ "${1:-}" = "--" ]; then
            shift
        fi
        if [ $# -eq 0 ]; then
            echo "usage: ./x run [--] <command...>" >&2
            exit 2
        fi
        enter_slice_if_needed -- "$@"
        exec "$@"
        ;;
    *)
        echo "x: unknown subcommand '$cmd' (run './x help' for usage)" >&2
        exit 2
        ;;
esac
