"""``charmi0 audit``: every ``unsafe`` and the FFI surface of a program
(spec 7.1, 7.2, 6.4 "unsafe in expanded code is attributed to the macro
definition for audit"; phase 7b, decisions D-430..D-440; docs/internals.md
"Audit").

::

    python -m charmi0 audit [FILE|DIR|std] [--format=human|json] [--target TRIPLE] [--deny-unsafe]
                            [--require-safety] [--no-tests] [--include-std] [--stdlib DIR] [-I DIR]...
                            [--link-arg FLAG]... [--package-cache DIR] [--error-format=human|short]

What is audited (``select_target``, the same programs ``charmi0 test``
builds): a FILE and the modules it imports; a DIR holding ``charmi.toml``
(or no argument inside a package): the package's own source roots and its
``tests/`` directory, with their imports (dependencies, ``std``); the word
``std``: the standard library, every module of it.  Only the front end
runs (project, parse, resolve, sema): no CIR, no checkers, no code
generation, no LLVM, no ``main`` required.  ``test`` blocks are checked
(unless ``--no-tests``); compile errors are printed to stderr as usual and
the exit status is 1.

The result (``Report``) holds

* ``sites``: one ``unsafe`` block or ``unsafe fn`` per (span, macro origin)
  -- ``hir.unsafe_sites`` over the run-time instances, the generic
  pre-checks and the comptime-only functions, so a generic with three
  instances is one site with ``instances: 3`` -- plus, from an AST walk of
  every file of the program, each ``unsafe`` the HIR never saw
  (an uninstantiated generic, an untaken ``comptime if``) as ``checked:
  false``;
* ``ffi``: the externs, ``@link``s, ``@export``s, linker arguments
  (``[build] link_args`` of every package, ``--link-arg``) and the std
  ``@send`` / ``@sync`` overrides;
* ``groups``: the packages of the build (the root's own roots and
  ``tests/``, each dependency, ``[source] path`` roots, ``-I`` roots,
  ``std``) with the counts of the above;
* ``violations``: D010 (``--deny-unsafe``: a site outside
  ``[audit] allow_unsafe``) and D011 (``--require-safety``, the default for
  ``std``: no ``// SAFETY:`` comment).

The policy and the SAFETY rule are in decisions D-434..D-436.  Exit status
0 clean, 1 compile errors or violations, 2 usage or internal errors.
"""

from __future__ import annotations

import bisect
import json
import os
import sys

from . import ast
from . import driver
from . import hir
from . import macros
from . import project
from . import resolve
from . import testrun
from .diagnostics import Diagnostics, SourceFile, Span
from .lexer import Token, TriviaSink, lex

AUDIT_USAGE = """\
usage: python -m charmi0 audit [FILE|DIR|std] [options]

  audit [FILE|DIR|std] [--format=human|json] [--target TRIPLE] [--deny-unsafe] [--require-safety]
        [--no-tests] [--include-std] [--stdlib DIR] [-I DIR]... [--link-arg FLAG]...
        [--package-cache DIR] [--error-format=human|short]
      list every `unsafe` block and `unsafe fn` (macro-made ones at the macro call, attributed to the
      macro's definition) and the FFI surface (extern fns, @link, @export, linker arguments, std
      @send/@sync overrides) of FILE's program, of the package in DIR (default: the package around
      the current directory: its source roots and tests/), or of the standard library (`std`),
      grouped by package.  Only the front end runs; the `test` blocks are checked unless --no-tests.
      --format=json writes one JSON document to stdout ({"version":1,"ok":..,"groups":..,"sites":..,
      "ffi":..,"violations":..}); on compile errors the diagnostics go to stderr and the document has
      "ok": false and empty lists.  --include-std also lists the standard library's own sites (the
      default: counts only; always listed for `audit std`).
      --deny-unsafe: an `unsafe` outside `[audit] allow_unsafe` of charmi.toml (default ["std"]) is D010.
      --require-safety: an `unsafe` without a `// SAFETY:` comment is D011 (the default for `std`).

exit status: 0 clean, 1 compile errors or violations, 2 usage or internal errors
"""


class UsageError(Exception):
    pass


# ---------------------------------------------------------------------------
# The command line


class AuditArgs:
    """The parsed command line.  ``stdlib``, ``search_paths``, ``files`` are
    read by ``testrun.select_targets`` too."""

    def __init__(self) -> None:
        self.files: list[str] = []
        self.fmt = "human"
        self.target: str | None = None
        self.target_info: object = None
        self.deny_unsafe = False
        self.require_safety = False
        self.no_tests = False
        self.include_std = False
        self.stdlib: str | None = None
        self.search_paths: list[str] = []
        self.link_args: list[str] = []
        self.package_cache: str | None = None
        self.error_format = "human"
        self.help = False


def take(argv: list[str], i: int, flag: str) -> str:
    if i + 1 >= len(argv):
        raise UsageError(f"`{flag}` needs a value")
    return argv[i + 1]


