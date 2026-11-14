"""The prelude of `./x py` (D-3180): the functions a script runs with, over one transaction.

A script's writes are staged in memory (`Session.staged`); reads, search and language-server helpers see the staged
text; `py.py` writes the files only when the script ends without an exception.  Every edit helper raises `EditError`
(from xcli.edit, the module `./x sub` uses too) when its anchor is missing or ambiguous.  Standard library only.
"""

from __future__ import annotations

import difflib
import fnmatch
import glob as globmod
import os
import pprint
import re
import subprocess
import urllib.parse

from xcli import edit, lsp as lspq, nav, scope
from xcli.common import ROOT as _ROOT, entries_of, pick_compiler
from xcli.edit import EditError

ROOT = os.path.realpath(_ROOT)
IDENT = re.compile(r"[A-Za-z_]\w*")
SH_SECONDS = 600
PARTIAL_RESULT = "partial result"
API: list[tuple[str, str, object]] = []  # (signature, one line, function) in the order of the --help listing


def api(signature: str, summary: str):
    def register(fn):
        API.append((signature, summary, fn))
        return fn
    return register


class Session:
    """The transaction: staged texts, the disk texts they started from, and the language servers started."""

    def __init__(self):
        self.staged: dict[str, str] = {}
        self.original: dict[str, str | None] = {}  # None: the file did not exist
        self.servers: dict[str, lspq.Server] = {}
        self.print = print  # the script's capped print, set by py.execute
        self.request_logs: list[str] = []  # the server's log messages during the latest `ask`

    def close(self) -> None:
        for server in self.servers.values():
            server.close()
        self.servers.clear()


SESSION = Session()


def begin() -> Session:
    global SESSION
    SESSION = Session()
    return SESSION


def absolute(path: str) -> str:
    return os.path.realpath(os.path.join(ROOT, path))


def display(path: str) -> str:
    return os.path.relpath(path, ROOT)


def inside_worktree(path: str) -> bool:
    return path.startswith(ROOT + os.sep) and not (path + os.sep).startswith(os.path.join(ROOT, ".git") + os.sep)


def disk_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        raise EditError(f"{display(path)}: not UTF-8 text")


def staged_text(path: str) -> str:
    """The text of the file at absolute `path` as the script sees it."""
    if path in SESSION.staged:
        return SESSION.staged[path]
    text = disk_text(path)
    if text is None:
        raise EditError(f"{display(path)}: no such file")
    return text


def stage(path: str, text: str) -> None:
    if not inside_worktree(path):
        raise EditError(f"{path}: write outside the worktree refused")
    SESSION.original.setdefault(path, disk_text(path))
    SESSION.staged[path] = text


def changed() -> dict[str, str]:
    """The staged files whose text differs from the disk's."""
    return {p: t for p, t in SESSION.staged.items() if t != SESSION.original.get(p)}


# --- files -------------------------------------------------------------------------------------------------------

@api("read(p) -> str", "the text of a file (staged text if this script wrote it)")
def read(p: str) -> str:
    return staged_text(absolute(p))


@api("lines(p) -> [str]", "its lines, without line ends")
def lines(p: str) -> list[str]:
    return [ln.removesuffix("\r") for ln in read(p).removesuffix("\n").split("\n")]


@api("write(p, text)", "stage a whole file (creates it when new)")
def write(p: str, text: str) -> None:
    stage(absolute(p), text)


@api("append(p, text)", "stage text at the end of a file (a missing final newline is added first)")
def append(p: str, text: str) -> None:
    old = read(p)
    write(p, old + ("" if not old or old.endswith("\n") else "\n") + text)


@api("files(glob) -> [str]", "repository-relative paths matching a glob (`**` recurses), sorted")
def files(pattern: str) -> list[str]:
    found = globmod.glob(os.path.join(ROOT, pattern), recursive=True)
    return sorted(display(p) for p in found if os.path.isfile(p))


# --- edits -------------------------------------------------------------------------------------------------------

@api("sub(p, old, new, n=1)", "replace literal text: exactly n occurrences (n=None: all, at least one)")
def sub(p: str, old: str, new: str, n: int | None = 1) -> int:
    path = absolute(p)
    text, _, count = edit.replace_literal(staged_text(path), old, new, p, n, "add context to make it unique, or pass n=None")
    stage(path, text)
    return count


