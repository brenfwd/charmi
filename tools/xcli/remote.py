"""./x remote: run a lane's local test command on machost (M4 Pro macOS) when the Linux host is overloaded.

    ./x remote q test std.json tests.unit.test_x -k name

rsyncs the worktree to ~/charmi-ci/offload/<lane> on machost, runs `./x <command>` there (tools/machost_offload_host.sh)
and streams its output back, tagged `[machost darwin-arm64]`.  Explicit form; `./x test` and `./x q test` offload on their own (maybe_offload below).  Falls back to running the command here when
machost is unreachable, on battery under 20% (~/.local/bin/machost-health), short of disk, or cannot build charmc
(the host script's own build, or a build failure the command prints): a test failure is the result.  Only test
commands are allowed: the gate, queue and landing stay on Linux.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time

from xcli.common import ROOT

sys.path.insert(0, os.path.join(ROOT, "tools"))
from trunk import TRUNK  # noqa: E402

TAG = "[machost darwin-arm64]"
HOST = os.environ.get("CHARMI_OFFLOAD_HOST", "machost")
HEALTH = os.path.expanduser("~/.local/bin/machost-health")
MIN_BATTERY = 20
CAP_GB = 20
DEFAULT_TIMEOUT_S = 3600
TRY_MODES = ("run", "check", "test", "build")
ALLOWED = (("q", "test"), ("test",), ("try",))  # command prefixes that may run remotely
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=4"]
RSYNC_FILTERS = ["--filter=:- .gitignore", "--exclude=.git", "--exclude=/build", "--exclude=/.venv", "--exclude=/scratch",
                 "--exclude=__pycache__"]
MIRROR = "charmi-ci/offload-mirror.git"  # bare repo on machost: every lane's commits, pushed incrementally
HOST_SCRIPT = os.path.join(ROOT, "tools", "machost_offload_host.sh")
# A line of the remote command's output saying charmc itself could not be built there (tests/charmc/wasm_build.py,
# bootstrap/wasm_bootstrap.sh, ci.sh): the run says nothing about the lane, so it runs here instead.
BUILD_FAILED = re.compile(r"^(offload: REFUSED the charmc build failed|charmc-build: FAIL|wasm_bootstrap: .*failed|ci\.sh: FAIL: the wasm route)")


# Default offload (`./x test`, `./x q test`): used when machost answers a short probe, is charged and not busy.
PROBE_CONNECT_S = 2
PROBE_TTL_S = 60
PROBE_CACHE = os.path.expanduser("~/.cache/charmi-tmp/machost-probe.json")
BUILD_FAIL_CACHE = os.path.expanduser("~/.cache/charmi-tmp/machost-build-failed.json")
MAX_REMOTE_LOAD = 0.8  # machost load per core above which it is overloaded
REMOTE_BIAS = 0.5  # machost is preferred unless devhost's load per core is this much lower
OFFLOAD_ENV = "CHARMI_OFFLOAD"  # `0` forces local; the gate (ci.sh) and machost's own host script set it
KINDS_OFFLOADED = ("std", "unittest", "corpus")  # charmc in-file tests link LLVM (Linux-only) and stay local
# unittest modules and corpus names that need Linux, a local editor or the train: never offloaded
LOCAL_ONLY_MARKERS = ("llvm_libc", "libc", "libcxx", "lsp", "vscode", "queue", "train", "gate", "preflight", "seed", "systemd")
DIM, DIM_END = "\x1b[2m", "\x1b[0m"
PROBE_SCRIPT = (r"""b=$(pmset -g batt | sed -n 's/.*\t\([0-9]*%\);.*/\1/p'); """
                r"""echo "machost: batt ${b:-100%} load $(sysctl -n vm.loadavg | awk '{print $2}') cores $(sysctl -n hw.ncpu)" """)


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


def probe(now: float | None = None) -> str | None:
    """One health line from machost (`batt N% load L cores C`), cached for PROBE_TTL_S; None when it does not answer
    within PROBE_CONNECT_S.  Failures are cached too, so a laptop that is off costs one timeout a minute."""
    now = time.time() if now is None else now
    try:
        with open(PROBE_CACHE, encoding="utf-8") as f:
            cached = json.load(f)
        if cached["host"] == HOST and now - cached["at"] < PROBE_TTL_S:
            return cached["line"]
    except (OSError, ValueError, KeyError):
        pass
    ssh = [f"ConnectTimeout={PROBE_CONNECT_S}" if a.startswith("ConnectTimeout=") else a for a in SSH]
    try:
        done = subprocess.run([*ssh, HOST, "bash", "-s"], input=PROBE_SCRIPT, capture_output=True, text=True,
                              timeout=PROBE_CONNECT_S + 8, check=False)
        line = done.stdout.strip() if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        line = None
    try:
        os.makedirs(os.path.dirname(PROBE_CACHE), exist_ok=True)
        with open(PROBE_CACHE, "w", encoding="utf-8") as f:
            json.dump({"host": HOST, "at": now, "line": line or None}, f)
    except OSError:
        pass
    return line or None


def build_key() -> str:
    """Identifies what machost's charmc build fetches (the pinned seed): a changed pin is worth a new attempt."""
    try:
        with open(os.path.join(ROOT, "third_party", "deps.toml"), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:16]
    except OSError:
        return ""