def parse_args(argv: list[str]) -> AuditArgs:
    args = AuditArgs()
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "-h" or a == "--help":
            args.help = True
        elif a == "--format" or a.startswith("--format="):
            if a == "--format":
                args.fmt = take(argv, i, a)
                i += 1
            else:
                args.fmt = a[len("--format="):]
        elif a == "--error-format" or a.startswith("--error-format="):
            if a == "--error-format":
                args.error_format = take(argv, i, a)
                i += 1
            else:
                args.error_format = a[len("--error-format="):]
        elif a == "--target" or a.startswith("--target="):
            if a == "--target":
                args.target = take(argv, i, a).strip()
                i += 1
            else:
                args.target = a[len("--target="):].strip()
        elif a == "--deny-unsafe":
            args.deny_unsafe = True
        elif a == "--require-safety":
            args.require_safety = True
        elif a == "--no-tests":
            args.no_tests = True
        elif a == "--include-std":
            args.include_std = True
        elif a == "--stdlib" or a.startswith("--stdlib="):
            if a == "--stdlib":
                args.stdlib = take(argv, i, a)
                i += 1
            else:
                args.stdlib = a[len("--stdlib="):]
        elif a == "--package-cache" or a.startswith("--package-cache="):
            if a == "--package-cache":
                args.package_cache = take(argv, i, a)
                i += 1
            else:
                args.package_cache = a[len("--package-cache="):]
        elif a == "--link-arg" or (a.startswith("--link-arg=") and len(a) > len("--link-arg=")):
            if a == "--link-arg":
                args.link_args.append(take(argv, i, a))
                i += 1
            else:
                args.link_args.append(a[len("--link-arg="):])
        elif a == "-I" or a == "--path":
            args.search_paths.append(take(argv, i, a))
            i += 1
        elif a.startswith("-I") and len(a) > 2:
            args.search_paths.append(a[2:])
        elif a.startswith("--path="):
            args.search_paths.append(a[len("--path="):])
        elif a.startswith("-") and a != "-":
            raise UsageError(f"unknown option `{a}`")
        else:
            args.files.append(a)
        i += 1
    if args.help:
        return args
    if args.fmt != "human" and args.fmt != "json":
        raise UsageError(f"invalid --format `{args.fmt}` (expected human or json)")
    if args.error_format != "human" and args.error_format != "short":
        raise UsageError(f"invalid --error-format `{args.error_format}` (expected human or short)")
    if args.target is not None and args.target == "":
        raise UsageError("`--target` needs a triple")
    if args.stdlib is not None and args.stdlib == "":
        raise UsageError("`--stdlib` needs a directory")
    if args.package_cache is not None and args.package_cache == "":
        raise UsageError("`--package-cache` needs a directory")
    for d in args.search_paths:
        if d == "":
            raise UsageError("`-I` / `--path` needs a directory")
        if not os.path.isdir(d):
            raise UsageError(f"`-I` / `--path` directory `{d}` does not exist")
    if args.stdlib is not None and not os.path.isdir(args.stdlib):
        raise UsageError(f"`--stdlib` directory `{args.stdlib}` does not exist")
    if len(args.files) > 1:
        raise UsageError("`audit` takes one FILE, DIR or `std`")
    if args.target is not None:
        from . import targets
        try:
            args.target_info = targets.resolve_target(args.target, None, None)
        except targets.TargetError as exc:
            raise UsageError(str(exc))
    return args


# ---------------------------------------------------------------------------
# The result


class Group:
    """One package of the build (D-435): ``key`` "root" / "path" / "cli" /
    "std" / "dep:NAME", ``kind`` "root" / "path" / "cli" / "std" /
    "dependency"; ``package`` the allow-list name of a dependency (its name,
    ``std``), else ""."""

    def __init__(self, key: str, kind: str, package: str):
        self.key = key
        self.kind = kind
        self.package = package
        self.name: str | None = None  # [package] name
        self.version: str | None = None
        self.source: str | None = None
        self.commit: str | None = None
        self.hash: str | None = None
        self.blocks = 0
        self.fns = 0
        self.macro_made = 0
        self.unchecked = 0
        self.externs = 0
        self.links = 0
        self.exports = 0
        self.overrides = 0
        self.link_args = 0
        self.missing_safety = 0


class Site:
    """One ``unsafe`` block or ``unsafe fn``; see the module docstring."""

    def __init__(self, kind: str, file: str, line: int, col: int, function: str, module: str, group: str):
        self.kind = kind
        self.file = file
        self.line = line
        self.col = col
        self.function = function
        self.module = module
        self.group = group
        self.macro: dict | None = None
        self.safety = False
        self.instances = 0
        self.copies = 1  # blocks one expansion made at this span
        self.checked = True
        self.test = False
        self.comptime = False
        # Where the `unsafe` keyword is (the line the SAFETY comment is
        # looked for around): the file and the offset of the keyword.
        self.keyword_file: SourceFile | None = None
        self.keyword_start = 0
        self.stmt_start = -1  # offset of the statement holding it (-1: unknown)
        self.rank = 0  # the position of its group in the report

    def sort_key(self) -> tuple:
        macro = ""
        if self.macro is not None:
            macro = self.macro["name"]
        return (self.rank, self.file, self.line, self.col, self.kind, self.function, macro)

    def to_json(self) -> dict:
        return {"kind": self.kind, "file": self.file, "line": self.line, "col": self.col,
                "function": self.function, "module": self.module, "group": self.group, "macro": self.macro,
                "safety": self.safety, "instances": self.instances, "copies": self.copies, "checked": self.checked, "test": self.test,
                "comptime": self.comptime}


class FfiEntry:
    """One item of the FFI surface: ``kind`` "extern" / "link" / "export" /
    "link_arg" / "send_override" / "sync_override"; ``file`` / ``line`` /
    ``col`` None / 0 for a ``--link-arg``."""

    def __init__(self, kind: str, file: str | None, line: int, col: int, name: str, module: str, group: str):
        self.kind = kind
        self.file = file
        self.line = line
        self.col = col
        self.name = name
        self.module = module
        self.group = group
        self.extra: dict = {}
        self.generated = ""
        self.macro: dict | None = None  # as for a Site: the macro that made it
        self.rank = 0

    def sort_key(self) -> tuple:
        f = ""
        if self.file is not None:
            f = self.file
        has = 0 if self.file is not None else 1
        return (self.rank, has, f, self.line, self.col, self.kind, self.name)

    def to_json(self) -> dict:
        out: dict = {"kind": self.kind, "file": self.file, "line": self.line, "col": self.col, "name": self.name,
                     "module": self.module, "group": self.group}
        for k in self.extra:
            out[k] = self.extra[k]
        out["macro"] = self.macro
        out["generated"] = self.generated if self.generated != "" else None
        return out


