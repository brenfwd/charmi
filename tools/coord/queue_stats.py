"""`./x queue stats`: the landing queue's numbers, from its event log (queue_runner.log lines, `<UTC time> EVENT ...`).

    queue-to-land per path   median and p90 hours from a lane's first ADDED to its LANDED (path= of the ADDED line;
                             a line of before the hybrid model is gated)
    trunk red hours per day  from `TRUNK RED` to the next `TRUNK GREEN` (master-ci's verdicts, as the runner logs them)
    reverts, evictions       REVERTED lines; EVICTED lines and NEEDS-AUTHOR lines of other kinds, per day

Standard library only; the parsing follows the queue auditor's scripts (2026-11-25).
"""

from __future__ import annotations

import collections
import datetime
import statistics
import sys

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
PATHS = ("fast", "gated")


def stamp(line: str) -> datetime.datetime:
    return datetime.datetime.strptime(line[:20], TIME_FORMAT).replace(tzinfo=datetime.timezone.utc)


def landed_lanes(line: str) -> tuple[list[str], str]:
    """The lanes of a LANDED line and its path: `LANDED a b at SHA (N s)` gated, `... (fast, N s)` fast;
    `LANDED a (already on master)` lands nothing."""
    rest = line.split(" LANDED ", 1)[1]
    if " at " not in rest:
        return [], ""
    names, tail = rest.split(" at ", 1)
    return names.split(), ("fast" if "(fast," in tail else "gated")


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


def red_hours_by_day(spans: list[tuple[datetime.datetime, datetime.datetime]]) -> dict[str, float]:
    """Each red span's hours, split at UTC midnights onto the days it covers."""
    hours: dict[str, float] = collections.defaultdict(float)
    for start, end in spans:
        while start < end:
            midnight = (start + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0)
            stop = min(end, midnight)
            hours[start.strftime("%Y-%m-%d")] += (stop - start).total_seconds() / 3600
            start = stop
    return hours


def collect(lines: list[str], until: datetime.datetime | None = None) -> dict:
    """The numbers of a log: `latency` {path: [hours]}, `red` {day: hours}, `reverts`, `evictions`, `landed`
    {day: count}; a red span still open ends at `until` (default: the last line)."""
    added: dict[str, tuple[datetime.datetime, str]] = {}
    latency: dict[str, list[float]] = {path: [] for path in PATHS}
    reverts: collections.Counter = collections.Counter()
    evictions: collections.Counter = collections.Counter()
    landed: dict[str, collections.Counter] = {path: collections.Counter() for path in PATHS}
    spans, red_since, last = [], None, None
    for line in lines:
        words = line.split()
        if len(words) < 3 or not line[:4].isdigit():
            continue
        when, event, day = stamp(line), words[1], line[:10]
        last = when
        if event == "ADDED":
            path = next((w[len("path="):] for w in words if w.startswith("path=")), "gated")
            added.setdefault(words[2], (when, path))
        elif event == "LANDED":
            names, how = landed_lanes(line)
            for name in names:
                since, path = added.pop(name, (None, how))
                path = "fast" if how == "fast" else path
                landed[path][day] += 1
                if since:
                    latency[path].append((when - since).total_seconds() / 3600)
        elif event == "TRUNK" and words[2] == "RED" and red_since is None:
            red_since = when
        elif event == "TRUNK" and words[2] == "GREEN" and red_since is not None:
            spans.append((red_since, when))
            red_since = None
        elif event == "REVERTED":
            reverts[day] += 1
        elif event == "EVICTED" or (event == "NEEDS-AUTHOR" and words[3:4] not in (["EVICTED"], ["REVERTED"])):
            evictions[day] += 1
    if red_since is not None:
        spans.append((red_since, until or last))
    return {"latency": latency, "red": red_hours_by_day(spans), "reverts": reverts, "evictions": evictions,
            "landed": landed}


def report(log_path: str, days: int = 14, out=None) -> int:
    out = out or sys.stdout
    try:
        with open(log_path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        print(f"queue stats: no log at {log_path}", file=out)
        return 1
    numbers = collect(lines, until=datetime.datetime.now(datetime.timezone.utc))
    for path in PATHS:
        hours = numbers["latency"][path]
        if hours:
            print(f"{path:5} queue-to-land: {len(hours)} lanes, median {statistics.median(hours):.2f} h, "
                  f"p90 {percentile(hours, 0.9):.2f} h", file=out)
        else:
            print(f"{path:5} queue-to-land: no lanes", file=out)
    shown = sorted(set(numbers["red"]) | set(numbers["reverts"]) | set(numbers["evictions"])
                   | {d for path in PATHS for d in numbers["landed"][path]})[-days:]
    print("day         fast gated  red h  reverts  evictions", file=out)
    for day in shown:
        print(f"{day}  {numbers['landed']['fast'][day]:4} {numbers['landed']['gated'][day]:5}  "
              f"{numbers['red'].get(day, 0.0):5.1f}  {numbers['reverts'][day]:7}  {numbers['evictions'][day]:9}",
              file=out)
    return 0