@api("resub(p, regex, repl, n=1)", "the same for a regular expression (`re.sub` replacement syntax)")
def resub(p: str, pattern: str, repl: str, n: int | None = 1) -> int:
    path = absolute(p)
    text = staged_text(path)
    compiled = re.compile(pattern, re.M)
    count = len(compiled.findall(text))
    if count == 0:
        raise EditError(f"{p}: pattern not found ({edit.closest_line(text, pattern)})")
    if n is not None and count != n:
        raise EditError(f"{p}: pattern matches {count} times, expected {n}")
    stage(path, compiled.sub(repl, text))
    return count


def split_lines(text: str) -> tuple[list[str], str]:
    eol = "\r\n" if "\r\n" in text else "\n"
    return text.split(eol), eol


def insert_lines(p: str, anchor: str, new: str, after: bool) -> None:
    """Whole lines `new` before or after the one line that holds `anchor` (found once, as by `sub`)."""
    path = absolute(p)
    text = staged_text(path)
    anchor = edit.match_eol(text, anchor)
    offset = edit.locate(text, anchor, p, 1, "add context to make it unique")[0]
    row = text.count("\n", 0, offset + (max(len(anchor.rstrip("\r\n")), 1) if after else 0))
    body, eol = split_lines(text)
    at = row + 1 if after else row
    body[at:at] = new.removesuffix("\n").replace("\r\n", "\n").split("\n")
    stage(path, eol.join(body))


@api("insert_after(p, anchor, text)", "text as whole lines after the line holding anchor (found once)")
def insert_after(p: str, anchor: str, text: str) -> None:
    insert_lines(p, anchor, text, after=True)


@api("insert_before(p, anchor, text)", "the same, before that line")
def insert_before(p: str, anchor: str, text: str) -> None:
    insert_lines(p, anchor, text, after=False)


@api("delete(p, old, n=1)", "remove literal text (as `sub` with an empty replacement)")
def delete(p: str, old: str, n: int | None = 1) -> int:
    return sub(p, old, "", n)


def range_holds(held: str, expect: str) -> bool:
    """`expect` with a newline is the whole range's text; without one, text the range's first line contains."""
    if "\n" in expect.removesuffix("\n"):
        return held == expect.removesuffix("\n")
    return expect in held.split("\n", 1)[0]


@api("replace_lines(p, start, end, text, expect=None)",
     "replace lines start..end (1-based, inclusive); expect: text the first replaced line must contain (with a "
     "newline: the exact text of the whole range), a guard against a stale line number")
def replace_lines(p: str, start: int, end: int, text: str, expect: str | None = None) -> None:
    path = absolute(p)
    body, eol = split_lines(staged_text(path))
    final_newline = body and body[-1] == ""
    count = len(body) - 1 if final_newline else len(body)
    if not 1 <= start <= end <= count:
        raise EditError(f"{p}: lines {start}-{end} are outside the file's {count} lines")
    held = "\n".join(body[start - 1:end]).replace("\r", "")
    if expect is not None and not range_holds(held, expect):
        raise EditError(f"{p}: lines {start}-{end} hold {held[:100]!r}, not the expected text")
    body[start - 1:end] = text.removesuffix("\n").replace("\r\n", "\n").split("\n") if text else []
    stage(path, eol.join(body))


@api("sub_all(paths, old, new) -> {path: n}", "replace everywhere in each path; at least one match overall")
def sub_all(paths, old: str, new: str) -> dict[str, int]:
    paths = list(paths)
    done: dict[str, int] = {}
    for p in paths:
        path = absolute(p)
        if edit.match_eol(staged_text(path), old) in staged_text(path):
            done[p] = sub(p, old, new, None)
    if not done:
        raise EditError(f"sub_all: OLD not found in any of the {len(paths)} files")
    return done


# --- declarations ------------------------------------------------------------------------------------------------

def find_decl(p: str, name: str):
    text = read(p)
    entries = [e for e in entries_of(p, lines(p), consts=True) if e.name == name]
    if not entries:
        known = sorted({e.name for e in entries_of(p, lines(p), consts=True) if e.name})
        near = difflib.get_close_matches(name, known, n=3)
        raise EditError(f"{p}: no declaration `{name}`" + (f" (closest: {', '.join(near)})" if near else ""))
    if len(entries) > 1:
        raise EditError(f"{p}: `{name}` is declared {len(entries)} times (lines "
                        f"{', '.join(str(e.start) for e in entries[:8])})")
    return entries[0]


@api("decl(p, name) -> (start, end, text)", "the one declaration called name (lines 1-based, text from its first line)")
def decl(p: str, name: str) -> tuple[int, int, str]:
    entry = find_decl(p, name)
    return entry.start, entry.end, "\n".join(lines(p)[entry.start - 1:entry.end])


