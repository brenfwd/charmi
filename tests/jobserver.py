"""A job server shared by ./ci.sh's stages: how many test jobs run at once.

./ci.sh's full tier runs its stages concurrently, and each stage has its
own parallelism (the corpus's compile threads, the tests/unit and tests/lsp
shards, the corpus-wide tests' worker processes, the cross builds, the
examples).  Each of those alone would keep the machine busy; all of them
at once run several times more compiles than there are CPUs, every one
holding a few hundred MB, and the run's memory cgroup fills.  With
``CHARMI_JOBSERVER=FIFO`` (a named pipe holding one byte per token, which
./ci.sh creates, fills with CHARMI_CI_JOBS tokens and keeps open), every
job takes a token before it starts and gives it back when it is done
(``token()``), so that many run at once, whichever stages they belong to:
a stage with work left takes the tokens the others free.
The long chains (the test shards, the corpus-wide tests' items) come
first; the bulk work, which can run whenever a CPU is free, takes the
tokens nobody waits for (``acquire(low=True)``).

A job is one corpus case (tests/run_tests.py), one test shard (its whole
process; ``lend()`` gives its token back while it only waits for its
``each_result`` workers), one corpus-wide item (tests/procs.py
``each_result``), one cross build (tests/unit/test_cross.py), one
example (examples/check.py) or the Minecraft server's build
(tests/minecraft/_build.py).  Without ``CHARMI_JOBSERVER`` every function
here does nothing.  A job killed while it holds a token loses it (the run
then has one fewer); nothing waits for a token while holding one.
"""

from __future__ import annotations

import array
import contextlib
import fcntl
import os
import sys
import termios
import threading
import time
from collections.abc import Iterator

if __package__:  # imported as tests.jobserver
    from tests import slots
else:  # a script (ci.sh runs `python3 -I tests/jobserver.py`: -I leaves the script's directory off sys.path)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import slots

_FD: int | None = None
_NB_FD: int | None = None  # the same pipe, non-blocking: low-priority takes
_LOCK = threading.Lock()
# How long a low-priority job waits between looks at the pipe.
POLL_SECONDS = 0.05


def active() -> bool:
    return os.environ.get("CHARMI_JOBSERVER", "") != ""


def _fd() -> int:
    global _FD
    with _LOCK:
        if _FD is None:
            # O_RDWR: the open never blocks, and the pipe has a writer.
            _FD = os.open(os.environ["CHARMI_JOBSERVER"], os.O_RDWR)
        return _FD


def _nb_fd() -> int:
    global _NB_FD
    with _LOCK:
        if _NB_FD is None:
            _NB_FD = os.open(os.environ["CHARMI_JOBSERVER"], os.O_RDWR | os.O_NONBLOCK)
        return _NB_FD


def acquire(low: bool = False) -> None:
    """Take a token (wait for one).  A ``low``-priority job (the bulk work
    that can run at any time: a corpus case, a cross build, an example)
    does not wait in the pipe: it takes a token only when one has stayed
    free for ``POLL_SECONDS`` -- a job waiting in the pipe (a test shard,
    a corpus-wide item: the long chains of the run) gets every token that
    is given back first."""
    _take_token(low)
    slots.acquire()  # the machine-wide budget (tests/slots.py), also without ./ci.sh's job server


def _take_token(low: bool) -> None:
    if not active():
        return
    if low:
        seen = 0  # looks in a row that found a token free
        while True:
            time.sleep(POLL_SECONDS)
            seen = seen + 1 if _free(_nb_fd()) > 0 else 0
            if seen < 2:
                continue
            try:
                if len(os.read(_nb_fd(), 1)) == 1:
                    return
            except (BlockingIOError, InterruptedError):
                pass
            seen = 0
    while True:
        try:
            if len(os.read(_fd(), 1)) == 1:
                return
        except InterruptedError:
            continue


def _free(fd: int) -> int:
    """The tokens in the pipe now.  macOS's FIONREAD on a named pipe is
    always 0, whatever it holds (a low take would then wait forever):
    there every look counts one free token, and the non-blocking read
    decides."""
    if sys.platform == "darwin":
        return 1
    buf = array.array("i", [0])
    fcntl.ioctl(fd, termios.FIONREAD, buf)
    return buf[0]


def release() -> None:
    """Give a token (and the machine slot, tests/slots.py) back."""
    slots.release()
    if active():
        os.write(_fd(), b"+")


@contextlib.contextmanager
def token(low: bool = False) -> Iterator[None]:
    """One job: a token held for the ``with`` body (``acquire``)."""
    acquire(low)
    try:
        yield
    finally:
        release()


# Set (to "1") by tests/run_tests.py in a shard's environment: the shard
# process holds a token of its own.
HELD_ENV = "CHARMI_JOB_TOKEN"


@contextlib.contextmanager
def lend() -> Iterator[None]:
    """In a shard process that holds a token (``HELD_ENV``): give it back
    for the ``with`` body (while the process only waits for workers that
    take tokens of their own), and take one again after."""
    if not active() or os.environ.get(HELD_ENV, "") != "1":
        yield
        return
    release()
    try:
        yield
    finally:
        acquire()


def nested() -> None:
    """At the start of a test driver (tests/run_tests.py, examples/check.py)
    run by a test inside a shard that holds a token: the driver's jobs are
    that shard's, so it runs them without the job server (its own takes
    would wait behind the very shard that waits for them)."""
    if os.environ.get(HELD_ENV, "") == "1":
        os.environ.pop("CHARMI_JOBSERVER", None)
        os.environ.pop(HELD_ENV, None)


def main(argv: list[str]) -> int:
    """``python tests/jobserver.py N CMD...``: run CMD holding N tokens of ./ci.sh's job server (taken one
    after another), e.g. one compile that needs the memory of N jobs; without the job server it only runs CMD."""
    import subprocess
    import sys
    if len(argv) < 2 or not argv[0].isdigit():
        print("usage: tests/jobserver.py N CMD...", file=sys.stderr)
        return 2
    n = int(argv[0])
    held = 0
    try:
        for _ in range(n):
            acquire()
            held += 1
        return subprocess.run(argv[1:]).returncode
    finally:
        for _ in range(held):
            release()


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
