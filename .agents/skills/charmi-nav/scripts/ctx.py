#!/usr/bin/env python3
"""Small-output navigation and command running for agents:
./x map | outline | sym | uses | grep | changed | d | doc | todo | st | try | q | why.
Search usage: ./x grep [-i] [-F] [-w] [-l|-c] REGEX [paths...]

Every subcommand prints a bounded amount of text and names the exact line range to read next, so an agent does not
page through a 6,000-line source file or the 2 MB docs/decisions.md to find one function or one decision.
Standard library only (run with `python3 -I`).
"""

from __future__ import annotations

import argparse
import glob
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
FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")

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


def next_fence(line: str, marker: str) -> str:
    """The open code fence after `line`: "" outside one, else its marker run.  A fence closes only with the same
    character, at least as many, and nothing else on the line (CommonMark)."""
    m = FENCE.match(line)
    if not m:
        return marker
    run, rest = m.group(1), m.group(2)
    if not marker:
        return "" if run[0] == "`" and "`" in rest else run
    return "" if run[0] == marker[0] and len(run) >= len(marker) and not rest.strip() else marker


def md_entries(lines: list[str]) -> list[Entry]:
    out: list[Entry] = []
    fence = ""
    for i, line in enumerate(lines):
        was_open = bool(fence)
        fence = next_fence(line, fence)
        m = None if fence or was_open else MD_HEADING.match(line)
        if m:
            out.append(Entry(i + 1, len(m.group("hashes")) - 1, line, m.group("title")))
    open_entries: list[Entry] = []  # headings whose section is still open, shallowest first
    for e in out:
        while open_entries and open_entries[-1].depth >= e.depth:
            open_entries.pop().end = e.start - 1
        open_entries.append(e)
    for e in open_entries:
        e.end = len(lines)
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


def print_range(path: str, lines: list[str], start: int, end: int, limit: int, clip_lines: bool = False) -> None:
    rel = os.path.relpath(path, ROOT)
    last = min(end, start + limit - 1)
    print(f"== {rel}:{start}-{end}")
    for n in range(start, last + 1):
        print(f"{n}\t{shorten(lines[n - 1]) if clip_lines else lines[n - 1]}")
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


SOURCE_GLOBS = ("*.charmi", "*.py")
ALL_SOURCES = "every tracked *.charmi and *.py file"
DEFINITION_KEYWORDS = "fn|macro|const|def|class"


def definition_pattern(name: str) -> str:
    return rf"\b({DEFINITION_KEYWORDS}) +{re.escape(name)}\b"


def definition_hits(top: str, pattern: str, paths: list[str]) -> list[tuple[str, int, str]]:
    """`(path, line, text)` of the tracked source files (`*.charmi`, `*.py`) matching PATTERN: all of them by
    default, only those under PATHS (directories or files) when given."""
    specs = list(SOURCE_GLOBS)
    if paths:
        specs = []
        for p in paths:
            if os.path.isdir(os.path.join(top, p)):
                specs += [f":(glob){p}/**/{g}" for g in SOURCE_GLOBS]
            else:
                specs.append(p)
    res = subprocess.run(["git", "-C", top, "grep", "-nE", pattern, "--", *specs], capture_output=True, text=True,
                         check=False)
    hits = []
    for row in res.stdout.splitlines():
        path, line, text = row.split(":", 2)
        hits.append((path, int(line), text))
    return hits


def cmd_sym(args: argparse.Namespace) -> int:
    hits = [(path, line) for path, line, _ in definition_hits(ROOT, definition_pattern(args.name), args.paths)]
    if not hits:
        print(f"no definition of `{args.name}` under {' '.join(args.paths) or ALL_SOURCES} "
              f"(try: git grep -n '{args.name}')")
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
FULL_DECISIONS = 3  # up to this many ids print in full; more print title, first lines and line range
D_SUMMARY_LINES = 4  # the title and its first 3 lines
D_FULL_LINES = 40
MAX_DECISION_RANGE = 199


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
    wanted_ids = decision_numbers(args.ids)
    summary = len(wanted_ids) > FULL_DECISIONS and args.lines is None
    limit = D_SUMMARY_LINES if summary else (D_FULL_LINES if args.lines is None else args.lines)
    bullets: dict[int, int] = {}
    for i, line in enumerate(lines):
        if m := DECISION_BULLET.match(line):
            bullets.setdefault(int(m.group(1)), i + 1)  # the first bullet of an id wins
    found_any = missing = False
    printed: set[int] = set()
    for wanted, from_range in wanted_ids:
        found = find_decision(bullets, sections, wanted)
        if found is None:
            if not from_range:  # a range skips the ids nobody assigned
                missing = True
                print(f"D-{wanted}: not in docs/decisions.md (unassigned notes: docs/decisions/unassigned/)")
        else:
            found_any = True
            if found[0] not in printed:  # a heading that covers several ids prints once
                printed.add(found[0])
                one_line = found[0] == found[1]
                print_range(path, lines, found[0], found[1], 1 if one_line else limit, clip_lines=summary)
    if not found_any and not missing:
        print(f"no decision in {args.ids} (unassigned notes: docs/decisions/unassigned/)")
    return 0 if found_any and not missing else 1


