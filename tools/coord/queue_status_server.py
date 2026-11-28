"""Read-only HTTP status page for the landing queue (./x queue status-page [--port N]).

Serves one auto-refreshing HTML page and /json on 127.0.0.1: runner state and stage, pending lanes by priority,
needs-author lanes, the last events, master-ci's verdict and the coordinator's priority queue.  Stdlib only; the
queue state is read through queue_runner's own Entry/entries helpers and never written."""

import argparse
import datetime
import html
import json
import os
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import queue_runner  # noqa: E402

DEFAULT_PORT = 8890
REFRESH_SECONDS = 15
EVENT_COUNT = 30
PACIFIC = ZoneInfo("America/Los_Angeles")
MASTER_CI_LATEST = os.path.expanduser("~/.cache/charmi-tmp/master-ci/latest")
PLAN_FILE = os.path.expanduser("~/source/charmi/scratch/plan-next-wave.md")
PLAN_HEADING = "# PRIORITY QUEUE"
EVENT_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) (\S+) ?(.*)$")
LEVEL_RE = re.compile(r"^P\d$")
EVENT_CLASS = {"RED": "red", "CONFLICT": "red", "NEEDS-AUTHOR": "red", "LANDED": "green"}


def parse_time(stamp: str) -> datetime.datetime | None:
    try:
        return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def parse_event(line: str) -> dict | None:
    m = EVENT_RE.match(line)
    return {"time": m[1], "kind": m[2], "text": m[3]} if m else None


def recent_events(lines: list[str], n: int = EVENT_COUNT) -> list[dict]:
    """The last n parsable log lines, newest first."""
    events = [e for e in map(parse_event, lines) if e]
    return events[-n:][::-1]


def elapsed(stamp: str, at: datetime.datetime) -> str:
    t = parse_time(stamp)
    if not t:
        return "?"
    seconds = max(0, int((at - t).total_seconds()))
    if seconds >= 3600:
        return f"{seconds // 3600} h {seconds % 3600 // 60} min"
    return f"{seconds // 60} min {seconds % 60} s"


def parse_priority_queue(text: str) -> list[dict]:
    """The plan file's `# PRIORITY QUEUE` section as [{level, items}]: `P0`..`P3` lines open levels."""
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.startswith(PLAN_HEADING)), None)
    if start is None:
        return []
    levels: list[dict] = [{"level": "", "items": []}]
    for line in lines[start + 1:]:
        if line.startswith("# "):
            break
        if LEVEL_RE.match(line.strip()):
            levels.append({"level": line.strip(), "items": []})
        elif line.strip():
            levels[-1]["items"].append(line.strip())
    return [l for l in levels if l["items"]]


def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def lane_info(entry) -> dict:
    return {"lane": entry.lane, "path": entry.lane_path or "?", "priority": entry.priority,
            "tip": entry.held_at[:9], "tests": entry.tests}


def held_info(entry) -> dict:
    try:
        with open(entry.path, encoding="utf-8") as f:
            reason = json.load(f).get("reason", "")
    except (OSError, ValueError):
        reason = ""
    return {"lane": entry.lane, "reason": reason, "tip": entry.held_at[:9]}


def service_state() -> str:
    try:
        done = subprocess.run(["systemctl", "--user", "is-active", "charmi-queue"],
                              capture_output=True, text=True, timeout=5)
        return done.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def snapshot(at: datetime.datetime | None = None) -> dict:
    """Everything the page shows, as plain data (also served at /json)."""
    at = at or datetime.datetime.now(datetime.timezone.utc)
    events = recent_events(read_text(os.path.join(queue_runner.queue_dir(), "log")).splitlines())
    waiting = queue_runner.pending()
    waiting.sort(key=lambda e: not e.priority)  # `--priority` lanes first; the sort is stable (enqueue order)
    return {
        "now": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "runner": {"service": service_state(), "lock_held": queue_runner.runner_alive(),
                   "train": [e.lane for e in queue_runner.in_train()],
                   "stage": events[0] if events else None,
                   "stage_elapsed": elapsed(events[0]["time"], at) if events else ""},
        "pending": [lane_info(e) for e in waiting],
        "needs_author": [held_info(e) for e in queue_runner.needing_author()],
        "events": events,
        "master_ci": read_text(MASTER_CI_LATEST).strip(),
        "plan": parse_priority_queue(read_text(PLAN_FILE)),
    }


def pacific(stamp: str) -> str:
    """A UTC stamp as a <time> in US Pacific whose title is the UTC time."""
    t = parse_time(stamp)
    if not t:
        return html.escape(stamp)
    local = t.astimezone(PACIFIC).strftime("%m-%d %H:%M:%S %Z")
    return f'<time title="{html.escape(stamp)} UTC">{local}</time>'