def build_known_broken(path: str = "") -> bool:
    """Whether machost's charmc build already failed for this deps pin (e.g. the seed 404s there for lack of a token):
    skip the slow remote build and run locally at once."""
    try:
        with open(path or BUILD_FAIL_CACHE, encoding="utf-8") as f:
            cached = json.load(f)
        return cached["host"] == HOST and cached["key"] == build_key()
    except (OSError, ValueError, KeyError):
        return False


def remember_build_broken(path: str = "") -> None:
    path = path or BUILD_FAIL_CACHE
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"host": HOST, "key": build_key()}, f)
    except OSError:
        pass


def load_per_core(line: str) -> float | None:
    found = re.search(r"load ([\d.]+) .*cores (\d+)", line)
    return float(found.group(1)) / int(found.group(2)) if found else None


def local_load_per_core() -> float:
    return os.getloadavg()[0] / (os.cpu_count() or 1)


def choose(line: str | None, local_load: float) -> tuple[bool, str]:
    """(run on machost, why not; "" for a silent local choice): machost must be usable (decide) and not overloaded;
    then the lower load per core wins, machost favored by REMOTE_BIAS."""
    if not decide(line)[0]:
        return False, "machost unavailable"
    remote_load = load_per_core(line or "")
    if remote_load is None or remote_load > MAX_REMOTE_LOAD:
        return False, "machost overloaded"
    return remote_load <= local_load + REMOTE_BIAS, ""


def local_only(kind_targets: dict[str, list[str]]) -> bool:
    """Whether a `./x test` target mix must run here: no targets (the quick tier), a charmc in-file test, or a
    Linux-only / train / editor test."""
    if not kind_targets or any(kind not in KINDS_OFFLOADED for kind in kind_targets):
        return True
    return any(m in arg for args in kind_targets.values() for arg in args for m in LOCAL_ONLY_MARKERS)


def say_local(why: str) -> None:
    print(f"{DIM}{why}, running locally{DIM_END}", file=sys.stderr, flush=True)


def maybe_offload(argv: list[str], kind_targets: dict[str, list[str]]) -> int | None:
    """`./x test ARGV` on machost when it is usable: its exit code, else None (the caller runs it here).  `--local` or
    CHARMI_OFFLOAD=0 never offloads; `--remote` offloads or fails (exit 2).  A dropped connection reruns locally."""
    forced = "--remote" in argv
    if "--local" in argv or os.environ.get(OFFLOAD_ENV) == "0" or (local_only(kind_targets) and not forced):
        return None
    if not forced and build_known_broken():
        say_local("machost's charmc build failed before")
        return None
    line = probe()
    if forced:
        use = decide(line)[0]
    else:
        use, why = choose(line, local_load_per_core())
    if forced and not use:
        print("x test --remote: machost is unavailable", file=sys.stderr)
        return 2
    if not use:
        if why:
            say_local(why)
        return None
    lane = lane_name(ROOT)
    if not sync(lane):
        say_local("machost unavailable")
        return None
    print(f"x test: running on machost {TAG}, dir ~/{remote_dir(lane)}", flush=True)
    ran, code = run_remote(lane, ["test", *[a for a in argv if a != "--remote"]], DEFAULT_TIMEOUT_S)
    if ran:
        return code
    say_local("machost run did not complete")
    os.environ[OFFLOAD_ENV] = "0"
    return None