def find_decision(bullets: dict[int, int], sections: list[Entry], wanted: int) -> tuple[int, int] | None:
    """Lines `start, end` of decision `wanted`: its bullet, else the heading whose id range holds it."""
    if wanted in bullets:
        return bullets[wanted], bullets[wanted]
    section = None
    for e in sections:
        for lo, hi in DECISION_RANGE.findall(e.text):
            if int(lo) <= wanted <= int(hi or lo):
                section = e
    return (section.start, section.end) if section else None


def decision_numbers(ids: list[str]) -> list[tuple[int, bool]]:
    """`(number, from_range)` of `D-1479`, `1479` and ranges `D-1760..D-1769` / `1760..1769`."""
    out: list[tuple[int, bool]] = []
    for text in ids:
        lo, dots, hi = text.partition("..")
        first = decision_number(lo)
        last = decision_number(hi) if dots else first
        if not first <= last <= first + MAX_DECISION_RANGE:
            sys.exit(f"ctx: bad decision range: {text} (at most {MAX_DECISION_RANGE + 1} ids, ascending)")
        out += [(n, bool(dots)) for n in range(first, last + 1)]
    return out


LIST_ITEM = re.compile(r"^(?:[-*]|\d+\.)\s")
MAX_OVERVIEW = 300


def list_items(lines: list[str], start: int, end: int) -> list[Entry]:
    """Top-level list items (`- `, `* `, `N. ` at column 0, outside fences) of lines `start..end`; an item runs
    over the indented lines after it."""
    out: list[Entry] = []
    current: Entry | None = None
    fence = ""
    for n in range(start, end + 1):
        line = lines[n - 1]
        if not line.strip():
            continue
        indented = line[0].isspace()
        is_fence = bool(FENCE.match(line))
        fence = next_fence(line, fence)
        if is_fence or fence:
            if indented and current:
                current.end = n
            elif not indented and is_fence:
                current = None  # a fence at column 0 ends the item
        elif not indented and LIST_ITEM.match(line):
            current = Entry(n, 0, line, "")
            out.append(current)
        elif indented and current:
            current.end = n
        elif not indented:
            current = None
    return out


def print_overview(lines: list[str], sections: list[Entry], start: int, end: int, args: argparse.Namespace) -> int:
    """`./x doc --items`: the list items of lines `start..end` under their headings; `--lead N`: each heading
    (whole file: down to `--depth`) with its first N non-blank lines."""
    heads = [s for s in sections if start <= s.start <= end and (args.items or args.query or s.depth <= args.depth)]
    rows: list[Entry] = []
    first = heads[0].start if heads else end + 1
    if args.items:
        rows += list_items(lines, start, first - 1)
    for k, s in enumerate(heads):
        body_end = heads[k + 1].start - 1 if k + 1 < len(heads) else end
        if args.items:
            items = list_items(lines, s.start + 1, body_end)
            for item in items:
                item.depth = s.depth + 1
            rows += ([s] if items else []) + items
        else:
            body = [n for n in range(s.start + 1, body_end + 1) if lines[n - 1].strip()][: args.lead]
            rows += [s] + [Entry(n, s.depth + 1, lines[n - 1], "") for n in body]
    for e in rows[:MAX_OVERVIEW]:
        print(f"{e.start}-{e.end}\t{'  ' * e.depth}{shorten(e.text)}")
    if len(rows) > MAX_OVERVIEW:
        print(f"({len(rows) - MAX_OVERVIEW} more rows: pass a heading to narrow)")
    return 0 if rows else 1


