"""`./x queue stats`: the landing queue's numbers, from its event log (queue_runner.log lines, `<UTC time> EVENT ...`).

    queue-to-land per path   median and p90 hours from a lane's first ADDED to its LANDED (path= of the ADDED line;
                             a line of before the hybrid model is gated)
    trunk red hours per day  from `TRUNK RED` to the next `TRUNK GREEN` (master-ci's verdicts, as the runner logs them)
    reverts, evictions       REVERTED lines; EVICTED lines and NEEDS-AUTHOR lines of other kinds, per day
    optimistic               landings and reverts per category (`LANDED ... (optimistic, N s) categories=a,b`; a
                             REVERTED line counts against the lane's last landing), and the demoted categories

Demotion (the runner, after each REVERTED): an optimistic category whose last WINDOW landings since its last
`PROMOTED <category>` hold more than MAX_REVERT_RATE * WINDOW reverted ones (2 of 10) is demoted: the runner logs
`DEMOTED <category> ...`, and lane_class gates every lane in it from then on.  `./x queue promote CATEGORY` logs
`PROMOTED <category>` and gives it a fresh window.

Standard library only; the parsing follows the queue auditor's scripts (2026-11-25).
"""

from __future__ import annotations

import collections
import datetime
import statistics
import sys

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
PATHS = ("fast", "optimistic", "gated")
ALONE = ("fast", "optimistic")  # the paths whose LANDED line names its path: `(fast, N s)`, `(optimistic, N s)`
WINDOW = 10  # the optimistic landings of a category its revert rate is measured over
MAX_REVERT_RATE = 0.10  # more reverted landings than this share of WINDOW demotes the category


def stamp(line: str) -> datetime.datetime:
    return datetime.datetime.strptime(line[:20], TIME_FORMAT).replace(tzinfo=datetime.timezone.utc)


def landed_lanes(line: str) -> tuple[list[str], str]:
    """The lanes of a LANDED line and its path: `LANDED a b at SHA (N s)` gated, `... (fast, N s)` fast,
    `... (optimistic, N s) categories=...` optimistic; `LANDED a (already on master)` lands nothing."""
    rest = line.split(" LANDED ", 1)[1]
    if " at " not in rest:
        return [], ""
    names, tail = rest.split(" at ", 1)
    return names.split(), next((path for path in ALONE if f"({path}," in tail), "gated")


def categories_of(line: str) -> list[str]:
    """The `categories=a,b` of an optimistic LANDED line."""
    return next((w[len("categories="):].split(",") for w in line.split() if w.startswith("categories=")), [])


def events(lines: list[str]):
    """(line, words) of each event line of a log (`<UTC time> EVENT ...`)."""
    for line in lines:
        words = line.split()
        if len(words) >= 3 and line[:4].isdigit():
            yield line, words


def optimistic_history(lines: list[str]) -> tuple[dict[str, list[list]], dict[str, int]]:
    """Per category, its optimistic landings in order as [lane, reverted], and the index its current window starts
    at (the landings before its last PROMOTED line do not count towards a demotion)."""
    history: dict[str, list[list]] = collections.defaultdict(list)
    window_start: dict[str, int] = collections.defaultdict(int)
    last: dict[str, list[list]] = {}  # lane -> the records of its last landing
    for line, words in events(lines):
        if words[1] == "LANDED":
            names, how = landed_lanes(line)
            for name in names:
                last[name] = []
                for category in categories_of(line) if how == "optimistic" else []:
                    history[category].append([name, False])
                    last[name].append(history[category][-1])
        elif words[1] == "REVERTED":
            for record in last.pop(words[2], []):
                record[1] = True
        elif words[1] == "PROMOTED":
            window_start[words[2]] = len(history[words[2]])
    return history, window_start


def demoted(lines: list[str]) -> set[str]:
    """The categories a DEMOTED line demoted and no later PROMOTED line promoted."""
    down: set[str] = set()
    for _, words in events(lines):
        if words[1] == "DEMOTED":
            down.add(words[2])
        elif words[1] == "PROMOTED":
            down.discard(words[2])
    return down