@api("replace_decl(p, name, text)", "replace the declaration's lines (the doc comment above stays)")
def replace_decl(p: str, name: str, text: str) -> None:
    entry = find_decl(p, name)
    replace_lines(p, entry.start, entry.end, text)


@api("insert_after_decl(p, name, text)", "text after the declaration, separated by a blank line")
def insert_after_decl(p: str, name: str, text: str) -> None:
    entry = find_decl(p, name)
    body, eol = split_lines(read(p))
    after = [""] if entry.end < len(body) and body[entry.end].strip() else []  # keep it apart from a directly following declaration
    body[entry.end:entry.end] = [""] + text.strip("\n").replace("\r\n", "\n").split("\n") + after
    write(p, eol.join(body))


# --- search (data, nothing printed; staged text is searched too) ----------------------------------------------------

def in_paths(rel: str, paths) -> bool:
    return not paths or any(rel == p or rel.startswith(p.rstrip("/") + "/") or fnmatch.fnmatch(rel, p) or
                            fnmatch.fnmatch(os.path.basename(rel), p) for p in paths)


def search(flags: list[str], pattern: str, paths: list[str]) -> list[tuple[str, int, str]]:
    staged = {display(p): t for p, t in SESSION.staged.items()}
    hits = [(f, n, t) for f, rows in nav.git_grep_hits(flags, pattern, paths or ["."]).items() if f not in staged
            for n, t in rows]
    body = re.escape(pattern) if "-F" in flags else pattern
    regex = re.compile(rf"(?<!\w)(?:{body})(?!\w)" if "-w" in flags else body, re.I if "-i" in flags else 0)
    for rel, text in staged.items():
        if in_paths(rel, paths):
            hits += [(rel, n, t) for n, t in enumerate(text.split("\n"), 1) if regex.search(t)]
    return sorted(hits)


@api("grep(regex, *paths) -> [(path, line, text)]", "git-grep hits (extended regex; default charmc std tests tools examples docs)")
def grep(regex: str, *paths: str) -> list[tuple[str, int, str]]:
    return search(["-E"], regex, list(paths) or nav.DEFAULT_SEARCH_PATHS + ["docs"])


@api("uses(name, *paths) -> [(path, line, text)]", "whole-word uses of name in tracked *.charmi and *.py")
def uses(name: str, *paths: str) -> list[tuple[str, int, str]]:
    return search(["-w", "-F"], name, list(paths) or list(nav.SOURCE_GLOBS))


@api("sym(name, *paths) -> [(path, start, end, text)]", "the definitions of name")
def sym(name: str, *paths: str) -> list[tuple[str, int, int, str]]:
    found = []
    for path, line, _ in nav.definition_hits(ROOT, nav.definition_pattern(name), list(paths)):
        entry = next((e for e in entries_of(path, lines(path), consts=True) if e.start == line), None)
        if entry:
            found.append((path, entry.start, entry.end, entry.text.strip()))
    return found


@api("outline(p) -> [(start, end, text)]", "the declarations (or headings) of a file")
def outline(p: str) -> list[tuple[int, int, str]]:
    return [(e.start, e.end, e.text.strip()) for e in entries_of(p, lines(p), consts=True)]


# --- language server (one per package, started on first use, fed the staged text) -----------------------------------

def server_for(path: str) -> lspq.Server:
    root = lspq.package_root(path, ROOT)
    if root not in SESSION.servers:
        server, note = lspq.start(ROOT, path, lspq.IMMEDIATE_DIAGNOSTICS)
        if not server:
            raise EditError(f"language server: {note}")
        SESSION.servers[root] = server
    return SESSION.servers[root]


def synced(p: str) -> tuple[lspq.Server, str]:
    """The server for `p`, with `p` and every staged .charmi file at their staged text; and the absolute path."""
    path = absolute(p)
    server = server_for(path)
    for other in {path, *(q for q in SESSION.staged if q.endswith(".charmi"))}:
        server.sync(other, staged_text(other))
    return server, path


def column(p: str, line: int, word) -> int:
    """The 1-based UTF-16 column of `word` (a name, or an int column) on line `line` of `p`."""
    if isinstance(word, int):
        return word
    text = lines(p)[line - 1]
    found = [m for m in IDENT.finditer(text) if m.group(0) == word]
    if not found:
        raise EditError(f"{p}:{line}: `{word}` is not on the line: {text.strip()[:100]}")
    return lspq.utf16_col(text, found[0].start())