def cmd_doc(args: argparse.Namespace) -> int:
    path = resolve(args.file)
    lines = read_lines(path)
    sections = md_entries(lines)
    rel = os.path.relpath(path, ROOT)
    overview = args.items or args.lead is not None
    if not args.query:
        print(f"== {rel} ({len(lines)} lines)")
        if overview:
            return print_overview(lines, sections, 1, len(lines), args)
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
    if overview:
        print(f"== {rel}:{e.start}-{e.end}")
        return print_overview(lines, sections, e.start, e.end, args)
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
Q_BLOCK = 25
WHY_BLOCKS = 2  # `./x why`: failure blocks printed per failed log
WHY_BLOCK_LINES = 20
# Where the first failure of a test or build log starts: a unittest `ERROR:`/`FAIL:` header, a charmc diagnostic,
# or a Python traceback.
FAILURE_START = re.compile(r"^(?:ERROR|FAIL): |^\s*error(?:\[\w+\])?: |^Traceback ")
UNITTEST_HEADER = re.compile(r"^(?:ERROR|FAIL): ")
BLOCK_END = re.compile(r"^={20,}$")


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


def clip(line: str) -> str:
    """A line cut to the text width, keeping its indentation."""
    line = line.rstrip()
    return line if len(line) <= TEXT_WIDTH else line[: TEXT_WIDTH - 3] + "..."


def failure_block(lines: list[str], start: int, limit: int = Q_BLOCK) -> list[str]:
    """`lines[start:]` up to `limit` lines, ending early at a unittest `=====` separator (the next failure)."""
    block = [lines[start]]
    for line in lines[start + 1 : start + limit]:
        if BLOCK_END.match(line):
            break
        block.append(line)
    return block


def failure_starts(lines: list[str], count: int) -> list[int]:
    """Indices of the first COUNT distinct failure headers (numbers folded together): `ERROR:`/`FAIL:` lines, else
    `error[...]` lines and tracebacks (a real test failure beats a traceback a passing test printed)."""
    for header in (UNITTEST_HEADER, FAILURE_START):
        starts: list[int] = []
        seen: set[str] = set()
        for i, line in enumerate(lines):
            key = line if header is UNITTEST_HEADER else re.sub(r"\d+", "N", line)  # test names are unique
            if header.search(line) and key not in seen:
                seen.add(key)
                starts.append(i)
                if len(starts) == count:
                    break
        if starts:
            return starts
    return []


def print_failure_blocks(lines: list[str], count: int, limit: int = Q_BLOCK, label: str = "failure") -> None:
    """The block (header through the assertion message) of each of the first COUNT distinct failures."""
    for n in failure_starts(lines, count):
        print(f"-- {label} (line {n + 1})")
        print("\n".join(clip(row) for row in failure_block(lines, n, limit)))


def print_first_failure(lines: list[str]) -> None:
    """The block of the first failure: the traceback after the first `ERROR:`/`FAIL:`, or the first `error[...]`."""
    print_failure_blocks(lines, 1, label="first failure")


def print_log_report(lines: list[str], code: int, log: str) -> None:
    """What `./x q` prints about a finished log: all of it when short, else failures, first failure and the tail."""
    if len(lines) <= Q_SMALL:
        print("\n".join(lines))
        return
    tail_from = len(lines) - Q_TAIL
    if code != 0:
        print_failures(lines[:tail_from], Q_FAILURE_LINES, log)
        print_first_failure(lines)
    print(f"-- last {Q_TAIL} lines")
    print("\n".join(shorten(line) for line in lines[tail_from:]))


def q_log_dir() -> str:
    """Logs go to the repository root's build/q, whatever the working directory (`/build/` is ignored there)."""
    return os.environ.get("CHARMI_Q_DIR") or os.path.join(ROOT, "build", "q")


def cmd_q_last(args: argparse.Namespace) -> int:
    """The newest log (or the block of its first line matching -k) without running anything again."""
    logs = glob.glob(os.path.join(q_log_dir(), "*.log"))
    if not logs:
        print(f"no logs in {q_log_dir()}")
        return 1
    log = max(logs, key=os.path.getmtime)
    lines = read_lines(log)
    if lines and not lines[-1]:
        lines.pop()
    print(f"log={log} lines={len(lines)}")
    if not args.k:
        print_log_report(lines, 1, log)
        return 0
    try:
        pat = re.compile(args.k, re.IGNORECASE)
    except re.error as e:
        sys.exit(f"ctx: bad -k pattern {args.k}: {e}")
    for n, line in enumerate(lines):
        if pat.search(line):
            print(f"-- first match (line {n + 1})")
            print("\n".join(clip(row) for row in failure_block(lines, n)))
            return 0
    print(f"no line matches {args.k}")
    return 1