CSS = """body{font:14px/1.4 system-ui,sans-serif;margin:1em 2em;background:#fafafa;color:#222}
h1{font-size:1.3em}h2{font-size:1.05em;margin:1.2em 0 .3em;border-bottom:1px solid #ccc}h3{font-size:1em;margin:.6em 0 0}
table{border-collapse:collapse}td,th{padding:2px 10px 2px 0;text-align:left;vertical-align:top}
.mono{font:12px ui-monospace,monospace}.red{color:#b00020;font-weight:600}.green{color:#1b7f2b;font-weight:600}
.dim{color:#777}time{border-bottom:1px dotted #999}li{margin:2px 0}ul{margin:0;padding-left:1.2em}"""


def render_runner(snap: dict) -> str:
    r = snap["runner"]
    cls = "green" if r["service"] == "active" else "red"
    stage = r["stage"]
    stage_html = (f'{pacific(stage["time"])} ({html.escape(r["stage_elapsed"])} ago) '
                  f'<b>{html.escape(stage["kind"])}</b> {html.escape(stage["text"][:200])}') if stage else "-"
    return (f'<p>service <span class="{cls}">{html.escape(r["service"])}</span>, '
            f'lock {"held" if r["lock_held"] else "free"}</p>'
            f'<p>train: {html.escape(" ".join(r["train"]) or "-")}</p><p>last log line: {stage_html}</p>')


def render_pending(snap: dict) -> str:
    rows = "".join(
        f'<tr><td>{"<b>priority</b>" if p["priority"] else ""}</td><td>{html.escape(p["lane"])}</td>'
        f'<td>{html.escape(p["path"])}</td><td class="mono">{html.escape(p["tip"])}</td>'
        f'<td class="mono">{html.escape(p["tests"])}</td></tr>' for p in snap["pending"])
    held = "".join(f'<tr><td>{html.escape(h["lane"])}</td><td class="mono">{html.escape(h["tip"])}</td>'
                   f'<td>{html.escape(h["reason"][:300])}</td></tr>' for h in snap["needs_author"])
    return ('<table><tr><th></th><th>lane</th><th>path</th><th>tip</th><th>tests</th></tr>'
            f'{rows or "<tr><td class=dim>none pending</td></tr>"}</table>'
            '<h2>Needs author</h2>'
            f'<table><tr><th>lane</th><th>tip</th><th>reason</th></tr>{held or "<tr><td class=dim>none</td></tr>"}</table>')


def render_events(snap: dict) -> str:
    rows = "".join(
        f'<tr class="{EVENT_CLASS.get(e["kind"], "")}"><td>{pacific(e["time"])}</td><td>{html.escape(e["kind"])}</td>'
        f'<td>{html.escape(e["text"][:240])}</td></tr>' for e in snap["events"])
    return f"<table>{rows}</table>"


def render_plan(snap: dict) -> str:
    if not snap["plan"]:
        return '<p class="dim">no PRIORITY QUEUE section found</p>'
    parts = []
    for level in snap["plan"]:
        items = "".join(f"<li>{html.escape(i[:400])}</li>" for i in level["items"])
        parts.append(f'<h3>{html.escape(level["level"])}</h3><ul>{items}</ul>')
    return "".join(parts)


def render_page(snap: dict) -> str:
    ci = snap["master_ci"]
    ci_cls = "red" if "RED" in ci else "green" if "GREEN" in ci else ""
    return (f'<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="{REFRESH_SECONDS}">'
            f'<title>charmi queue</title><style>{CSS}</style></head><body>'
            f'<h1>Charmi queue <span class="dim">{pacific(snap["now"])}</span></h1>'
            f'<h2>Runner</h2>{render_runner(snap)}<h2>Queue</h2>{render_pending(snap)}'
            f'<h2>Events (last {EVENT_COUNT})</h2>{render_events(snap)}'
            f'<h2>master-ci</h2><p class="mono {ci_cls}">{html.escape(ci or "-")}</p>'
            f'<h2>Coordinator priority queue</h2>{render_plan(snap)}</body></html>')


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/json":
            body, kind = json.dumps(snapshot(), indent=1).encode(), "application/json"
        elif path in ("/", "/index.html"):
            body, kind = render_page(snapshot()).encode(), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


def serve(port: int) -> int:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"queue status page on http://127.0.0.1:{port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Read-only HTTP status page for the landing queue.")
    ap.add_argument("--port", type=int, default=int(os.environ.get("CHARMI_QUEUE_STATUS_PORT", DEFAULT_PORT)))
    return serve(ap.parse_args(argv).port)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
