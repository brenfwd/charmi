"""./x wait: block until a file has a line, a process has exited, or master-ci has a verdict, without polling.

It replaces the hand-written `until grep -q PATTERN FILE; do sleep 60; done; cat FILE`.  The files' directories are
watched with inotify and the processes with pidfds, so the command wakes when something changes and reads only
what was appended.  Where the kernel offers neither (macOS, a directory that does not exist yet) it checks once a
second instead.  On a timeout it says that nothing matched and exits 124: it never prints the file's old contents
as if they were the answer.

Run it in the background (the Bash tool's run_in_background) or under the Monitor tool: a foreground wait holds the
turn, and a Claude Code hook refuses it.
"""

from __future__ import annotations

import argparse
import os
import re
import select
import subprocess
import sys
import time

from trunk import ORIGIN_TRUNK
from xcli.common import ROOT, dispatch

DEFAULT_SECONDS = 3600
MAX_SECONDS = 7200
POLL_SECONDS = 1.0
MASTER_CI = os.path.expanduser("~/.cache/charmi-tmp/master-ci/latest")
IN_MODIFY, IN_ATTRIB, IN_CLOSE_WRITE, IN_MOVED_TO, IN_CREATE, IN_DELETE = 0x2, 0x4, 0x8, 0x80, 0x100, 0x200
TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")  # the queue log's leading UTC stamp
WATCH_MASK = IN_MODIFY | IN_ATTRIB | IN_CLOSE_WRITE | IN_MOVED_TO | IN_CREATE | IN_DELETE


class FileCondition:
    """A file has a line matching `pattern` (no pattern: it exists and is not empty).  Only what was appended since
    the last look is read; a file that shrank or was replaced is read again from the start."""

    def __init__(self, path: str, pattern: re.Pattern | None, only_new: bool = False, since: str | None = None):
        self.path = path
        self.pattern = pattern
        self.since = since
        self.offset = 0
        self.identity: tuple[int, int] | None = None
        if only_new and pattern is not None:  # start after what the file holds now
            try:
                info = os.stat(path)
                self.offset, self.identity = info.st_size, (info.st_dev, info.st_ino)
            except OSError:
                pass
        self.line_no = 0
        self.partial = ""
        self.found = ""

    def directory(self) -> str:
        return os.path.dirname(os.path.abspath(self.path))

    def wanted(self, line: str) -> bool:
        """The line matches the pattern and, under `since`, starts with a timestamp strictly later than it."""
        if self.since is not None:
            stamp = TIMESTAMP.match(line)
            if not stamp or stamp.group(0) <= self.since:
                return False
        return bool(self.pattern.search(line))

    def met(self) -> bool:
        try:
            info = os.stat(self.path)
        except OSError:
            return False
        identity = (info.st_dev, info.st_ino)
        if identity != self.identity or info.st_size < self.offset:
            self.identity, self.offset, self.line_no, self.partial = identity, 0, 0, ""
        if self.pattern is None:
            if info.st_size > 0:
                self.found = f"{self.path}: {info.st_size} bytes"
            return info.st_size > 0
        try:
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return False
        self.offset += len(data)
        lines = (self.partial + data.decode("utf-8", errors="replace")).split("\n")
        self.partial = lines.pop()
        for line in lines:
            self.line_no += 1
            if self.wanted(line):
                self.found = f"{self.path}:{self.line_no}: {line[:300]}"
                return True
        if self.partial and self.wanted(self.partial):  # a last line with no newline yet
            self.found = f"{self.path}:{self.line_no + 1}: {self.partial[:300]}"
            return True
        return False

    def describe(self) -> str:
        if not os.path.exists(self.path):
            return f"{self.path} (does not exist)"
        age = max(0, int(time.time() - os.path.getmtime(self.path)))
        return f"{self.path} ({self.line_no} lines read, last changed {age} s ago)"


class PidCondition:
    """A process has exited."""

    def __init__(self, pid: int):
        self.pid = pid
        self.fd = -1
        self.found = ""
        try:
            self.fd = os.pidfd_open(pid)
        except (AttributeError, OSError):
            self.fd = -1

    def met(self) -> bool:
        try:
            os.kill(self.pid, 0)
        except ProcessLookupError:
            self.found = f"pid {self.pid}: exited"
            return True
        except PermissionError:
            return False
        if self.fd >= 0 and select.select([self.fd], [], [], 0)[0]:
            self.found = f"pid {self.pid}: exited"
            return True
        return False

    def describe(self) -> str:
        return f"pid {self.pid} (still running)"

    def close(self) -> None:
        if self.fd >= 0:
            fd, self.fd = self.fd, -1
            try:
                os.close(fd)
            except OSError:
                pass