def ask(p: str, method: str, line: int, word, params: dict | None = None):
    server, path = synced(p)
    col = column(p, line, word)
    request = {"textDocument": {"uri": "file://" + path}, "position": {"line": line - 1, "character": col - 1}}
    try:
        mark = len(server.logs)
        result = server.request(method, {**request, **(params or {})}, raise_errors=True)
        SESSION.request_logs = server.logs[mark:]
        return result
    except lspq.ServerError as e:
        raise EditError(f"{p}:{line}: {method}: {e}")
    except lspq.NoAnswer as e:
        raise EditError(f"language server: {e}")


@api("hover(p, line, word) -> [str]", "the types and signature of word on a line (or an int column)")
def hover(p: str, line: int, word) -> list[str]:
    return lspq.hover_text(ask(p, "textDocument/hover", line, word), ROOT)


def locations(found) -> list[tuple[str, int, int]]:
    return [(display(path_of_uri(loc["uri"])), loc["range"]["start"]["line"] + 1,
             loc["range"]["start"]["character"] + 1) for loc in found or []]


@api("defn(p, line, word) -> [(path, line, col)]", "where the name is defined")
def defn(p: str, line: int, word) -> list[tuple[str, int, int]]:
    return locations(ask(p, "textDocument/definition", line, word))


@api("refs(p, line, word) -> [(path, line, col)]", "every reference to the name, declaration included")
def refs(p: str, line: int, word) -> list[tuple[str, int, int]]:
    return locations(ask(p, "textDocument/references", line, word, {"context": {"includeDeclaration": True}}))


@api("diagnostics(*paths) -> [str]", "file-local diagnostics `path:line code message` (default: the staged .charmi)")
def diagnostics(*paths: str) -> list[str]:
    out = []
    for p in paths or [display(q) for q in changed() if q.endswith(".charmi")]:
        server, path = synced(p)
        try:
            published = server.diagnostics([path])[path]
        except lspq.NoAnswer as e:
            raise EditError(f"language server: {e}")
        out += [lspq.diagnostic_line(ROOT, path, d) for d in published]
    return out


def path_of_uri(uri: str) -> str:
    return os.path.realpath(urllib.parse.unquote(uri.removeprefix("file://")))


def apply_workspace_edit(workspace_edit: dict) -> None:
    """Stage a WorkspaceEdit: every file's new text is computed first, so a bad edit stages nothing."""
    per_uri = {u: list(e) for u, e in (workspace_edit.get("changes") or {}).items()}
    for change in workspace_edit.get("documentChanges") or []:
        per_uri.setdefault(change["textDocument"]["uri"], []).extend(change["edits"])
    new_texts = {}
    for uri, edits in per_uri.items():
        path = path_of_uri(uri)
        try:
            new_texts[path] = lspq.apply_text_edits(staged_text(path), edits)
        except ValueError as e:
            raise EditError(f"{display(path)}: {e}")
    for path, text in new_texts.items():
        stage(path, text)


