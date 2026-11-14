#!/usr/bin/env python3
"""Small-output navigation and command running for agents: ./x map | outline | sym | d | doc | q | why.

Every subcommand prints a bounded amount of text and names the exact line range to read next, so an agent does not
page through a 6,000-line source file or the 2 MB docs/decisions.md to find one function or one decision.
Standard library only (run with `python3 -I`).
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

TYPE_KINDS = "struct|enum|union|interface|distinct"
CHARMI_DECL = re.compile(
    r"^(?P<indent> *)(?:pub )?(?:mut )?(?:unsafe )?(?:extern )?(?:comptime )?"
    rf"(?:(?P<kw>fn|macro|test|bench) *(?P<name>[A-Za-z_]\w*|\"[^\"]*\")?"
    rf"|const (?P<tname>[A-Za-z_]\w*)(?:\([^)]*\))? *= *(?:{TYPE_KINDS})\b)"
)
CHARMI_CONST = re.compile(r"^(?P<indent> *)(?:pub )?const (?P<name>[A-Za-z_]\w*)")
PY_DECL = re.compile(r"^(?P<indent> *)(?:async )?(?:def|class) (?P<name>\w+)")
MD_HEADING = re.compile(r"^(?P<hashes>#{1,6}) +(?P<title>.+?)\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")

MAX_OUTLINE = 250
MAX_BODY = 150
MAX_SECTION = 150
TEXT_WIDTH = 120


class Entry:
    """One declaration or heading: lines `start..end` (1-based, inclusive), nesting `depth`, and its text."""

    def __init__(self, start: int, depth: int, text: str, name: str):
        self.start, self.end, self.depth, self.text, self.name = start, start, depth, text, name


def read_lines(path: str) -> list[str]:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().split("\n")


def resolve(path: str) -> str:
    """A path as given, or relative to the repository, or a docs/ shorthand (`spec` -> docs/spec.md)."""
    for cand in (path, os.path.join(ROOT, path), os.path.join(ROOT, "docs", path + ".md"),
                 os.path.join(ROOT, "docs", path)):
        if os.path.isfile(cand):
            return cand
    sys.exit(f"ctx: no such file: {path}")


def shorten(text: str) -> str:
    text = text.strip()
    return text if len(text) <= TEXT_WIDTH else text[: TEXT_WIDTH - 3] + "..."


def code_entries(lines: list[str], decl: re.Pattern, consts: re.Pattern | None) -> list[Entry]:
    """Declarations of a brace or indentation language; a block ends before the next line at its indentation
    that is not its own closing brace."""
    out: list[Entry] = []
    for i, line in enumerate(lines):
        m = decl.match(line) or (consts.match(line) if consts else None)
        if not m:
            continue
        indent = len(m.group("indent"))
        name = next((g for g in (m.groupdict().get("name"), m.groupdict().get("tname")) if g), "")
        e = Entry(i + 1, indent // 4, line, name.strip('"'))
        e.end = block_end(lines, i, indent)
        out.append(e)
    return out


def block_end(lines: list[str], start: int, indent: int) -> int:
    end = start
    for j in range(start + 1, len(lines)):
        line = lines[j]
        if not line.strip():
            continue
        this = len(line) - len(line.lstrip(" "))
        if this > indent:
            end = j
        elif this == indent and line.lstrip()[0] in "})]":
            return j + 1
        else:
            break
    return end + 1


def md_entries(lines: list[str]) -> list[Entry]:
    out: list[Entry] = []
    fenced = False
    for i, line in enumerate(lines):
        if FENCE.match(line):
            fenced = not fenced
        m = None if fenced else MD_HEADING.match(line)
        if m:
            out.append(Entry(i + 1, len(m.group("hashes")) - 1, line, m.group("title")))
    for k, e in enumerate(out):
        later = [o.start for o in out[k + 1:] if o.depth <= e.depth]
        e.end = (later[0] - 1) if later else len(lines)
    return out


def entries_of(path: str, lines: list[str], consts: bool = False) -> list[Entry]:
    if path.endswith((".md", ".markdown")):
        return md_entries(lines)
    if path.endswith(".py"):
        return code_entries(lines, PY_DECL, None)
    return code_entries(lines, CHARMI_DECL, CHARMI_CONST if consts else None)


def print_entries(entries: list[Entry], limit: int = MAX_OUTLINE) -> None:
    shown = entries
    note = ""
    if len(entries) > limit:
        top = min(e.depth for e in entries)
        shown = [e for e in entries if e.depth == top]
        note = f"({len(entries)} entries; nested ones hidden: narrow with -k PATTERN)"
        if len(shown) > 2 * limit:
            note = f"({len(entries)} entries; first {2 * limit} top-level shown: narrow with -k PATTERN)"
            shown = shown[: 2 * limit]
    for e in shown:
        print(f"{e.start}-{e.end}\t{'  ' * e.depth}{shorten(e.text)}")
    if note:
        print(note)


def print_range(path: str, lines: list[str], start: int, end: int, limit: int) -> None:
    rel = os.path.relpath(path, ROOT)
    last = min(end, start + limit - 1)
    print(f"== {rel}:{start}-{end}")
    for n in range(start, last + 1):
        print(f"{n}\t{lines[n - 1]}")
    if last < end:
        print(f"({end - last} more lines: read {rel}:{last + 1}-{end})")


def cmd_outline(args: argparse.Namespace) -> int:
    path = resolve(args.file)
    lines = read_lines(path)
    entries = entries_of(path, lines, consts=args.all)
    if args.k:
        pat = re.compile(args.k, re.IGNORECASE)
        entries = [e for e in entries if pat.search(e.text)]
    print(f"== {os.path.relpath(path, ROOT)} ({len(lines)} lines)")
    print_entries(entries)
    return 0


def cmd_sym(args: argparse.Namespace) -> int:
    name = re.escape(args.name)
    pattern = rf"\b(fn|macro|const|def|class) +{name}\b"
    paths = args.paths or ["charmc", "std", "tests", "tools", "examples"]
    globs = [f":(glob){p}/**/*.charmi" if os.path.isdir(os.path.join(ROOT, p)) else p for p in paths]
    globs += [f":(glob){p}/**/*.py" for p in paths if os.path.isdir(os.path.join(ROOT, p))]
    res = subprocess.run(["git", "-C", ROOT, "grep", "-nE", pattern, "--", *globs], capture_output=True, text=True,
                         check=False)
    hits: list[tuple[str, int]] = []
    for row in res.stdout.splitlines():
        path, line, _ = row.split(":", 2)
        hits.append((path, int(line)))
    if not hits:
        print(f"no definition of `{args.name}` under {' '.join(paths)} (try: git grep -n '{args.name}')")
        return 1
    found: list[tuple[str, list[str], Entry]] = []
    for path, line in hits:
        full = os.path.join(ROOT, path)
        lines = read_lines(full)
        match = [e for e in entries_of(full, lines, consts=True) if e.start == line]
        found.append((full, lines, match[0] if match else Entry(line, 0, lines[line - 1], args.name)))
    show_body = args.body or len(found) == 1
    for full, lines, e in found[:30]:
        if show_body and len(found) <= 3:
            print_range(full, lines, e.start, e.end, MAX_BODY)
        else:
            print(f"{os.path.relpath(full, ROOT)}:{e.start}-{e.end}\t{shorten(e.text)}")
    if len(found) > 30:
        print(f"({len(found) - 30} more: pass paths to narrow)")
    return 0


DECISION_RANGE = re.compile(r"D-(\d{1,5})(?:\s*\.\.\s*D-(\d{1,5}))?")
DECISION_BULLET = re.compile(r"^\* \*\*D-(\d{1,5})\b")


def decision_number(text: str) -> int:
    m = re.fullmatch(r"(?:D-?)?(\d{1,5})", text.strip(), re.IGNORECASE)
    if not m:
        sys.exit(f"ctx: not a decision id: {text} (expected D-1479 or 1479)")
    return int(m.group(1))


def cmd_d(args: argparse.Namespace) -> int:
    path = os.path.join(ROOT, "docs", "decisions.md")
    lines = read_lines(path)
    sections = md_entries(lines)
    if args.k:
        pat = re.compile(args.k, re.IGNORECASE)
        bullets = [Entry(i + 1, 1, line, "") for i, line in enumerate(lines) if DECISION_BULLET.match(line)]
        for b in bullets:
            b.text = b.text.split(".**")[0]
        hits = sorted((e for e in sections + bullets if pat.search(e.text)), key=lambda e: e.start)
        print_entries(hits[-60:], limit=60)
        if len(hits) > 60:
            print(f"({len(hits) - 60} older matches not shown)")
        return 0 if hits else 1
    status = 0
    for wanted in map(decision_number, args.ids):
        section = None
        for e in sections:
            for lo, hi in DECISION_RANGE.findall(e.text):
                if int(lo) <= wanted <= int(hi or lo):
                    section = e
        bullet = next((i + 1 for i, line in enumerate(lines)
                       if (m := DECISION_BULLET.match(line)) and int(m.group(1)) == wanted), None)
        if bullet is not None:
            print_range(path, lines, bullet, bullet, 1)
        elif section is not None:
            print_range(path, lines, section.start, section.end, args.lines)
        else:
            print(f"D-{wanted}: not in docs/decisions.md (unassigned notes: docs/decisions/unassigned/)")
            status = 1
    return status


def cmd_doc(args: argparse.Namespace) -> int:
    path = resolve(args.file)
    lines = read_lines(path)
    sections = md_entries(lines)
    rel = os.path.relpath(path, ROOT)
    if not args.query:
        print(f"== {rel} ({len(lines)} lines)")
        print_entries([e for e in sections if e.depth <= args.depth])
        return 0
    query = " ".join(args.query).lower()
    hits = [e for e in sections if query in e.name.lower()]
    exact = [e for e in hits if e.name.lower() == query or e.name.lower().startswith(query + " ")]
    hits = exact or hits
    if not hits:
        print(f"no heading in {rel} contains `{query}` (./x doc {args.file} lists the headings)")
        return 1
    if len(hits) > 1:
        print(f"{len(hits)} headings match; pass a longer query:")
        print_entries(hits, limit=40)
        return 0
    e = hits[0]
    print_range(path, lines, e.start, e.end, args.lines)
    inner = [s for s in sections if e.start < s.start <= e.end]
    if e.end - e.start + 1 > args.lines and inner:
        print("subsections:")
        print_entries(inner, limit=60)
    return 0


FAILURE = re.compile(
    r"\bFAIL(ED|URE)?\b|\bERROR\b|\berror(\[|:)|\bpanic|Traceback|\bKilled\b|\bRED\b|Segmentation|"
    r"\bout of memory\b|AssertionError|\bmismatch\b|would reformat|rc=[1-9]"
)
Q_SMALL = 40
Q_FAILURE_LINES = 25
Q_TAIL = 12


def print_failures(lines: list[str], limit: int, where: str) -> None:
    """The distinct failure lines (numbers folded together), each with its line number."""
    seen: set[str] = set()
    for n, line in enumerate(lines, 1):
        key = re.sub(r"\d+", "N", line)
        if not FAILURE.search(line) or key in seen:
            continue
        seen.add(key)
        if len(seen) > limit:
            print(f"(more failure lines: grep -nE 'FAIL|error' {where})")
            return
        print(f"{n}\t{shorten(line)}")


def cmd_q(args: argparse.Namespace) -> int:
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        sys.exit("usage: ./x q [-t SECONDS] <x-subcommand...> | ./x q -- <command...>")
    label = re.sub(r"[^A-Za-z0-9_.-]+", "-", " ".join(command[:3]))[:40].strip("-")
    x_commands = {"check", "dev", "fmt", "test", "preflight", "regen", "gate", "land", "queue", "rebase", "doctor",
                  "seed-step", "clean-wave", "decision"}
    argv = [os.path.join(ROOT, "x"), *command] if command[0] in x_commands else [os.path.join(ROOT, "x"), "run",
                                                                                 "--", *command]
    log_dir = os.environ.get("CHARMI_Q_DIR") or os.path.join(os.getcwd(), "build", "q")
    os.makedirs(log_dir, exist_ok=True)
    log = os.path.join(log_dir, f"{time.strftime('%H%M%S', time.gmtime())}-{label}.log")
    note = ""
    with open(log, "wb") as out:
        # Its own process group, so that a hung command's children are stopped with it.
        proc = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True)
        try:
            code = proc.wait(timeout=args.t)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            code, note = 124, f" (stopped after {args.t}s: hung -- investigate, do not just raise the limit)"
    lines = read_lines(log)
    if lines and not lines[-1]:
        lines.pop()
    if code == 137:
        note = " (killed for memory: see ~/.local/state/charmi-rss-guard.log)"
    print(f"exit={code}{note} lines={len(lines)} log={log}")
    if len(lines) <= Q_SMALL:
        print("\n".join(lines))
        return code
    tail_from = len(lines) - Q_TAIL
    if code != 0:
        print_failures(lines[:tail_from], Q_FAILURE_LINES, log)
    print(f"-- last {Q_TAIL} lines")
    print("\n".join(shorten(line) for line in lines[tail_from:]))
    return code


GATE_VERDICT = re.compile(r"^(VERIFY |GATE |PUSHED |BASE |HEAD |bootstrap: |bootstrap_corpus: )")
STAGE_ROW = re.compile(r"^  \S.*\s(PASS|FAIL|SKIP|WARN)\b")


def cmd_why(args: argparse.Namespace) -> int:
    """Why a gate failed: the verdict lines, the stages that did not pass, and the distinct failure lines."""
    lane = args.lane or re.sub(r"^charmi-", "", os.path.basename(os.getcwd()))
    log_dir = lane if os.path.isdir(lane) else os.path.join(
        os.environ.get("CHARMI_GATE_LOG_DIR") or os.path.expanduser("~/.cache/charmi-tmp"), lane)
    if not os.path.isdir(log_dir):
        sys.exit(f"ctx: no gate logs in {log_dir} (pass a lane name or a log directory)")
    names = sorted((n for n in os.listdir(log_dir) if n.endswith((".out", ".log"))),
                   key=lambda n: os.path.getmtime(os.path.join(log_dir, n)))
    print(f"== {log_dir} ({len(names)} logs, oldest first; only logs with a failure are shown)")
    last_verdict = ""
    for name in names:
        path = os.path.join(log_dir, name)
        lines = read_lines(path)
        verdict = [line for line in lines if GATE_VERDICT.match(line)]
        bad_rows = [line for line in lines if STAGE_ROW.match(line) and " PASS" not in line and " SKIP" not in line]
        gate_lines = [v for v in verdict if v.startswith(("VERIFY ", "GATE ", "PUSHED "))]
        if gate_lines:
            last_verdict = f"{name}: {gate_lines[-1]}"
        if not (bad_rows or any("=1" in v or "REFUSED" in v or "FAILED" in v for v in gate_lines)):
            continue
        print(f"-- {name} ({len(lines)} lines)")
        for line in gate_lines[-3:] + bad_rows:
            print(shorten(line))
        print_failures(lines, Q_FAILURE_LINES, path)
    print(f"latest verdict: {last_verdict or 'none'}")
    return 0


def cmd_map(args: argparse.Namespace) -> int:
    """Each source file under a directory: its line count and the first line of its header comment."""
    base = os.path.join(ROOT, args.dir) if not os.path.isdir(args.dir) else args.dir
    if not os.path.isdir(base):
        sys.exit(f"ctx: no such directory: {args.dir}")
    rows = []
    for folder, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "__")))
        for name in sorted(files):
            if not name.endswith((".charmi", ".py", ".sh")):
                continue
            lines = read_lines(os.path.join(folder, name))
            head = next((line for line in lines[:12] if re.match(r'\s*(//|#(?!!)|""")\s*\S', line)), "")
            head = re.sub(r'^\s*(//[/!]?|#|""")\s*', "", head)
            rows.append((os.path.relpath(os.path.join(folder, name), ROOT), len(lines), head))
    if args.k:
        pat = re.compile(args.k, re.IGNORECASE)
        rows = [r for r in rows if pat.search(r[0]) or pat.search(r[2])]
    for path, count, head in rows[:MAX_OUTLINE]:
        print(f"{count:6}  {path}\t{shorten(head)[:90]}")
    if len(rows) > MAX_OUTLINE:
        print(f"({len(rows) - MAX_OUTLINE} more files: pass a subdirectory or -k PATTERN)")
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="./x", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    o = sub.add_parser("outline", help="declarations (or headings) of one file with their line ranges")
    o.add_argument("file")
    o.add_argument("-k", metavar="PATTERN", help="only entries matching this regex")
    o.add_argument("--all", action="store_true", help="also plain constants")
    o.set_defaults(run=cmd_outline)

    s = sub.add_parser("sym", help="where NAME is defined; prints the body when there is one definition")
    s.add_argument("name")
    s.add_argument("paths", nargs="*")
    s.add_argument("-b", "--body", action="store_true", help="print bodies for up to 3 definitions")
    s.set_defaults(run=cmd_sym)

    d = sub.add_parser("d", help="print decisions by number (D-1479 1953 ...), or -k to search their titles")
    d.add_argument("ids", nargs="*")
    d.add_argument("-k", metavar="PATTERN")
    d.add_argument("-n", "--lines", type=int, default=80)
    d.set_defaults(run=cmd_d)

    c = sub.add_parser("doc", help="one section of a Markdown file by heading text; no query lists the headings")
    c.add_argument("file", help="a path, or a docs/ name: spec, internals, std, backlog, ...")
    c.add_argument("query", nargs="*")
    c.add_argument("-n", "--lines", type=int, default=MAX_SECTION)
    c.add_argument("--depth", type=int, default=2, help="heading levels listed without a query (default 3 levels)")
    c.set_defaults(run=cmd_doc)

    q = sub.add_parser("q", help="run a command with its output in a log; print only the result and failures")
    q.add_argument("-t", type=int, default=None, metavar="SECONDS", help="stop a hung command")
    q.add_argument("command", nargs=argparse.REMAINDER)
    q.set_defaults(run=cmd_q)

    w = sub.add_parser("why", help="why a gate failed: verdict, failed stages and distinct failure lines")
    w.add_argument("lane", nargs="?", help="a lane name (~/.cache/charmi-tmp/LANE) or a log directory")
    w.set_defaults(run=cmd_why)

    m = sub.add_parser("map", help="files of a directory with line counts and header-comment summaries")
    m.add_argument("dir", nargs="?", default="charmc/src")
    m.add_argument("-k", metavar="PATTERN")
    m.set_defaults(run=cmd_map)

    args = p.parse_args(argv)
    if args.cmd == "d" and not args.ids and not args.k:
        p.error("d needs decision numbers or -k PATTERN")
    return args.run(args)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)