class Violation:
    def __init__(self, code: str, site: Site, message: str):
        self.code = code
        self.site = site
        self.message = message

    def to_json(self) -> dict:
        s = self.site
        return {"code": self.code, "file": s.file, "line": s.line, "col": s.col, "message": self.message,
                "group": s.group, "module": s.module, "function": s.function}


class Report:
    def __init__(self) -> None:
        self.ok = True
        self.groups: list[Group] = []
        self.sites: list[Site] = []
        self.ffi: list[FfiEntry] = []
        self.violations: list[Violation] = []
        self.listed_std = False


# ---------------------------------------------------------------------------
# The AST walk: enclosing functions, tests, comptime items, unsafe nodes


class Scope:
    """A region of a file the audit names sites by: a function, a test, a
    constant, a ``comptime`` item or block.  ``name`` is the qualified
    declared name (``Ticket.redeem``, ``List.push``; the generic's, never an
    instance's), ``test``: inside a ``test`` block, ``comptime``: lexically
    inside a ``comptime`` item or block or a constant's initializer,
    ``evaluated``: such a region of the module level, which the compiler
    always evaluates (so an ``unsafe`` in it is checked without HIR)."""

    def __init__(self, start: int, end: int, name: str, test: bool, comptime: bool, evaluated: bool, parent: int,
                 name_start: int = -1):
        self.start = start
        self.name_start = name_start  # the offset of a function's name (-1: none)
        self.end = end
        self.name = name
        self.test = test
        self.comptime = comptime
        self.evaluated = evaluated
        self.parent = parent


class AstSite:
    """An ``unsafe`` block / ``unsafe fn`` of the parsed file: its key span
    (the block, or the fn's name), the keyword's offset and its scope."""

    def __init__(self, kind: str, start: int, end: int, keyword: int, scope: int, stmt: int = -1):
        self.kind = kind
        self.start = start
        self.end = end
        self.keyword = keyword
        self.scope = scope
        # The offset where the innermost statement (or item) holding it
        # starts: a `// SAFETY:` comment above the statement counts, so a
        # formatter breaking the line cannot move the `unsafe` out of it.
        self.stmt = stmt


class Template:
    """An `unsafe` keyword written in a ``quote`` (a macro's template): its
    offset, ``kind`` ("block" / "fn") and the macro function's scope."""

    def __init__(self, keyword: int, kind: str, scope: int):
        self.keyword = keyword
        self.kind = kind
        self.scope = scope


class FileIndex:
    def __init__(self, file: SourceFile):
        self.file = file
        self.scopes: list[Scope] = []
        self.sites: list[AstSite] = []
        self.templates: list[Template] = []
        self.by_key: dict[tuple[str, int, int], AstSite] = {}
        self.order: list[int] = []  # scope indexes sorted by (start, -end)
        self.starts: list[int] = []

    def finish(self) -> None:
        idx = list(range(len(self.scopes)))
        idx.sort(key=self.scope_order)
        self.order = idx
        self.starts = [self.scopes[k].start for k in idx]
        for a in self.sites:
            self.by_key[(a.kind, a.start, a.end)] = a

    def scope_order(self, k: int) -> tuple:
        s = self.scopes[k]
        return (s.start, -s.end, k)

    def scope_at(self, offset: int) -> int:
        """The innermost scope holding ``offset``, or -1.  Scopes nest, so
        the last scope starting at or before ``offset`` is the innermost
        candidate; if it ended already, its ancestors are tried."""
        pos = bisect.bisect_right(self.starts, offset) - 1
        if pos < 0:
            return -1
        k = self.order[pos]
        while k >= 0:
            s = self.scopes[k]
            if s.start <= offset < s.end:
                return k
            k = s.parent
        return -1


class GroupOrder:
    """Sorts groups: the root, ``[source] path``, ``-I``, dependencies by
    name, ``std``."""

    def __init__(self, order: dict[str, int]):
        self.order = order

    def key(self, g: Group) -> tuple:
        return (self.order[g.kind], g.key)


def template_order(t: Template) -> int:
    return t.keyword


def qualify(parent: str, name: str) -> str:
    if parent == "":
        return name
    return parent + "." + name


def scan_quote(fi: FileIndex, parts: list[ast.QuotePart], scope: int) -> None:
    """Record each `unsafe` keyword a ``quote`` template writes, with what
    follows it (a brace group: a block; ``fn``: a function), iteratively."""
    work: list[list[ast.QuotePart]] = [parts]
    while len(work) > 0:
        cur = work.pop()
        i = 0
        while i < len(cur):
            part = cur[i]
            if isinstance(part, ast.QuoteTok):
                tok = part.tok
                if isinstance(tok, Token) and tok.kind == "kw" and tok.text == "unsafe":
                    kind = "block"
                    if i + 1 < len(cur):
                        nxt = cur[i + 1]
                        if isinstance(nxt, ast.QuoteTok) and isinstance(nxt.tok, Token) and nxt.tok.text == "fn":
                            kind = "fn"
                    fi.templates.append(Template(tok.span.start, kind, scope))
            elif isinstance(part, ast.QuoteGroup):
                work.append(part.parts)
            elif isinstance(part, ast.QuoteRepeat):
                work.append(part.parts)
            i += 1