@api("fix(p, line, title=None)", "apply the quick fix on a line whose title contains `title` (the only one if None)")
def fix(p: str, line: int, title: str | None = None) -> str:
    server, path = synced(p)
    try:
        published = server.diagnostics([path])[path]
        text = lines(p)[line - 1]
        span = {"start": {"line": line - 1, "character": 0}, "end": {"line": line - 1, "character": len(text.encode("utf-16-le")) // 2}}
        here = [d for d in published if d["range"]["start"]["line"] == line - 1]
        actions = server.request("textDocument/codeAction", {"textDocument": {"uri": "file://" + path}, "range": span,
                                                              "context": {"diagnostics": here}}, raise_errors=True)
    except (lspq.ServerError, lspq.NoAnswer) as e:
        raise EditError(f"language server: {e}")
    fixes = [a for a in actions or [] if a.get("edit") and a.get("kind", "quickfix").startswith("quickfix")]
    if title is not None:
        fixes = [a for a in fixes if title.lower() in a["title"].lower()]
    if len(fixes) != 1:
        titles = [a["title"] for a in actions or []]
        raise EditError(f"{p}:{line}: {len(fixes)} quick fixes match" + (f" (offered: {'; '.join(titles)})" if titles else
                                                                         " (the server offers none here)"))
    apply_workspace_edit(fixes[0]["edit"])
    return fixes[0]["title"]


FMT_HANG_SECONDS = 120  # stops a hung formatter only


def formatted(compiler: str, text: str, p: str) -> str:
    """`text` through `charmc fmt -` (formatted text on stdout, diagnostics on stderr); a formatter error raises
    EditError with its first error line.  Line endings are kept as the formatter wrote them."""
    try:
        done = subprocess.run([compiler, "fmt", "-"], input=text.encode(), capture_output=True, check=False,
                              timeout=FMT_HANG_SECONDS)
    except subprocess.TimeoutExpired:
        raise EditError(f"{p}: formatting: the formatter hung (over {FMT_HANG_SECONDS} s)") from None
    except OSError as e:
        raise EditError(f"{p}: formatting: cannot run {compiler}: {e}") from None
    if done.returncode != 0:
        lines = [line for line in done.stderr.decode(errors="replace").splitlines() if line.strip()]
        first = next((line for line in lines if line.startswith("error")), lines[0] if lines else "")
        raise EditError(f"{p}: formatting: {first or f'charmc fmt exited {done.returncode}'}")
    return done.stdout.decode()


@api("fmt(*paths)", "format .charmi files with `charmc fmt -`, on the staged text")
def fmt(*paths: str) -> None:
    compiler = pick_compiler(_ROOT)[0] if paths else ""
    if paths and not compiler:
        raise EditError("formatting: no compiler built (./x dev)")
    for p in paths:
        path = absolute(p)
        if not path.endswith(".charmi"):
            raise EditError(f"{p}: formatting: not a Charmi file")
        text = staged_text(path)
        result = formatted(compiler, text, p)
        if result != text:
            stage(path, result)


@api("rename(p, line, old, new) -> {path: n}", "rename the symbol `old` on that line in every file that references it")
def rename(p: str, line: int, old: str, new: str) -> dict[str, int]:
    if not IDENT.fullmatch(new):
        raise EditError(f"rename: `{new}` is not an identifier")
    # prepareRename refuses what the server cannot rename (macro tokens, extern, another module's name)
    if not ask(p, "textDocument/prepareRename", line, old):
        raise EditError(f"{p}:{line}: `{old}` cannot be renamed here")
    result = ask(p, "textDocument/references", line, old, {"context": {"includeDeclaration": True}})
    partial = [m for m in SESSION.request_logs if PARTIAL_RESULT in m]
    if partial:
        raise EditError(f"rename `{old}` refused, the references are incomplete ({partial[0]})")
    if not result:
        raise EditError(f"{p}:{line}: no references to `{old}` found")
    per_file: dict[str, list[dict]] = {}
    for loc in result:
        target = path_of_uri(loc["uri"])
        text = staged_text(target)
        span = loc["range"]
        starts = [0] + [i + 1 for i, c in enumerate(text) if c == "\n"]
        begin, end = (lspq.text_offset(text, span[side], starts) for side in ("start", "end"))
        if text[begin:end] != old:
            raise EditError(f"rename `{old}` refused: {display(target)}:{span['start']['line'] + 1} holds "
                            f"`{text[begin:end]}` there, a macro-generated name")
        if not any(e["range"] == span for e in per_file.get(target, [])):  # a server may list a reference twice
            per_file.setdefault(target, []).append({"range": span, "newText": new})
    apply_workspace_edit({"changes": {"file://" + urllib.parse.quote(t): edits for t, edits in per_file.items()}})
    return {display(t): len(edits) for t, edits in per_file.items()}


# --- run and output ----------------------------------------------------------------------------------------------

@api("sh(cmd) -> (code, output)", "run a shell command in charmi.slice at the repository root (it sees the files on disk, not staged text)")
def sh(cmd: str) -> tuple[int, str]:
    done = subprocess.run([*scope.scope_prefix(), "bash", "-c", cmd], cwd=ROOT, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace", timeout=SH_SECONDS, check=False)
    return done.returncode, done.stdout


@api("show(x)", "print any value (pformat), capped like print: 60 lines, the rest in a build/q log")
def show(value) -> None:
    SESSION.print(value if isinstance(value, str) else pprint.pformat(value, width=110))


def namespace() -> dict:
    return {fn.__name__: fn for _, _, fn in API} | {"EditError": EditError, "ROOT": ROOT, "re": re, "os": os}


def help_text(example: str) -> str:
    rows = [f"  {sig.ljust(48)}{summary}" for sig, summary, _ in API]
    return "\n".join([
        "usage: ./x py [--dry] [-c|--check] 'CODE' | FILE.py [ARGS...] | (CODE on stdin)",
        "Python with checked edits, one transaction: files are written only if the whole script succeeds;",
        "an exception prints one line (script line + message), exits 1 and writes nothing.  Writes outside the",
        "worktree are refused (by the helpers: `sh` and `os` act on the disk at once, also under --dry).  --dry: print the diff,",
        "write nothing.  -c: then check every changed .charmi.  `word` arguments name the first whole-word match on the line.",
        "Globals: ARGS (the script's arguments), re, os, EditError, ROOT, and:", *rows, "", "Example:", example,
    ]) + "\n"