class Watcher:
    """Wakes when something happens in the watched directories or to the watched processes.  `polling` is True
    when the kernel cannot tell us (no inotify, a missing directory, a process without a pidfd)."""

    def __init__(self, directories: list[str], pid_fds: list[int], need_poll: bool = False):
        self.fds = [fd for fd in pid_fds if fd >= 0]
        self.polling = need_poll or len(self.fds) != len(pid_fds)
        self.inotify = -1
        if directories:
            self.inotify = self.open_inotify(directories)
            if self.inotify < 0:
                self.polling = True

    def close(self) -> None:
        if self.inotify >= 0:
            fd, self.inotify = self.inotify, -1
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self) -> Watcher:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    @staticmethod
    def open_inotify(directories: list[str]) -> int:
        try:
            import ctypes
            import ctypes.util
            libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
            fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
            if fd < 0:
                return -1
            for directory in sorted(set(directories)):
                if libc.inotify_add_watch(fd, os.fsencode(directory), WATCH_MASK) < 0:
                    os.close(fd)
                    return -1
            return fd
        except (OSError, AttributeError):
            return -1

    def wait(self, seconds: float) -> None:
        """Return when something changed, or after `seconds` (one poll interval when polling)."""
        fds = [*self.fds, *([self.inotify] if self.inotify >= 0 else [])]
        limit = min(seconds, POLL_SECONDS) if self.polling else seconds
        if not fds:
            time.sleep(max(0.0, limit))
            return
        ready = select.select(fds, [], [], max(0.0, limit))[0]
        if self.inotify in ready:
            try:
                os.read(self.inotify, 65536)  # drain; the conditions look at the files themselves
            except BlockingIOError:
                pass


def wait_for(conditions: list, watcher, seconds: float, clock=time.monotonic, need_all: bool = False):
    """The conditions that are met, once any (or, with `need_all`, every one) is; [] on a timeout."""
    deadline = clock() + seconds
    while True:
        met = [c for c in conditions if c.found or c.met()]
        if met and (not need_all or len(met) == len(conditions)):
            return met
        left = deadline - clock()
        if left <= 0:
            return []
        watcher.wait(left)


def master_ci_sha(text: str | None) -> str:
    if text:
        return text
    done = subprocess.run(["git", "-C", ROOT, "rev-parse", ORIGIN_TRUNK], capture_output=True, text=True, check=False)
    sha = done.stdout.strip()
    if not sha:
        sys.exit(f"x wait: cannot read {ORIGIN_TRUNK}; pass the commit: ./x wait --master-ci SHA")
    return sha


def cmd_wait(args: argparse.Namespace) -> int:
    seconds = min(args.t, MAX_SECONDS)
    conditions: list = []
    verdict_of = ""
    if args.master_ci is not None:
        verdict_of = master_ci_sha(args.master_ci)
        if len(verdict_of) < 7:
            sys.exit("x wait: --master-ci needs at least 7 characters of the commit")
        # The verdict file's line starts with the full commit id: `<sha> GREEN|RED <stages> [culprit <sha>]`.
        conditions.append(FileCondition(MASTER_CI, re.compile("^" + re.escape(verdict_of))))
    pattern = None
    if args.k:
        try:
            pattern = re.compile(args.k)
        except re.error:
            pattern = re.compile(re.escape(args.k))
    if args.since and not (args.k and args.files):
        sys.exit("x wait: --since needs FILE and -k REGEX")
    if args.since and not TIMESTAMP.fullmatch(args.since):
        sys.exit("x wait: --since takes a UTC timestamp like 2026-11-16T06:18:05Z")
    conditions += [FileCondition(path, pattern, only_new=args.new, since=args.since) for path in args.files]
    conditions += [PidCondition(pid) for pid in args.pid]
    if not conditions:
        sys.exit("usage: ./x wait FILE... [-k REGEX] | --pid PID... | --master-ci [SHA]   [-t SECONDS] [--all]")
    files = [c for c in conditions if isinstance(c, FileCondition)]
    pids = [c for c in conditions if isinstance(c, PidCondition)]
    missing = any(not os.path.isdir(c.directory()) for c in files)
    started = time.monotonic()
    try:
        with Watcher([c.directory() for c in files if os.path.isdir(c.directory())],
                     [c.fd for c in pids], need_poll=missing) as watcher:
            met = wait_for(conditions, watcher, seconds, need_all=args.all)
            polling = watcher.polling
    finally:
        for c in pids:
            c.close()
    waited = int(time.monotonic() - started)
    if not met:
        print(f"x wait: nothing matched after {waited} s (limit {seconds} s); NOT a result:")
        for c in conditions:
            print(f"  {c.describe()}")
        return 124
    for c in met:
        print(c.found)
    print(f"(after {waited} s{', checking once a second' if polling else ''})")
    if verdict_of:
        line = conditions[0].found
        return 0 if " GREEN" in line else 1
    return 0


def add_wait(sub) -> None:
    w = sub.add_parser("wait")
    w.add_argument("files", nargs="*", metavar="FILE", help="wait until the file has a matching line (no -k: is not empty)")
    w.add_argument("-k", metavar="REGEX", help="the line to wait for (a pattern that does not compile is taken literally)")
    w.add_argument("--pid", type=int, action="append", default=[], metavar="PID", help="wait until the process has exited")
    w.add_argument("--master-ci", nargs="?", const="", metavar="SHA",
                   help=f"wait for master-ci's verdict on SHA (default: {ORIGIN_TRUNK}); exit 0 GREEN, 1 RED")
    w.add_argument("--all", action="store_true", help="wait for every condition, not the first")
    w.add_argument("--new", action="store_true", help="with -k: only lines written from now on (an event log)")
    w.add_argument("--since", metavar="TIMESTAMP",
                   help="with -k: lines whose leading UTC timestamp (2026-11-16T06:18:05Z) is later than this, "
                        "including lines already in the file; others are ignored.  Pass the last event's stamp: none is missed")
    w.add_argument("-t", type=int, default=DEFAULT_SECONDS, metavar="SECONDS",
                   help=f"give up after this long with exit 124 (default {DEFAULT_SECONDS}, at most {MAX_SECONDS})")
    w.set_defaults(run=cmd_wait)


ADDERS = {"wait": add_wait}


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS)