def index_module(module: ast.Module, tests: bool = True) -> FileIndex:
    """Walk ``module`` once (iteratively, each node once) and record its
    scopes and ``unsafe`` nodes.  Nodes made by a macro expansion are
    skipped: the HIR has them.  Without ``tests`` (``--no-tests``) the
    ``test`` blocks are not walked."""
    fi = FileIndex(module.span.file)
    seen: set[int] = set()
    signatures: set[int] = set()  # the bodiless FnDecls of interfaces
    stack: list[tuple[ast.Node, int, int]] = []
    k = len(module.items) - 1
    while k >= 0:
        stack.append((module.items[k], -1, module.items[k].span.start))
        k -= 1
    while len(stack) > 0:
        node, parent, stmt = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if node.span.expansion is not None:
            continue
        scope = parent
        pscope: Scope | None = None
        pname = ""
        ptest = False
        if parent >= 0:
            pscope = fi.scopes[parent]
            pname = pscope.name
            ptest = pscope.test
        if isinstance(node, ast.FnDecl):
            if node.macro_origin is not None:
                continue
            comptime = pscope is not None and pscope.comptime
            fi.scopes.append(Scope(node.span.start, node.span.end, qualify(pname, node.name), ptest, comptime,
                                   False, parent, node.name_span.start))
            scope = len(fi.scopes) - 1
            # A bodiless signature of an interface defines no code (a bodiless
            # `unsafe fn` elsewhere is an intrinsic or an extern: listed).
            if node.unsafe_span is not None and id(node) not in signatures:
                fi.sites.append(AstSite("fn", node.name_span.start, node.name_span.end, node.unsafe_span.start,
                                        scope, stmt))
        elif isinstance(node, ast.TestDecl):
            if not tests:
                continue
            fi.scopes.append(Scope(node.span.start, node.span.end, 'test "' + node.name + '"', True, False, False,
                                   parent))
            scope = len(fi.scopes) - 1
        elif isinstance(node, ast.ConstDecl):
            evaluated = parent < 0 or (pscope is not None and pscope.evaluated)
            # `const T = struct { .. }` declares a type: its methods are
            # run-time code, so the declaration is comptime only when its
            # parent is (a value initializer is always evaluated).
            comptime = True
            if isinstance(node.value, (ast.StructType, ast.EnumType, ast.UnionType, ast.InterfaceType)):
                comptime = pscope is not None and pscope.comptime
            fi.scopes.append(Scope(node.span.start, node.span.end, qualify(pname, node.name), ptest, comptime,
                                   evaluated, parent))
            scope = len(fi.scopes) - 1
        elif isinstance(node, ast.ComptimeItem):
            evaluated = parent < 0 or (pscope is not None and pscope.evaluated)
            fi.scopes.append(Scope(node.span.start, node.span.end, pname, False, True, evaluated, parent))
            scope = len(fi.scopes) - 1
        elif isinstance(node, ast.Block):
            if node.is_comptime:
                evaluated = pscope is not None and pscope.evaluated
                fi.scopes.append(Scope(node.span.start, node.span.end, pname, ptest, True, evaluated, parent))
                scope = len(fi.scopes) - 1
            if node.is_unsafe and node.macro_origin is None:
                fi.sites.append(AstSite("block", node.span.start, node.span.end, node.span.start, scope, stmt))
        if isinstance(node, ast.InterfaceType):
            for d in node.decls:
                if isinstance(d, ast.FnDecl) and d.body is None:
                    signatures.add(id(d))
        if isinstance(node, ast.Quote):
            scan_quote(fi, node.parts, scope)
        children = macros.child_nodes(node)
        if isinstance(node, ast.RawGroup) and node.block is not None:
            children.append(("Block", node.block))
        j = len(children) - 1
        while j >= 0:
            child = children[j][1]
            cstmt = stmt
            if isinstance(node, ast.Block):
                cstmt = child.span.start
            stack.append((child, scope, cstmt))
            j -= 1
    fi.finish()
    return fi


# ---------------------------------------------------------------------------
# SAFETY comments


class Comments:
    """The comments of one file by line (re-lexed in trivia mode: the AST
    cache keeps none)."""

    def __init__(self, src: SourceFile):
        sink = TriviaSink()
        scratch = Diagnostics()
        try:
            lex(src, scratch, trivia=sink)
        except Exception:  # a file that compiled lexes; the audit never crashes on trivia
            sink = TriviaSink()
        self.safety: set[int] = set()  # lines with a comment holding `SAFETY:`
        self.comment: set[int] = set()  # lines holding only a comment
        for c in sink.comments:
            line = src.line_col(c.span.start)[0]
            if "SAFETY:" in c.text:
                self.safety.add(line)
            if c.own_line:
                self.comment.add(line)

    def has_safety(self, line: int) -> bool:
        """``// SAFETY:`` on the line, the three lines before it, or in the
        comment block directly above (D-436)."""
        if line in self.safety:
            return True
        k = line - 1
        while k >= 1 and k >= line - 3:
            if k in self.safety:
                return True
            k -= 1
        k = line - 1
        while k >= 1 and k in self.comment:
            if k in self.safety:
                return True
            k -= 1
        return False


# ---------------------------------------------------------------------------
# Collection


GENERATED_LINE = "// generated by charmi0 bindgen"


def none_if_empty(s: str) -> str | None:
    if s == "":
        return None
    return s


