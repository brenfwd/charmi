"""./x remote: run a lane's local test command on machost (M4 Pro macOS) when the Linux host is overloaded.

    ./x remote q test std.json tests.unit.test_x -k name

rsyncs the worktree to ~/charmi-ci/offload/<lane> on machost, runs `./x <command>` there (tools/machost_offload_host.sh)
and streams its output back, tagged `[machost darwin-arm64]`.  Opt-in; falls back to running the command here when
machost is unreachable, on battery under 20% (~/.local/bin/machost-health), short of disk, or cannot build charmc
(the host script's own build, or a build failure the command prints): a test failure is the result.  Only test
commands are allowed: the gate, queue and landing stay on Linux.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

from xcli.common import ROOT

TAG = "[machost darwin-arm64]"
HOST = "machost"
HEALTH = os.path.expanduser("~/.local/bin/machost-health")
MIN_BATTERY = 20
CAP_GB = 20
DEFAULT_TIMEOUT_S = 3600
TRY_MODES = ("run", "check", "test", "build")
ALLOWED = (("q", "test"), ("test",), ("try",))  # command prefixes that may run remotely
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=4"]
RSYNC_FILTERS = ["--filter=:- .gitignore", "--exclude=.git", "--exclude=/build", "--exclude=/.venv", "--exclude=/scratch",
                 "--exclude=__pycache__"]
HOST_SCRIPT = os.path.join(ROOT, "tools", "machost_offload_host.sh")
# A line of the remote command's output saying charmc itself could not be built there (tests/charmc/wasm_build.py,
# bootstrap/wasm_bootstrap.sh, ci.sh): the run says nothing about the lane, so it runs here instead.
BUILD_FAILED = re.compile(r"^(charmc-build: FAIL|wasm_bootstrap: .*failed|ci\.sh: FAIL: the wasm route)")


def lane_name(root: str) -> str:
    """The lane's remote directory name: its worktree directory without the `charmi-` prefix, made path-safe."""
    base = os.path.basename(os.path.realpath(root))
    base = base[len("charmi-"):] if base.startswith("charmi-") and len(base) > len("charmi-") else base
    return re.sub(r"[^A-Za-z0-9._-]", "-", base).lstrip(".") or "lane"


def remote_dir(lane: str) -> str:
    """The lane's directory on machost, relative to its home."""
    return f"charmi-ci/offload/{lane}"


def is_allowed(command: list[str]) -> bool:
    return any(tuple(command[:len(prefix)]) == prefix for prefix in ALLOWED)


def stage_try_stdin(command: list[str]) -> tuple[list[str], str | None]:
    """`try [MODE] [-]` reads its program from stdin, which does not reach machost: write it to a file in the lane
    directory (synced with it) and name that file. Returns (the command, the staged file or None)."""
    if command[:1] != ["try"]:
        return command, None
    rest = command[1:]
    at = 1 if rest[:1] and rest[0] in TRY_MODES else 0
    positional = rest[at] if at < len(rest) and not (rest[at].startswith("-") and rest[at] != "-") else None
    if positional not in (None, "-") or sys.stdin.isatty():
        return command, None
    path = os.path.join(ROOT, f"try-stdin-{os.getpid()}.charmi")
    with open(path, "w", encoding="utf-8") as f:
        f.write(sys.stdin.read())
    name = os.path.basename(path)
    tail = rest[at + 1:] if positional == "-" else rest[at:]
    return ["try", *rest[:at], name, *tail], path


def decide(health_line: str | None) -> tuple[bool, str]:
    """(use machost, why not): from the one line of `machost-health`."""
    if not health_line or "UNREACHABLE" in health_line:
        return False, "machost is unreachable"
    found = re.search(r"batt (\d+)%", health_line)
    if found is None:
        return False, "no battery reading from machost"
    if int(found.group(1)) < MIN_BATTERY:
        return False, f"machost battery {found.group(1)}% is under {MIN_BATTERY}%"
    return True, ""