def to_demote(lines: list[str]) -> list[tuple[str, int]]:
    """(category, reverted landings in its window) of each category not yet demoted whose last WINDOW landings since
    its last promotion hold more than MAX_REVERT_RATE * WINDOW reverted ones."""
    history, window_start = optimistic_history(lines)
    down = demoted(lines)
    found = []
    for category, records in sorted(history.items()):
        reverted = sum(1 for _, was in records[window_start[category]:][-WINDOW:] if was)
        if category not in down and reverted > MAX_REVERT_RATE * WINDOW:
            found.append((category, reverted))
    return found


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
    reverts_by_path: collections.Counter = collections.Counter()
    last_path: dict[str, str] = {}  # lane -> the path of its last landing
    evictions: collections.Counter = collections.Counter()
    landed: dict[str, collections.Counter] = {path: collections.Counter() for path in PATHS}
    spans, red_since, last = [], None, None
    for line, words in events(lines):
        when, event, day = stamp(line), words[1], line[:10]
        last = when
        if event == "ADDED":
            path = next((w[len("path="):] for w in words if w.startswith("path=")), "gated")
            added.setdefault(words[2], (when, path))
        elif event == "LANDED":
            names, how = landed_lanes(line)
            for name in names:
                since, path = added.pop(name, (None, how))
                path = how if how in ALONE else path
                landed[path][day] += 1
                last_path[name] = path
                if since:
                    latency[path].append((when - since).total_seconds() / 3600)
        elif event == "TRUNK" and words[2] == "RED" and red_since is None:
            red_since = when
        elif event == "TRUNK" and words[2] == "GREEN" and red_since is not None:
            spans.append((red_since, when))
            red_since = None
        elif event == "REVERTED":
            reverts[day] += 1
            reverts_by_path[last_path.get(words[2], "fast")] += 1
        elif event == "EVICTED" or (event == "NEEDS-AUTHOR" and words[3:4] not in (["EVICTED"], ["REVERTED"])):
            evictions[day] += 1
    if red_since is not None:
        spans.append((red_since, until or last))
    return {"latency": latency, "red": red_hours_by_day(spans), "reverts": reverts, "evictions": evictions,
            "landed": landed, "reverts_by_path": reverts_by_path}


def optimistic_summary(lines: list[str]) -> list[str]:
    """The report's optimistic lines: landings, reverts and rate in all and per category; the demoted categories."""
    history, window_start = optimistic_history(lines)
    if not history:
        return ["optimistic: no landings"]
    out = []
    for category, records in sorted(history.items()):
        reverted = sum(1 for _, was in records if was)
        window = records[window_start[category]:][-WINDOW:]
        out.append(f"optimistic {category}: {len(records)} landed, {reverted} reverted ({reverted / len(records):.0%}); "
                   f"last {len(window)}: {sum(1 for _, was in window if was)} reverted")
    down = demoted(lines)
    out.append("optimistic demoted: " + (" ".join(sorted(down)) if down else "none"))
    return out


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
        landings = sum(numbers["landed"][path].values())
        reverted = numbers["reverts_by_path"][path]
        rate = f", {reverted} reverted ({reverted / landings:.0%})" if path in ALONE and landings else ""
        if hours:
            print(f"{path:10} queue-to-land: {len(hours)} lanes, median {statistics.median(hours):.2f} h, "
                  f"p90 {percentile(hours, 0.9):.2f} h{rate}", file=out)
        else:
            print(f"{path:10} queue-to-land: no lanes{rate}", file=out)
    for line in optimistic_summary(lines):
        print(line, file=out)
    shown = sorted(set(numbers["red"]) | set(numbers["reverts"]) | set(numbers["evictions"])
                   | {d for path in PATHS for d in numbers["landed"][path]})[-days:]
    print("day         fast  opt gated  red h  reverts  evictions", file=out)
    for day in shown:
        print(f"{day}  {numbers['landed']['fast'][day]:4} {numbers['landed']['optimistic'][day]:4} "
              f"{numbers['landed']['gated'][day]:5}  {numbers['red'].get(day, 0.0):5.1f}  {numbers['reverts'][day]:7}  "
              f"{numbers['evictions'][day]:9}", file=out)
    return 0