class Collector:
    def __init__(self, res: driver.Result, args: AuditArgs, is_std: bool):
        self.res = res
        self.args = args
        self.is_std = is_std
        assert isinstance(res.scope, resolve.ModuleScope) and res.scope.graph is not None
        self.graph: resolve.ModuleGraph = res.scope.graph
        assert isinstance(res.hprog, hir.HProgram)
        self.prog: hir.HProgram = res.hprog
        self.search: project.SearchPath = self.graph.search
        self.mods: dict[str, resolve.ModuleScope] = {}
        self.indexes: dict[str, FileIndex] = {}
        self.comments: dict[str, Comments] = {}
        self.report = Report()
        self.group_by_key: dict[str, Group] = {}

    # -- groups --

    def group_key(self, ms: resolve.ModuleScope | None) -> str:
        if ms is None or ms.root is None:
            return "root"
        kind = ms.root.kind
        if kind == "path":
            return "path"
        if kind == "cli":
            return "cli"
        if kind == "std":
            return "std"
        if kind == "dep" and ms.root.package is not None:
            return "dep:" + ms.root.package.name
        return "root"

    def make_group(self, key: str) -> Group:
        g = self.group_by_key.get(key)
        if g is not None:
            return g
        if key.startswith("dep:"):
            g = Group(key, "dependency", key[len("dep:"):])
            pkg = self.package_named(key[len("dep:"):])
            if pkg is not None:
                g.name = pkg.name
                g.version = none_if_empty(pkg.version)
                g.source = none_if_empty(pkg.source)
                g.commit = none_if_empty(pkg.commit)
                g.hash = none_if_empty(pkg.hash)
        elif key == "std":
            g = Group(key, "std", "std")
        elif key == "path" or key == "cli":
            g = Group(key, key, "")
        else:
            g = Group("root", "root", "")
            m = self.search.manifest
            if m is not None:
                g.name = m.name
                g.version = m.version
        self.group_by_key[key] = g
        self.report.groups.append(g)
        return g

    def package_named(self, name: str) -> project.PackageInfo | None:
        for p in self.search.packages:
            if p.name == name:
                return p
        return None

    def module_name(self, ms: resolve.ModuleScope | None, path: str) -> str:
        if ms is None:
            return ""
        if ms.module_path != "":
            return ms.module_path
        return os.path.splitext(os.path.basename(path))[0]

    # -- files --

    def file_index(self, ms: resolve.ModuleScope) -> FileIndex:
        fi = self.indexes.get(ms.path)
        if fi is None:
            fi = index_module(ms.module, not self.args.no_tests)
            self.indexes[ms.path] = fi
        return fi

    def comments_of(self, src: SourceFile) -> Comments:
        c = self.comments.get(src.path)
        if c is None:
            c = Comments(src)
            self.comments[src.path] = c
        return c

    def generated_of(self, path: str) -> str:
        ms = self.mods.get(path)
        if ms is None:
            return ""
        text = ms.module.span.file.text
        first = text.split("\n", 1)[0].rstrip()
        if first == GENERATED_LINE:
            return "bindgen"
        return ""

    # -- the run --

    def run(self) -> Report:
        for ms in self.graph.modules:
            self.mods[ms.path] = ms
        if not self.is_std:
            self.make_group("root")
        for ms in self.graph.modules:
            self.make_group(self.group_key(ms))
        for p in self.search.packages:
            self.make_group("dep:" + p.name)
        self.sort_groups()
        self.collect_sites()
        self.collect_ffi()
        self.finish_groups()
        return self.report

    def sort_groups(self) -> None:
        order = {"root": 0, "path": 1, "cli": 2, "dependency": 3, "std": 4}
        self.report.groups.sort(key=GroupOrder(order).key)

    def collect_sites(self) -> None:
        rep = self.report
        keys: set[tuple] = set()
        made: set[tuple[str, int]] = set()
        for hs in hir.unsafe_sites(self.prog):
            keys.add(hir.unsafe_site_key(hs.kind, hs.span, hs.origin))
            site = self.site_of_hir(hs)
            if site.macro is not None and site.keyword_file is not None:
                made.add((site.keyword_file.path, site.keyword_start))
            rep.sites.append(site)
        for ms in self.graph.modules:
            fi = self.file_index(ms)
            for t in sorted(fi.templates, key=template_order):
                if (fi.file.path, t.keyword) not in made:
                    rep.sites.append(self.site_of_template(ms, fi, t))
            for a in fi.sites:
                span = Span(fi.file, a.start, a.end)
                if hir.unsafe_site_key(a.kind, span, None) in keys:
                    continue
                rep.sites.append(self.site_of_ast(ms, fi, a))
        for site in rep.sites:
            site.rank = self.rank_of(site.group)
        rep.sites.sort(key=Site.sort_key)

    def rank_of(self, key: str) -> int:
        k = 0
        for g in self.report.groups:
            if g.key == key:
                return k
            k += 1
        return k

    def site_of_ast(self, ms: resolve.ModuleScope, fi: FileIndex, a: AstSite) -> Site:
        line, col = fi.file.line_col(a.keyword)
        name = ""
        scope: Scope | None = None
        if a.scope >= 0:
            scope = fi.scopes[a.scope]
            name = scope.name
        site = Site(a.kind, fi.file.path, line, col, name, self.module_name(ms, ms.path), self.group_key(ms))
        site.keyword_file = fi.file
        site.keyword_start = a.keyword
        site.stmt_start = a.stmt
        # An `unsafe` in a module-level `comptime` item or constant is run
        # by the compiler (always, used or not): checked, not run time.
        site.checked = scope is not None and scope.evaluated
        site.comptime = scope is not None and scope.comptime
        site.test = scope is not None and scope.test
        return site

    def site_of_template(self, ms: resolve.ModuleScope, fi: FileIndex, t: Template) -> Site:
        """An `unsafe` a macro's ``quote`` writes that no expansion the
        program made contains: listed where the keyword is, unchecked."""
        line, col = fi.file.line_col(t.keyword)
        name = ""
        def_line = line
        if t.scope >= 0:
            sc = fi.scopes[t.scope]
            name = sc.name
            if sc.name_start >= 0:
                def_line = fi.file.line_col(sc.name_start)[0]
        site = Site(t.kind, fi.file.path, line, col, name, self.module_name(ms, ms.path), self.group_key(ms))
        site.macro = {"name": name, "def_file": fi.file.path, "def_line": def_line, "call_line": None}
        site.keyword_file = fi.file
        site.keyword_start = t.keyword
        site.checked = False
        return site

    def site_of_hir(self, hs: hir.UnsafeSite) -> Site:
        origin = hs.origin
        span = hs.span
        file = span.file
        ms = self.mods.get(file.path)
        fi: FileIndex | None = None
        if ms is not None:
            fi = self.file_index(ms)
        name = hs.function
        test = False
        comptime = hs.comptime
        site: Site
        if origin is None:
            line, col = file.line_col(span.start)
            kw = span.start
            stmt = -1
            scope_idx = -1
            if fi is not None:
                a = fi.by_key.get((hs.kind, span.start, span.end))
                if a is not None:
                    kw = a.keyword
                    stmt = a.stmt
                    line, col = file.line_col(kw)
                    scope_idx = a.scope
                else:
                    scope_idx = fi.scope_at(span.start)
                if scope_idx >= 0:
                    sc = fi.scopes[scope_idx]
                    name = sc.name
                    test = sc.test
                    comptime = comptime or sc.comptime
            site = Site(hs.kind, file.path, line, col, name, self.module_name(ms, file.path), self.group_key(ms))
            site.keyword_file = file
            site.keyword_start = kw
            site.stmt_start = stmt
        else:
            call = origin.call
            line, col = call.file.line_col(call.start)
            dsp = origin.def_span
            dms = self.mods.get(dsp.file.path)
            cms = self.mods.get(call.file.path)
            if cms is not None:
                cfi = self.file_index(cms)
                k = cfi.scope_at(call.start)
                if k >= 0:
                    sc = cfi.scopes[k]
                    name = sc.name
                    test = sc.test
                    comptime = comptime or sc.comptime
            site = Site(hs.kind, call.file.path, line, col, name, self.module_name(dms, dsp.file.path),
                        self.group_key(dms))
            site.macro = {"name": origin.macro, "def_file": dsp.file.path, "def_line": dsp.line,
                          "call_line": call.line}
            kwsp = origin.keyword
            if kwsp is None:
                kwsp = dsp
            site.keyword_file = kwsp.file
            site.keyword_start = kwsp.start
        site.test = test
        site.comptime = comptime
        site.instances = hs.instances
        site.copies = hs.copies
        site.checked = True
        return site

    # -- the FFI surface --

    def ffi_at(self, kind: str, span: Span, name: str) -> FfiEntry:
        """An FFI entry at ``span``.  Code a macro made is listed at the
        call and attributed to the module and group defining the macro
        (spec 6.4), with the ``macro`` field, as a macro-made `unsafe`."""
        ms = self.mods.get(span.file.path)
        line, col = span.file.line_col(span.start)
        link = span.expansion
        if link is not None:
            osp = link.origin
            dms = self.mods.get(osp.file.path)
            def_line = osp.line
            if dms is not None:
                fi = self.file_index(dms)
                k = fi.scope_at(osp.start)
                if k >= 0 and fi.scopes[k].name_start >= 0:
                    def_line = osp.file.line_col(fi.scopes[k].name_start)[0]
            e = FfiEntry(kind, span.file.path, line, col, name, self.module_name(dms, osp.file.path),
                         self.group_key(dms))
            e.macro = {"name": link.macro, "def_file": osp.file.path, "def_line": def_line, "call_line": line}
            e.generated = self.generated_of(osp.file.path)
            return e
        e = FfiEntry(kind, span.file.path, line, col, name, self.module_name(ms, span.file.path),
                     self.group_key(ms))
        e.generated = self.generated_of(span.file.path)
        return e

    def collect_ffi(self) -> None:
        rep = self.report
        prog = self.prog
        for ext in prog.externs:
            e = self.ffi_at("extern", ext.span, ext.name)
            e.extra["abi"] = ext.abi
            e.extra["variadic"] = ext.variadic
            rep.ffi.append(e)
        for span, lib in prog.link_uses:
            rep.ffi.append(self.ffi_at("link", span, lib))
        for span, sym in prog.exports:
            rep.ffi.append(self.ffi_at("export", span, sym))
        for span, which, cond in prog.send_overrides:
            e = self.ffi_at(which + "_override", span, cond)
            e.extra["attribute"] = which
            rep.ffi.append(e)
        self.collect_link_args()
        for e in rep.ffi:
            e.rank = self.rank_of(e.group)
        rep.ffi.sort(key=FfiEntry.sort_key)

    def manifest_link_args(self, m: project.Manifest, gkey: str) -> None:
        if len(m.link_args) == 0:
            return
        where = project.key_span(m.source, "build", "link_args")
        line = 0
        col = 0
        if where is not None:
            line, col = where.file.line_col(where.start)
        for flag in m.link_args:
            e = FfiEntry("link_arg", m.path, line, col, flag, "", gkey)
            e.extra["source"] = "manifest"
            self.report.ffi.append(e)

    def collect_link_args(self) -> None:
        m = self.search.manifest
        if m is not None:
            self.manifest_link_args(m, "root")
        for pkg in self.search.packages:
            if pkg.manifest is not None:
                self.manifest_link_args(pkg.manifest, "dep:" + pkg.name)
        for flag in self.args.link_args:
            e = FfiEntry("link_arg", None, 0, 0, flag, "", "root")
            e.extra["source"] = "cli"
            self.report.ffi.append(e)

    # -- counts and SAFETY --

    def finish_groups(self) -> None:
        rep = self.report
        for s in rep.sites:
            if s.keyword_file is not None:
                line = s.keyword_file.line_col(s.keyword_start)[0]
                c = self.comments_of(s.keyword_file)
                s.safety = c.has_safety(line)
                if not s.safety and s.stmt_start >= 0:
                    s.safety = c.has_safety(s.keyword_file.line_col(s.stmt_start)[0])
        for s in rep.sites:
            g = self.group_by_key.get(s.group)
            if g is None:
                continue
            if s.kind == "block":
                g.blocks += s.copies
            else:
                g.fns += 1
            if s.macro is not None:
                g.macro_made += s.copies
            if not s.checked:
                g.unchecked += 1
            if not s.safety:
                g.missing_safety += 1
        for e in rep.ffi:
            g = self.group_by_key.get(e.group)
            if g is None:
                continue
            if e.kind == "extern":
                g.externs += 1
            elif e.kind == "link":
                g.links += 1
            elif e.kind == "export":
                g.exports += 1
            elif e.kind == "link_arg":
                g.link_args += 1
            else:
                g.overrides += 1


