"""A process pool for the corpus-wide tests (tests/unit, tests/lsp).

A test that checks every corpus program one after another is the longest
single job of ./ci.sh; ``each_result`` lets it compute the per-program part
in worker processes while it keeps its loop, its ``subTest``\\ s and its
assertions in the test process, in the same order::

    for path, get in each_result(check_one, paths):
        with self.subTest(path=path):
            got, want = get()      # raises what check_one raised
            self.assertEqual(got, want)

``fn`` must be a module-level function and the items and results
picklable.  ``CHARMI_CORPUS_SLICE=K/N`` (set by tests/run_tests.py for the
shards of a sliced test) limits the items to one slice of N.  Under
./ci.sh's job server (``CHARMI_JOBSERVER``, tests/jobserver.py) each item
takes a token while it runs, and the test process gives its own back
meanwhile.  ``CHARMI_TEST_PROCS`` sets the number of workers (default
min(4, CPUs)); 1 runs ``fn`` in the test process itself, lazily, exactly as
a plain loop would.

``corpus_wide`` and ``performance`` mark the tests that only the full tier
runs: ``./ci.sh --quick`` sets ``CHARMI_QUICK=1``, which skips them (each
skip names the tier); every other run, ``./ci.sh`` included, runs them.

The performance tests time the compiler, so the full ``./ci.sh`` keeps them
out of its parallel stages, where CPU contention makes them fail spuriously:
its unit stage runs with ``CHARMI_PERF=skip``, which skips them (with a
reason), and after every parallel stage has finished a serial
``performance`` stage runs ``tests/run_tests.py --perf``, which runs only
the performance-marked tests (found by their ``charmi_tier`` attribute,
``performance_ids``), one process at a time.
"""

from __future__ import annotations

import functools
import multiprocessing
import os
import queue
import re
import resource
import subprocess
import tempfile
import threading
import unittest
from collections.abc import Callable, Iterator
from concurrent.futures import Executor, Future, ProcessPoolExecutor
from typing import TypeVar

try:
    from tests import jobserver
except ImportError:  # tests/ itself on sys.path
    import jobserver  # type: ignore[no-redef]

T = TypeVar("T")
R = TypeVar("R")


def quick_tier() -> bool:
    """True under ``./ci.sh --quick`` (``CHARMI_QUICK=1``)."""
    return os.environ.get("CHARMI_QUICK", "") == "1"


def perf_skipped() -> bool:
    """True under ``CHARMI_PERF=skip`` (./ci.sh's parallel unit stage)."""
    return os.environ.get("CHARMI_PERF", "") == "skip"


def full_tier(kind: str) -> Callable[[T], T]:
    """A decorator (test method or class): skipped by the quick tier, and a
    performance test also under ``CHARMI_PERF=skip``."""
    def mark(obj: T) -> T:
        setattr(obj, "charmi_tier", kind)
        obj = unittest.skipIf(quick_tier(), f"{kind} test: full tier only (./ci.sh, not --quick)")(obj)
        if kind == "performance":
            obj = unittest.skipIf(perf_skipped(),
                                  "performance test: CHARMI_PERF=skip (./ci.sh runs it in its serial "
                                  "performance stage)")(obj)
        return obj
    return mark


def cpu_of(fn: Callable[[], T]) -> tuple[T, float]:
    """``fn()`` and the CPU seconds (user + system, all threads) of the child
    processes it waited for: the budget of a performance test, which does not
    move with the machine's load the way elapsed time does (CLAUDE.md "No
    wall-clock tests").  Serial only: it reads the process's children-usage
    counter, so nothing else may spawn meanwhile."""
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    r = fn()
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r, (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)


def run_cpu(args: list[str], **kw) -> tuple[subprocess.CompletedProcess, float]:
    """``subprocess.run(args, **kw)`` and its CPU seconds (see ``cpu_of``)."""
    return cpu_of(lambda: subprocess.run(args, **kw))


def instructions_of(args: list[str], **kw) -> tuple[subprocess.CompletedProcess, int]:
    """``subprocess.run(args, **kw)`` under ``valgrind --tool=cachegrind`` and the
    user-mode instructions it executed ("I refs"): a performance budget that
    is the same on every run and every machine load, unlike CPU seconds
    (perf_event_paranoid forbids ``perf stat`` here).  The program's stdout,
    stderr and exit status are its own; the count is the whole process,
    start-up included, so take a difference for a marginal cost."""
    with tempfile.TemporaryDirectory(prefix="charmi-icount-") as d:
        log = os.path.join(d, "log")
        r = subprocess.run(["valgrind", "--tool=cachegrind", "--cache-sim=no", "--cachegrind-out-file=/dev/null",
                            f"--log-file={log}", *args], **kw)
        with open(log, encoding="utf-8", errors="replace") as fh:
            m = re.search(r"I\s+refs:\s+([\d,]+)", fh.read())
    if m is None:
        raise RuntimeError("valgrind printed no 'I refs' line for " + " ".join(args))
    return r, int(m.group(1).replace(",", ""))