def read_health() -> str | None:
    try:
        done = subprocess.run([HEALTH], capture_output=True, text=True, timeout=40, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() or None


def tracked_but_ignored(root: str) -> bytes:
    """NUL-separated paths git tracks although .gitignore matches them (charmc/testdata/irwriter/*.ll, which charmc
    embeds): the .gitignore filter of the main rsync drops them."""
    done = subprocess.run(["git", "ls-files", "-z", "-c", "-i", "--exclude-standard"], cwd=root, capture_output=True,
                          check=False)
    return done.stdout if done.returncode == 0 else b""


def sync(lane: str) -> bool:
    dest = f"{HOST}:{remote_dir(lane)}/"
    cmd = ["rsync", "-a", "--delete", "-e", " ".join(SSH), *RSYNC_FILTERS, ROOT + "/", dest]
    # the lane directory may not exist yet: rsync creates the last component only
    # and .last-used now: another lane's eviction takes the oldest first, not the one being synced
    prep = subprocess.run([*SSH, HOST, f"mkdir -p {remote_dir(lane)} && touch {remote_dir(lane)}/.last-used"],
                          capture_output=True, check=False)
    if prep.returncode != 0 or subprocess.run(cmd, check=False).returncode != 0:
        return False
    extra = tracked_but_ignored(ROOT)
    if not extra:
        return True
    cmd = ["rsync", "-a", "--from0", "--files-from=-", "-e", " ".join(SSH), ROOT + "/", dest]
    return subprocess.run(cmd, input=extra, check=False).returncode == 0


def run_remote(lane: str, command: list[str], timeout_s: int) -> tuple[bool, int]:
    """Run on machost, streaming its output: (the command ran there with a charmc, its exit code)."""
    with open(HOST_SCRIPT, "rb") as script:
        proc = subprocess.Popen([*SSH, HOST, "bash", "-s", lane, str(timeout_s), str(CAP_GB), *command], stdin=script,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    started, build_failed, code = False, False, 1
    assert proc.stdout is not None
    for line in proc.stdout:
        found = re.match(r"offload: exit (\d+)", line)
        started = started or line.startswith("offload: started")
        build_failed = build_failed or BUILD_FAILED.match(line) is not None
        if found:
            code = int(found.group(1))
            line = f"offload: exit {code} {TAG}\n"
        print(line, end="", flush=True)
    proc.wait()
    return started and not build_failed, code


def run_local(command: list[str]) -> int:
    return subprocess.run([os.path.join(ROOT, "x"), *command], check=False).returncode


def offload(command: list[str], timeout_s: int, health_line: str | None) -> int:
    if not is_allowed(command):
        print(f"x remote: only {', '.join(' '.join(p) for p in ALLOWED)} may run on machost (the gate, queue and landing "
              "stay on Linux)", file=sys.stderr)
        return 2
    use, why = decide(health_line)
    lane = lane_name(ROOT)
    if use and not sync(lane):
        use, why = False, "rsync to machost failed"
    if use:
        print(f"x remote: running on machost {TAG}, dir ~/{remote_dir(lane)}", flush=True)
        started, code = run_remote(lane, command, timeout_s)
        if started:
            return code
        why = "machost refused the run or could not build charmc"
    print(f"x remote: {why}; running locally", file=sys.stderr, flush=True)
    return run_local(command)


def main(cmd: str, argv: list[str]) -> int:
    timeout_s = DEFAULT_TIMEOUT_S
    if argv[:1] == ["-t"] and len(argv) > 1 and argv[1].isdigit():
        timeout_s, argv = int(argv[1]), argv[2:]
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv:
        print("usage: ./x remote [-t SECONDS] [--] q test <targets...>", file=sys.stderr)
        return 2
    argv, staged = stage_try_stdin(argv) if is_allowed(argv) else (argv, None)
    try:
        return offload(argv, timeout_s, read_health() if is_allowed(argv) else None)
    finally:
        if staged:
            os.unlink(staged)