# ---------------------------------------------------------------------------
# Policy


DEFAULT_ALLOW = ["std"]


def entry_allows(entry: str, package: str, module: str) -> bool:
    """One ``allow_unsafe`` entry against a site's dependency name (or
    ``std``; "" for the root package and path / ``-I`` roots) and module
    path (D-436): the dependency's name, a module path, or ``prefix.*``
    (the module ``prefix`` and everything below it)."""
    if package != "" and entry == package:
        return True
    if entry.endswith(".*"):
        base = entry[:len(entry) - 2]
        return module == base or module.startswith(base + ".")
    return module == entry


def allowed(entries: list[str], package: str, module: str) -> bool:
    for e in entries:
        if entry_allows(e, package, module):
            return True
    return False


def apply_policy(rep: Report, entries: list[str], deny: bool, require_safety: bool,
                 groups: dict[str, Group]) -> None:
    """D010 / D011 for ``rep.sites`` (a macro-made site is judged by the
    group and module defining the macro, which is what ``Site.group`` and
    ``Site.module`` hold)."""
    for s in rep.sites:
        g = groups.get(s.group)
        package = ""
        if g is not None:
            package = g.package
        what = "an `unsafe fn`" if s.kind == "fn" else "an `unsafe` block"
        if deny and not allowed(entries, package, s.module):
            where = "module `" + s.module + "`"
            if g is not None and g.kind == "dependency":
                where = "module `" + s.module + "` of the dependency `" + g.package + "`"
            elif g is not None and g.kind == "std":
                where = "module `" + s.module + "` of the standard library"
            text = f"{what} in {where} is outside `[audit] allow_unsafe`"
            if s.macro is not None:
                text += f" (made by the macro `{s.macro['name']}`)"
            rep.violations.append(Violation("D010", s, text))
        if require_safety and not s.safety:
            text = f"{what} without a `// SAFETY:` comment"
            if s.function != "":
                text += f" (in `{s.function}`)"
            rep.violations.append(Violation("D011", s, text))
    rep.violations.sort(key=violation_key)