def cmd_q(args: argparse.Namespace) -> int:
    if args.last:
        return cmd_q_last(args)
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        sys.exit("usage: ./x q [-t SECONDS] <x-subcommand...> | ./x q -- <command...> | ./x q --last [-k PATTERN]")
    label = re.sub(r"[^A-Za-z0-9_.-]+", "-", " ".join(command[:3]))[:40].strip("-")
    x_commands = {"check", "dev", "fmt", "test", "preflight", "regen", "gate", "land", "queue", "rebase", "doctor",
                  "seed-step", "clean-wave", "decision"}
    argv = [os.path.join(ROOT, "x"), *command] if command[0] in x_commands else [os.path.join(ROOT, "x"), "run",
                                                                                 "--", *command]
    log_dir = q_log_dir()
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
    print_log_report(lines, code, log)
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
        print_failure_blocks(lines, WHY_BLOCKS, WHY_BLOCK_LINES)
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


MAX_USES = 60
HIT_CONTEXT_FILES = (".charmi", ".py", ".md", ".markdown")  # hits show the declaration or heading they are in


def enclosing_entry(entries: list[Entry], line: int) -> Entry | None:
    """The innermost declaration that holds `line`."""
    holders = [e for e in entries if e.start <= line <= e.end and e.name]
    return max(holders, key=lambda e: e.start) if holders else None


def enclosing(entries: list[Entry], line: int) -> str:
    """The name of the innermost declaration that holds `line`."""
    holder = enclosing_entry(entries, line)
    return holder.name if holder else ""


DEFAULT_SEARCH_PATHS = ["charmc", "std", "tests", "tools", "examples"]


def git_grep_hits(flags: list[str], pattern: str, paths: list[str]) -> dict[str, list[tuple[int, str]]]:
    """`git grep -n FLAGS PATTERN -- PATHS` as {file: [(line, text)]}; a bad pattern ends the command."""
    res = subprocess.run(["git", "-C", ROOT, "grep", "-nI", *flags, "-e", pattern, "--", *paths],
                         capture_output=True, text=True, check=False)
    if res.returncode > 1:
        sys.exit(f"ctx: git grep failed: {res.stderr.strip() or 'rc=' + str(res.returncode)}")
    hits: dict[str, list[tuple[int, str]]] = {}
    for row in res.stdout.splitlines():
        parts = row.split(":", 2)
        if len(parts) == 3 and parts[1].isdigit():
            hits.setdefault(parts[0], []).append((int(parts[1]), parts[2]))
    return hits


def cmd_uses(args: argparse.Namespace) -> int:
    """Every use of NAME, each with the declaration it is in: what `grep -n` then `sed -n` would find."""
    paths = args.paths or list(SOURCE_GLOBS)
    return print_hits(git_grep_hits(["-w", "-F"], args.name, paths), f"use of `{args.name}`", args.paths or [ALL_SOURCES])


def cmd_grep(args: argparse.Namespace) -> int:
    """A regex search grouped by file, each hit with its declaration."""
    paths = args.paths or DEFAULT_SEARCH_PATHS + ["docs"]
    flags = ["-F" if args.fixed else "-E"] + (["-i"] if args.ignore_case else []) + (["-w"] if args.word else [])
    hits = git_grep_hits(flags, args.regex, paths)
    what = f"match of `{args.regex}`"
    if args.files_only or args.count:
        return print_file_counts(hits, what, paths, with_counts=args.count)
    return print_hits(hits, what, paths)


def print_no_hits(what: str, paths: list[str]) -> int:
    print(f"no {what} under {' '.join(paths)}")
    return 1