def read_health() -> str | None:
    try:
        done = subprocess.run([HEALTH], capture_output=True, text=True, timeout=40, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() or None


def tracked_files(root: str) -> bytes:
    """NUL-separated paths of every file git tracks.  The main rsync's .gitignore filter drops some of them: those
    .gitignore matches although git tracks them (charmc/testdata/irwriter/*.ll, which charmc embeds), and those a
    `!` line takes back (.claude/hooks, charmc/embedded-std/.keep): rsync reads `!` as "clear the list", not as git's
    negation, so it never descends into `.claude/`."""
    done = subprocess.run(["git", "ls-files", "-z", "-c"], cwd=root, capture_output=True, check=False)
    return done.stdout if done.returncode == 0 else b""


def git_out(root: str, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


def mirror_push_cmd(lane: str) -> list[str]:
    """`git push` of the lane's HEAD and the trunk to the bare mirror (only the objects it lacks cross the wire).
    Forced (`+`) and per-lane trunk ref so rebases, stale local trunks and concurrent lanes never reject."""
    return ["git", "-c", "core.sshCommand=" + " ".join(SSH), "push", "-q", f"{HOST}:{MIRROR}",
            f"+HEAD:refs/lanes/{lane}", f"+refs/remotes/origin/{TRUNK}:refs/lanes/{lane}-trunk"]


def git_setup_script(lane: str, head: str) -> str:
    """Shell run on machost: make the lane directory a git work tree at `head` (objects shared with the mirror through
    alternates, so a new lane costs no copy), with the rsynced files as the working tree: `git status` shows the
    lane's uncommitted delta."""
    return "\n".join([
        "set -e",
        f"cd ~/{remote_dir(lane)}",
        "[ -d .git ] || git init -q",
        f'echo "$HOME/{MIRROR}/objects" > .git/objects/info/alternates',
        f"git update-ref refs/heads/offload {head}",
        f"git update-ref refs/remotes/origin/{TRUNK} $(git --git-dir=$HOME/{MIRROR} rev-parse refs/lanes/{lane}-trunk)",
        "git symbolic-ref HEAD refs/heads/offload",
        "git reset -q",  # the index to HEAD, the working tree untouched
    ])


def sync_git(lane: str) -> bool:
    """Make the remote lane directory a git checkout of the lane's HEAD (after the file sync)."""
    head = git_out(ROOT, "rev-parse", "HEAD")
    if not head:
        return False
    prep = subprocess.run([*SSH, HOST, f"git init -q --bare {MIRROR}"], capture_output=True, check=False)
    if prep.returncode != 0 or subprocess.run(mirror_push_cmd(lane), cwd=ROOT, check=False).returncode != 0:
        return False
    setup = subprocess.run([*SSH, HOST, "bash", "-s"], input=git_setup_script(lane, head).encode(), check=False)
    return setup.returncode == 0


def sync(lane: str) -> bool:
    dest = f"{HOST}:{remote_dir(lane)}/"
    cmd = ["rsync", "-a", "--delete", "-e", " ".join(SSH), *RSYNC_FILTERS, ROOT + "/", dest]
    # the lane directory may not exist yet: rsync creates the last component only
    # and .last-used now: another lane's eviction takes the oldest first, not the one being synced
    prep = subprocess.run([*SSH, HOST, f"mkdir -p {remote_dir(lane)} && touch {remote_dir(lane)}/.last-used"],
                          capture_output=True, check=False)
    if prep.returncode != 0 or subprocess.run(cmd, check=False).returncode != 0:
        return False
    extra = tracked_files(ROOT)
    if extra:
        # a tracked file deleted in the work tree is not an error: the main rsync already deleted it there
        cmd = ["rsync", "-a", "--from0", "--files-from=-", "--ignore-missing-args", "-e", " ".join(SSH), ROOT + "/",
               dest]
        if subprocess.run(cmd, input=extra, check=False).returncode != 0:
            return False
    return sync_git(lane)


def run_remote(lane: str, command: list[str], timeout_s: int) -> tuple[bool, int]:
    """Run on machost, streaming its output: (the command ran there with a charmc, its exit code)."""
    with open(HOST_SCRIPT, "rb") as script:
        proc = subprocess.Popen([*SSH, HOST, "bash", "-s", lane, str(timeout_s), str(CAP_GB), *command], stdin=script,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    started, build_failed, code, exited = False, False, 1, False
    assert proc.stdout is not None
    for line in proc.stdout:
        found = re.match(r"offload: exit (\d+)", line)
        started = started or line.startswith("offload: started")
        build_failed = build_failed or BUILD_FAILED.match(line) is not None
        if found:
            exited = True
            code = int(found.group(1))
            line = f"offload: exit {code} {TAG}\n"
        print(line, end="", flush=True)
    proc.wait()
    if build_failed:
        remember_build_broken()
    return started and exited and not build_failed, code  # no exit line: the connection dropped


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