def violation_key(v: Violation) -> tuple:
    return v.site.sort_key() + (v.code,)


# ---------------------------------------------------------------------------
# Output


def group_json(g: Group) -> dict:
    return {"name": g.key, "kind": g.kind, "package": g.name, "version": g.version, "source": g.source,
            "commit": g.commit, "hash": g.hash, "blocks": g.blocks, "fns": g.fns, "macro_made": g.macro_made,
            "unchecked": g.unchecked, "externs": g.externs, "links": g.links, "exports": g.exports,
            "overrides": g.overrides, "link_args": g.link_args, "missing_safety": g.missing_safety}


def visible_sites(rep: Report) -> list[Site]:
    if rep.listed_std:
        return list(rep.sites)
    out: list[Site] = []
    for s in rep.sites:
        if s.group != "std":
            out.append(s)
    return out


def visible_ffi(rep: Report) -> list[FfiEntry]:
    if rep.listed_std:
        return list(rep.ffi)
    out: list[FfiEntry] = []
    for e in rep.ffi:
        if e.group != "std":
            out.append(e)
    return out


def report_json(rep: Report) -> str:
    doc = {"version": 1, "ok": rep.ok, "groups": [group_json(g) for g in rep.groups],
           "sites": [s.to_json() for s in visible_sites(rep)], "ffi": [e.to_json() for e in visible_ffi(rep)],
           "violations": [v.to_json() for v in rep.violations]}
    return json.dumps(doc, indent=2) + "\n"


def empty_json() -> str:
    doc = {"version": 1, "ok": False, "groups": [], "sites": [], "ffi": [], "violations": []}
    return json.dumps(doc, indent=2) + "\n"


def site_line(s: Site) -> str:
    if s.kind == "fn":
        text = f"{s.file}:{s.line}:{s.col}: unsafe fn {s.function}"
    else:
        where = "" if s.function == "" else " in " + s.function
        text = f"{s.file}:{s.line}:{s.col}: unsafe block{where}"
    notes: list[str] = []
    if s.macro is not None:
        notes.append(f"made by macro `{s.macro['name']}`, defined at {s.macro['def_file']}:{s.macro['def_line']}")
    if not s.checked:
        notes.append("unchecked")
    if s.copies > 1:
        notes.append(f"{s.copies} blocks")
    if s.instances > 1:
        notes.append(f"{s.instances} instances")
    if s.test:
        notes.append("test")
    if s.comptime:
        notes.append("comptime")
    if not s.safety:
        notes.append("no SAFETY comment")
    if len(notes) > 0:
        text += " [" + "; ".join(notes) + "]"
    return text


def ffi_line(e: FfiEntry) -> str:
    where = "--link-arg"
    if e.file is not None:
        where = f"{e.file}:{e.line}:{e.col}"
    if e.kind == "extern":
        v = ", variadic" if e.extra["variadic"] else ""
        text = f"extern fn {e.name} ({e.extra['abi']}{v})"
    elif e.kind == "link":
        text = f"@link(\"{e.name}\")"
    elif e.kind == "export":
        text = f"@export(\"{e.name}\")"
    elif e.kind == "link_arg":
        text = f"link arg {e.name} ({e.extra['source']})"
    else:
        text = f"@{e.extra['attribute']}({e.name}) override"
    notes: list[str] = []
    if e.macro is not None:
        notes.append(f"made by macro `{e.macro['name']}`, defined at {e.macro['def_file']}:{e.macro['def_line']}")
    if e.generated != "":
        notes.append(f"generated by {e.generated}")
    if len(notes) > 0:
        text += " [" + "; ".join(notes) + "]"
    return f"{where}: {text}"


COLUMNS = ["group", "blocks", "fns", "macro", "unchecked", "externs", "links", "exports", "overrides", "link_args",
           "no-SAFETY"]


def group_row(g: Group) -> list[str]:
    return [g.key, str(g.blocks), str(g.fns), str(g.macro_made), str(g.unchecked), str(g.externs), str(g.links),
            str(g.exports), str(g.overrides), str(g.link_args), str(g.missing_safety)]