def print_file_counts(hits: dict[str, list[tuple[int, str]]], what: str, paths: list[str], with_counts: bool) -> int:
    """`grep -l` / `grep -c`: the files with hits, the biggest first; no hit text."""
    if not hits:
        return print_no_hits(what, paths)
    for path, rows in sorted(hits.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        print(f"{path}\t{len(rows)}" if with_counts else path)
    return 0


def print_hits(hits: dict[str, list[tuple[int, str]]], what: str, paths: list[str]) -> int:
    """At most MAX_USES hits, the biggest files first, each with the declaration it is in; per-file counts for the rest."""
    total = sum(len(v) for v in hits.values())
    if not total:
        return print_no_hits(what, paths)
    print(f"{total} hits in {len(hits)} files")
    shown = 0
    files = sorted(hits.items(), key=lambda kv: -len(kv[1]))
    for n, (path, rows) in enumerate(files):
        if shown >= MAX_USES:
            rest = files[n:]
            print(f"({sum(len(r) for _, r in rest)} more in: "
                  + ", ".join(f"{p} ({len(r)})" for p, r in rest[:12]) + (" ..." if len(rest) > 12 else "")
                  + "; pass a path to see them)")
            break
        full = os.path.join(ROOT, path)
        entries = entries_of(full, read_lines(full), consts=True) if path.endswith(HIT_CONTEXT_FILES) else []
        print(f"{path} ({len(rows)})")
        for line, text in rows[: MAX_USES - shown]:
            where = enclosing(entries, line)  # Markdown: the nearest heading, `4.6 Defer`
            print(f"  {line}\t{'[' + where + '] ' if where else ''}{shorten(text)[:100]}")
        shown += len(rows)
    return 0


HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")
MAX_CHANGED_FILES = 80
MAX_TOUCHED = 12


def changed_lines(base: str) -> dict[str, list[int]]:
    """{file: new-side line numbers} that differ from `base` in the working tree (tracked files)."""
    out = git("-c", "core.quotepath=false", "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", base, cwd=ROOT)
    lines_of: dict[str, list[int]] = {}
    current = ""
    for row in out.split("\n"):
        if row.startswith("+++ "):
            current = row[6:].rstrip("\t") if row.startswith("+++ b/") else ""
            continue
        m = HUNK.match(row)
        if m and current:
            start, count = int(m["start"]), int(m["count"] if m["count"] is not None else 1)
            lines_of.setdefault(current, []).extend(range(start, start + max(count, 1)))
    return lines_of


def touched_declarations(path: str, lines: list[int]) -> list[Entry]:
    """The innermost declarations holding the changed `lines` of `path`, in file order."""
    full = os.path.join(ROOT, path)
    if not os.path.isfile(full) or not path.endswith((".charmi", ".py", ".md")):
        return []
    entries = entries_of(full, read_lines(full), consts=True)
    holders = {id(e): e for e in (enclosing_entry(entries, n) for n in lines) if e}
    return sorted(holders.values(), key=lambda e: e.start)


def cmd_changed(args: argparse.Namespace) -> int:
    """For a reviewer: the files changed since BASE with +/- counts and the declarations touched."""
    base = args.base or git("merge-base", "origin/master", "HEAD", cwd=ROOT)
    if not base or not git("rev-parse", "--verify", "--quiet", base + "^{commit}", cwd=ROOT):
        print(f"no base commit `{args.base or 'merge-base origin/master HEAD'}`: pass one: ./x changed BASE")
        return 1
    stats = [r.split("\t") for r in
             git("-c", "core.quotepath=false", "diff", "--numstat", "--no-renames", base, cwd=ROOT).split("\n") if r]
    lines_of = changed_lines(base)
    print(f"{len(stats)} files changed since {base[:8]}")
    for added, removed, path in stats[:MAX_CHANGED_FILES]:
        print(f"{path}\t+{added} -{removed}" if added != "-" else f"{path}\t(binary)")
        decls = touched_declarations(path, lines_of.get(path, []))
        for e in decls[:MAX_TOUCHED]:
            print(f"  {e.start}-{e.end}\t{shorten(e.text)}")
        if len(decls) > MAX_TOUCHED:
            print(f"  ({len(decls) - MAX_TOUCHED} more declarations)")
    if len(stats) > MAX_CHANGED_FILES:
        print(f"({len(stats) - MAX_CHANGED_FILES} more files: git diff --stat {base[:8]})")
    return 0


ITEM = re.compile(r"^(?P<indent>\s*)- \[(?P<mark>[ x~])\] ?(?P<text>.*)$")
MAX_ITEM_LINES = 4


def checklist_path(name: str) -> str:
    """A checklist by path, or by a fragment of its file name (`11c` -> docs/checklists/phase11c-defer.md)."""
    if os.path.isfile(name) or os.path.isfile(os.path.join(ROOT, name)):
        return resolve(name)
    folder = os.path.join(ROOT, "docs", "checklists")
    found = sorted(n for n in os.listdir(folder) if name in n)
    exact = [n for n in found if n in (name + ".md", f"phase{name}.md") or n.startswith(f"phase{name}-")]
    found = exact or found
    if len(found) != 1:
        sys.exit(f"ctx: `{name}` names {len(found)} checklists" + (": " + " ".join(found[:12]) if found else ""))
    return os.path.join(folder, found[0])


def cmd_todo(args: argparse.Namespace) -> int:
    """The open items of a checklist (not the ticked ones); no argument: every checklist with open items."""
    folder = os.path.join(ROOT, "docs", "checklists")
    if not args.file:
        for name in sorted(os.listdir(folder)):
            marks = [m.group("mark") for line in read_lines(os.path.join(folder, name)) if (m := ITEM.match(line))]
            if any(mark != "x" for mark in marks):
                print(f"{marks.count('x'):4} done {len(marks) - marks.count('x'):4} open  docs/checklists/{name}")
        return 0
    path = checklist_path(args.file)
    lines = read_lines(path)
    headings = md_entries(lines)
    marks = [m.group("mark") for line in lines if (m := ITEM.match(line))]
    print(f"== {os.path.relpath(path, ROOT)}: {marks.count('x')} done, {len(marks) - marks.count('x')} open")
    pat = re.compile(args.k, re.IGNORECASE) if args.k else None
    last_heading = None
    for i, line in enumerate(lines):
        m = ITEM.match(line)
        if not m or (m.group("mark") == "x" and not args.all):
            continue
        body = [line]
        for nxt in lines[i + 1:]:
            if not nxt.strip() or ITEM.match(nxt) or MD_HEADING.match(nxt):
                break
            body.append(nxt)
        if pat and not pat.search("\n".join(body)):
            continue
        heading = next((h for h in reversed(headings) if h.start <= i + 1), None)
        if heading is not None and heading is not last_heading:
            print(shorten(heading.text))
            last_heading = heading
        print(f"{i + 1}\t{shorten(body[0])}")
        for extra in body[1:MAX_ITEM_LINES]:
            print(f"\t{shorten(extra)}")
        if len(body) > MAX_ITEM_LINES:
            print(f"\t({len(body) - MAX_ITEM_LINES} more lines: read {i + 1 + MAX_ITEM_LINES}-{i + len(body)})")
    return 0


def git(*argv: str, cwd: str | None = None) -> str:
    return subprocess.run(["git", *argv], cwd=cwd or os.getcwd(), capture_output=True, text=True,
                          check=False).stdout.strip("\n")


def newest_mtime(folder: str) -> float:
    return max((os.path.getmtime(os.path.join(d, n)) for d, _, names in os.walk(folder) for n in names), default=0.0)


def cmd_st(args: argparse.Namespace) -> int:
    """One screen of lane state: what `git status`, `git log`, `date`, the gate logs and STATE.md would say."""
    top = git("rev-parse", "--show-toplevel") or ROOT
    lane = re.sub(r"^charmi-", "", os.path.basename(top))
    print(f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}  {top}")
    counts = git("rev-list", "--left-right", "--count", "origin/master...HEAD", cwd=top).split()
    ahead_behind = f"{counts[1]} ahead, {counts[0]} behind origin/master (as last fetched)" if len(counts) == 2 else ""
    print(f"branch {git('rev-parse', '--abbrev-ref', 'HEAD', cwd=top)} @ {git('rev-parse', '--short', 'HEAD', cwd=top)}"
          f": {ahead_behind}")
    upstream = git("rev-list", "--count", "@{u}..HEAD", cwd=top)
    print(f"unpushed commits: {upstream if upstream else 'no upstream branch (git push -u origin HEAD)'}")
    for row in git("log", "--oneline", "-n", str(args.n), "origin/master..HEAD", cwd=top).splitlines():
        print(f"  {shorten(row)}")
    dirty = [r for r in git("status", "--porcelain", cwd=top).splitlines() if r]
    print(f"uncommitted: {len(dirty)} files" + ("" if dirty else " (clean)"))
    for row in dirty[:10]:
        print(f"  {row}")
    if len(dirty) > 10:
        print(f"  ({len(dirty) - 10} more)")
    dev = os.path.join(top, "build", "dev", "charmc")
    if os.path.isfile(dev):
        stale = newest_mtime(os.path.join(top, "charmc", "src")) > os.path.getmtime(dev)
        print("build/dev/charmc: " + ("older than charmc/src (./x dev to rebuild)" if stale else "up to date"))
    else:
        print("build/dev/charmc: not built (./x test uses the cached HEAD compiler)")
    log_dir = os.path.join(os.environ.get("CHARMI_GATE_LOG_DIR") or os.path.expanduser("~/.cache/charmi-tmp"), lane)
    verdict = ""
    if os.path.isdir(log_dir):
        outs = sorted((n for n in os.listdir(log_dir) if n.endswith(".out") or n == "gatepush.log"),
                      key=lambda n: os.path.getmtime(os.path.join(log_dir, n)))
        for name in outs:
            rows = [r for r in read_lines(os.path.join(log_dir, name)) if r.startswith(("VERIFY ", "GATE ", "PUSHED "))]
            if rows:
                verdict = f"{name}: {rows[-1]}"
    failed = "=1" in verdict or "REFUSED" in verdict
    print(f"last gate: {verdict or 'none'}" + (f"  (./x why {lane})" if failed else ""))
    latest = os.path.expanduser("~/.cache/charmi-tmp/master-ci/latest")
    if os.path.isfile(latest):
        print(f"master-ci: {shorten(read_lines(latest)[0])}")
    state = os.path.join(top, "scratch", "STATE.md")
    if os.path.isfile(state):
        print(f"scratch/STATE.md: {len(read_lines(state))} lines (read it before anything else)")
    return 0


TRY_OUTPUT = 60


def pick_compiler(top: str) -> tuple[str, bool]:
    """The compiler for a probe and whether it is older than charmc/src: $CHARMC, else an up-to-date
    build/dev/charmc, else the cached HEAD compiler (tests/compiler.py), else the newest cached one."""
    named = os.environ.get("CHARMC")
    if named and os.path.isfile(named):
        return named, False
    sources = newest_mtime(os.path.join(top, "charmc", "src"))
    dev = os.path.join(top, "build", "dev", "charmc")
    if os.path.isfile(dev) and os.path.getmtime(dev) >= sources:
        return dev, False
    head = subprocess.run([sys.executable, "-I", os.path.join(top, "tests", "compiler.py")], capture_output=True,
                          text=True, check=False).stdout.strip()
    if head and os.path.isfile(head):
        return head, False
    cached = glob.glob(os.path.expanduser("~/.cache/charmi-chain/wasm-head/*/charmc"))
    cached += [p for p in (dev, os.path.expanduser("~/.cache/charmi-ci/charmc-O2/latest/charmc")) if os.path.isfile(p)]
    if not cached:
        return "", False
    newest = max(cached, key=os.path.getmtime)
    return newest, os.path.getmtime(newest) < sources


TRY_MODES = ("run", "check", "test", "build")


def cmd_try(args: argparse.Namespace) -> int:
    """Compile and run (or check, or test) a small Charmi program from a file or stdin, capped and time-limited."""
    top = git("rev-parse", "--show-toplevel") or ROOT
    out_dir = os.path.join(top, "build", "try")
    os.makedirs(out_dir, exist_ok=True)
    if args.file in (None, "-"):
        source = os.path.join(out_dir, f"t{time.strftime('%H%M%S', time.gmtime())}.charmi")
        with open(source, "w", encoding="utf-8") as f:
            f.write(sys.stdin.read())
    else:
        source = os.path.abspath(args.file)
    compiler, stale = pick_compiler(top)
    if not compiler:
        sys.exit("ctx: no compiler built: run ./x dev (or ./x test once, which builds HEAD's)")
    argv = [os.path.join(top, "x"), "run", "--", "timeout", str(args.t), compiler, args.mode, source,
            "--stdlib", os.path.join(top, "std"), *args.flags]
    done = subprocess.run(argv, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
                          check=False, cwd=out_dir)
    lines = (done.stdout + done.stderr).rstrip("\n").split("\n")
    note = {124: " (stopped: ran longer than the limit)", 137: " (killed for memory)"}.get(done.returncode, "")
    shown = os.path.relpath(compiler, top) if compiler.startswith(top) else compiler.replace(os.path.expanduser("~"), "~")
    print(f"exit={done.returncode}{note} {args.mode} {os.path.relpath(source, top)} with {shown}"
          + (" (older than charmc/src: ./x dev for this tree's compiler)" if stale else ""))
    for line in lines[:TRY_OUTPUT]:
        print(line[:400])
    if len(lines) > TRY_OUTPUT:
        log = source + ".out"
        with open(log, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print(f"({len(lines) - TRY_OUTPUT} more lines in {os.path.relpath(log, top)})")
    return done.returncode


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

    d = sub.add_parser("d", help="print decisions by number or range (D-1479 1953 1760..1769), or -k to search titles; "
                       "more than 3 ids print title, 3 lines and line range")
    d.add_argument("ids", nargs="*")
    d.add_argument("-k", metavar="PATTERN")
    d.add_argument("-n", "--lines", type=int, default=None, help="full text, at most N lines per entry (default 40, then the line range to read)")
    d.set_defaults(run=cmd_d)

    c = sub.add_parser("doc", help="one section of a Markdown file by heading text; no query lists the headings")
    c.add_argument("file", help="a path, or a docs/ name: spec, internals, std, backlog, ...")
    c.add_argument("query", nargs="*")
    c.add_argument("-n", "--lines", type=int, default=MAX_SECTION)
    c.add_argument("--depth", type=int, default=2, help="heading levels listed without a query (default 3 levels)")
    c.add_argument("--items", action="store_true",
                   help="one line per top-level list item (start-end, first line) under its heading, for the section or file")
    c.add_argument("--lead", type=int, metavar="N", help="each heading with its first N non-blank lines")
    c.set_defaults(run=cmd_doc)

    q = sub.add_parser("q", help="run a command with its output in a log; print only the result and failures")
    q.add_argument("-t", type=int, default=None, metavar="SECONDS", help="stop a hung command")
    q.add_argument("--last", action="store_true", help="show the newest log (or its first line matching -k)")
    q.add_argument("-k", metavar="PATTERN", help="with --last: the block starting at the first matching line")
    q.add_argument("command", nargs=argparse.REMAINDER)
    q.set_defaults(run=cmd_q)

    w = sub.add_parser("why", help="why a gate failed: verdict, failed stages and distinct failure lines")
    w.add_argument("lane", nargs="?", help="a lane name (~/.cache/charmi-tmp/LANE) or a log directory")
    w.set_defaults(run=cmd_why)

    m = sub.add_parser("map", help="files of a directory with line counts and header-comment summaries")
    m.add_argument("dir", nargs="?", default="charmc/src")
    m.add_argument("-k", metavar="PATTERN")
    m.set_defaults(run=cmd_map)

    u = sub.add_parser("uses", help="every use of NAME with the declaration it is in")
    u.add_argument("name")
    u.add_argument("paths", nargs="*")
    u.set_defaults(run=cmd_uses)

    g = sub.add_parser("grep", help="regex search grouped by file, each hit with its declaration, capped")
    g.add_argument("regex")
    g.add_argument("paths", nargs="*")
    g.add_argument("-i", "--ignore-case", action="store_true")
    g.add_argument("-F", "--fixed", action="store_true", help="REGEX is a fixed string")
    g.add_argument("-w", "--word", action="store_true", help="match whole words only")
    g.add_argument("-l", "--files-only", action="store_true", help="only the names of files with hits")
    g.add_argument("-c", "--count", action="store_true",
                   help="only file names with their hit counts (with -l too: the same as -c)")
    for flag in ("-n", "-r", "-R", "-E", "-H"):  # already what this command does; accepted so habits do not fail
        g.add_argument(flag, action="store_true", help=argparse.SUPPRESS)
    g.set_defaults(run=cmd_grep)

    ch = sub.add_parser("changed", help="files changed since BASE with +/- and the declarations touched")
    ch.add_argument("base", nargs="?", help="a commit (default: merge-base with origin/master)")
    ch.set_defaults(run=cmd_changed)

    t = sub.add_parser("todo", help="open items of a checklist; no argument lists checklists with open items")
    t.add_argument("file", nargs="?", help="a path or a fragment of the file name: 11c, phase12a")
    t.add_argument("-k", metavar="PATTERN")
    t.add_argument("--all", action="store_true", help="ticked items too")
    t.set_defaults(run=cmd_todo)

    st = sub.add_parser("st", help="one screen of lane state: branch, commits, dirty files, compiler, last gate")
    st.add_argument("-n", type=int, default=8, help="commits to list")
    st.set_defaults(run=cmd_st)

    tr = sub.add_parser("try", help="compile and run a small Charmi program from a file or stdin")
    tr.add_argument("mode", nargs="?", default="run", help="run (default), check, test or build; omit it for `try FILE`")
    tr.add_argument("file", nargs="?", help="a .charmi file; omitted or `-`: the program is read from stdin")
    tr.add_argument("-t", type=int, default=60, metavar="SECONDS")
    tr.add_argument("flags", nargs=argparse.REMAINDER, help="after --: extra compiler flags")
    tr.set_defaults(run=cmd_try)

    args = p.parse_args(argv)
    if args.cmd == "try":
        args.flags = [f for f in args.flags if f != "--"]
        if args.mode not in TRY_MODES:  # `try FILE`: the first positional is the file
            if args.file is not None:
                p.error("try: mode is run, check, test or build")
            args.mode, args.file = "run", args.mode
    if args.cmd == "doc" and args.items and args.lead is not None:
        p.error("doc: --items and --lead are exclusive")
    if args.cmd == "doc" and args.lead is not None and args.lead < 0:
        p.error("doc: --lead needs N >= 0")
    if args.cmd == "d" and not args.ids and not args.k:
        p.error("d needs decision numbers or -k PATTERN")
    return args.run(args)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)