def tier_of(test: unittest.TestCase) -> str | None:
    """The ``full_tier`` kind of a loaded test: its method's, else its class's."""
    method = getattr(type(test), test._testMethodName, None)
    kind = getattr(method, "charmi_tier", None)
    if kind is None:
        kind = getattr(type(test), "charmi_tier", None)
    return kind if isinstance(kind, str) else None


def performance_ids(suite: unittest.TestSuite) -> list[str]:
    """The ids of the performance-marked tests of a loaded suite, in order."""
    out: list[str] = []
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            out.extend(performance_ids(t))
        elif isinstance(t, unittest.TestCase) and tier_of(t) == "performance":
            out.append(t.id())
    return out


# A test over the whole corpus (every program, or every file).
def charmc_only(path: str) -> bool:
    """A `// expect-compiler: charmc` case: the corpus-wide unit tests skip it, as ci.sh's fmt --check
    does (tests/reject/i0102_nesting_limit.charmi nests past the seed's recursion limit)."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        return "\n// expect-compiler: charmc" in "\n" + fh.read()


corpus_wide = full_tier("corpus-wide")
# A test that measures time (a budget or a scaling bound).
performance = full_tier("performance")


def scaled(seconds: float) -> float:
    """A wall-clock hang timeout times CHARMI_TIMEOUT_SCALE (at least 1): the timeouts catch hangs, not
    slowness, and two gates beside agents' builds make honest work several times slower."""
    try:
        k = float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1")
    except ValueError:
        k = 1.0
    return seconds * max(1.0, k)


def workers() -> int:
    raw = os.environ.get("CHARMI_TEST_PROCS", "").strip()
    try:
        n = int(raw)
    except ValueError:
        n = 0
    if n > 0:
        return n
    return max(1, min(4, os.cpu_count() or 1))


def corpus_slice(items: list[T]) -> list[T]:
    """``items``, or with ``CHARMI_CORPUS_SLICE=K/N`` (0 <= K < N) every
    N-th of them from the K-th: tests/run_tests.py runs a long corpus-wide
    test (``SLICED_SHARDS``) as N shards, slice K in shard K, so that the N
    slices together check every item exactly once."""
    raw = os.environ.get("CHARMI_CORPUS_SLICE", "").strip()
    if raw == "":
        return items
    k, _, n = raw.partition("/")
    if not (k.isdigit() and n.isdigit()) or int(n) == 0 or int(k) >= int(n):
        raise ValueError(f"CHARMI_CORPUS_SLICE={raw!r}: want K/N with 0 <= K < N")
    return items[int(k)::int(n)]


def each_result(fn: Callable[[T], R], items: list[T]) -> Iterator[tuple[T, Callable[[], R]]]:
    """(item, get) per item, in order; ``get()`` returns ``fn(item)``.  Under
    ``CHARMI_CORPUS_SLICE`` only the items of that slice (``corpus_slice``)."""
    items = corpus_slice(items)
    n = min(workers(), len(items))
    if n <= 1:
        for item in items:
            yield item, functools.partial(fn, item)
        return
    # spawn, not fork: the test process may hold LLVM state and threads.
    pool = ProcessPoolExecutor(max_workers=n, mp_context=multiprocessing.get_context("spawn"))
    try:
        if not jobserver.active():
            futures = [pool.submit(fn, item) for item in items]
            for item, fut in zip(items, futures):
                yield item, fut.result
        else:
            with jobserver.lend():
                yield from gated_results(pool, n, fn, items)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def gated_results(pool: Executor, n: int, fn: Callable[[T], R],
                  items: list[T]) -> Iterator[tuple[T, Callable[[], R]]]:
    """``each_result`` under ./ci.sh's job server (tests/jobserver.py): each
    item is submitted to ``pool`` once it has a token (at most ``n`` in
    flight), which it gives back when it is done; (item, get) in order."""
    slots: list[queue.SimpleQueue] = [queue.SimpleQueue() for _ in items]
    window = threading.Semaphore(n)
    stop = threading.Event()

    def done(_fut: object) -> None:
        jobserver.release()
        window.release()

    def feed() -> None:
        for k, (slot, item) in enumerate(zip(slots, items)):
            window.acquire()
            if stop.is_set():
                return
            jobserver.acquire()
            if stop.is_set():
                jobserver.release()
                return
            try:
                fut = pool.submit(fn, item)
            except BaseException as exc:  # the pool is broken: report it at this item and every later one
                done(None)
                fut = Future()
                fut.set_exception(exc)
                # Every later slot too, as the plain path's futures all
                # fail: a caller that goes on after a failure (a subTest)
                # must not wait for a slot no one fills.
                for rest in slots[k:]:
                    rest.put(fut)
                return
            fut.add_done_callback(done)
            slot.put(fut)

    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    try:
        for slot, item in zip(slots, items):
            fut = slot.get()
            yield item, fut.result
    finally:
        stop.set()
        for _ in range(n):
            window.release()