def table_text(rep: Report) -> str:
    rows = [COLUMNS]
    for g in rep.groups:
        rows.append(group_row(g))
    widths: list[int] = []
    for c in range(len(COLUMNS)):
        w = 0
        for r in rows:
            if len(r[c]) > w:
                w = len(r[c])
        widths.append(w)
    lines: list[str] = []
    for r in rows:
        cells: list[str] = []
        for c in range(len(r)):
            if c == 0:
                cells.append(r[c].ljust(widths[c]))
            else:
                cells.append(r[c].rjust(widths[c]))
        lines.append("  ".join(cells).rstrip())
    return "\n".join(lines) + "\n"


def report_human(rep: Report) -> str:
    out: list[str] = []
    sites = visible_sites(rep)
    ffi = visible_ffi(rep)
    for s in sites:
        out.append(site_line(s))
    for e in ffi:
        out.append(ffi_line(e))
    if len(sites) + len(ffi) > 0:
        out.append("")
    out.append(table_text(rep).rstrip("\n"))
    if len(rep.violations) > 0:
        out.append("")
        for v in rep.violations:
            s = v.site
            out.append(f"{s.file}:{s.line}:{s.col}: error[{v.code}]: {v.message}")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# The command


class Choice:
    """What ``select_target`` found: the ``testrun.Target`` (None for no
    package), or an error message for a usage error."""

    def __init__(self) -> None:
        self.target: testrun.Target | None = None
        self.error = ""
        self.is_std = False


def select_target(args: AuditArgs, diags: Diagnostics) -> Choice:
    """The program to audit (module docstring); the same selection as
    ``charmi0 test`` (``testrun.select_targets``) plus the word ``std``."""
    c = Choice()
    if len(args.files) == 1 and args.files[0] == "std":
        c.target = testrun.std_target(testrun.stdlib_dir(args))
        c.is_std = True
        return c
    targets, err = testrun.select_targets(args, diags)
    if err != "":
        c.error = err
        return c
    if len(targets) == 0:
        return c
    c.target = targets[0]
    c.is_std = c.target.scope == "std"
    return c


def target_files(args: AuditArgs, t: testrun.Target) -> list[str]:
    """The files loaded as modules: the target's, without those of the
    package's ``tests/`` directory under ``--no-tests`` (test-only code)."""
    if not args.no_tests or t.manifest is None or t.scope != "package":
        return list(t.files)
    tests_dir = os.path.realpath(os.path.join(t.manifest.dir, project.TESTS_DIR)) + os.sep
    out: list[str] = []
    for f in t.files:
        if not os.path.realpath(f).startswith(tests_dir):
            out.append(f)
    return out


def target_options(args: AuditArgs, t: testrun.Target) -> driver.Options:
    opts = driver.Options(target_triple=args.target, stdlib=args.stdlib, search_paths=args.search_paths,
                          manifest=t.manifest, entry_main=t.entry_main, tests=not args.no_tests,
                          test_scope=t.scope, test_files=target_files(args, t), target_info=args.target_info)
    opts.front_only = True
    opts.package_cache = args.package_cache
    return opts


def audit_target(args: AuditArgs, t: testrun.Target, is_std: bool,
                 diags: Diagnostics) -> tuple[Report | None, int]:
    """Audit ``t``: the report, or None with the exit status when it does
    not compile."""
    opts = target_options(args, t)
    res = driver.compile_file(t.path, opts, diags)
    status = testrun.exit_status(diags)
    if status != 0 or not res.ok or res.hprog is None:
        if status == 0:
            status = 2
        return None, status
    col = Collector(res, args, is_std)
    rep = col.run()
    rep.listed_std = args.include_std or is_std
    manifest = res.search.manifest if isinstance(res.search, project.SearchPath) else None
    entries = list(DEFAULT_ALLOW)
    if manifest is not None and manifest.audit_allow is not None:
        entries = list(manifest.audit_allow)
    require = args.require_safety or is_std
    apply_policy(rep, entries, args.deny_unsafe, require, col.group_by_key)
    rep.ok = len(rep.violations) == 0
    return rep, 0


def run(args: AuditArgs) -> int:
    diags = Diagnostics()
    choice = select_target(args, diags)
    if choice.error != "":
        err = choice.error
        if err.startswith("`test` needs a FILE or a DIR"):
            err = "`audit` needs a FILE, a DIR or `std`" + err[len("`test` needs a FILE or a DIR"):]
        sys.stderr.write(f"error: {err}\n\n{AUDIT_USAGE}")
        if args.fmt == "json":
            sys.stdout.write(empty_json())  # always a complete document (D-439)
        return 2
    t = choice.target
    if t is None:
        testrun.print_diagnostics(diags, args.error_format)
        if args.fmt == "json":
            sys.stdout.write(empty_json())
        status = testrun.exit_status(diags)
        if status == 0:
            status = 1
        return status
    if t.empty:
        rep = Report()
        sys.stdout.write(report_json(rep) if args.fmt == "json" else report_human(rep))
        return 0
    old_limit = sys.getrecursionlimit()
    if old_limit < driver.RECURSION_LIMIT:
        sys.setrecursionlimit(driver.RECURSION_LIMIT)
    try:
        rep, status = audit_target(args, t, choice.is_std, diags)
    finally:
        sys.setrecursionlimit(old_limit)
    testrun.print_diagnostics(diags, args.error_format)
    if rep is None:
        if args.fmt == "json":
            sys.stdout.write(empty_json())
        return status
    if args.fmt == "json":
        sys.stdout.write(report_json(rep))
    else:
        sys.stdout.write(report_human(rep))
    sys.stdout.flush()
    if len(rep.violations) > 0:
        return 1
    return 0


def main(argv: list[str]) -> int:
    try:
        args = parse_args(argv)
    except UsageError as exc:
        sys.stderr.write(f"error: {exc}\n\n{AUDIT_USAGE}")
        return 2
    if args.help:
        sys.stdout.write(AUDIT_USAGE)
        return 0
    return run(args)
