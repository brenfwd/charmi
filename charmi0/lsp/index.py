"""Symbol index of one analyzed document: definitions, occurrences, scopes,
and expression types.

Two passes:

1. ``AstIndexer`` (always, whenever the parser produced a module -- also for
   files with syntax errors, using the recovered AST): declares every item
   (fns, structs/enums/unions with their fields, variants and associated
   decls, consts, extern fns, imports) and walks bodies with lexical scopes
   (params, ``let``/``var``, pattern bindings in ``for``/``match``, closure
   params, local consts), recording an *occurrence* for every identifier it
   can resolve.  Member names (``x.f``, ``T.f``, struct literal / pattern
   fields) are resolved with a small AST-level type inference (annotations,
   struct literals, declared return types).  This is the fallback that keeps
   definition/symbols/completion working when sema fails.

2. ``HirLinker`` (when sema returned an ``HProgram``): links resolve/sema
   symbols to the AST definitions, attaches HIR types (``HLocal.ty``,
   ``HFunction`` signatures, struct field types), records the type of every
   HIR expression (``HExpr.ty`` + span) for hover, and replaces AST-level
   resolutions with the exact ones from HIR (``HLocalRef.local``,
   ``HCall.func``, ``HField``, struct literals and patterns).

Across modules (phase 2.1): an index belongs to one module of an analysis
(``Index.path``, ``Index.scope`` its ``resolve.ModuleScope``); a name that
resolves to an item of another module -- a qualified ``m.x``, a
single-item or on-demand import, a call or field the HIR resolved, the
segments of an ``import`` -- gets an *external* ``Def`` (``Def.path`` is
the other file, the name range is in that file).  ``ProgramIndex`` builds
the indexes of the other modules of the same analysis on demand, so
hover, definition and references can follow external defs.

Both walkers are *generic*: unknown node classes (later phases add enums,
match, closures, modules...) are traversed through ``dataclasses.fields`` and
never crash the index.  Everything is keyed by code point offsets into the
document text (``Span.start``/``Span.end``).

The AST walk recurses over the program's nesting like the compiler does, so
``build_index`` runs under the compiler's raised recursion limit
(``analysis.deep_recursion``): an operator chain or nesting the compiler
accepts is indexed completely.  Occurrence lookups by offset use binary
search over the sorted occurrences (identifiers are short), so they cost
O(log n) per query however large or single-line the file is.
"""

from __future__ import annotations

import bisect
import dataclasses
import re

from .. import ast as A
from .. import hir as H
from .. import macros as MC
from .. import resolve as R
from .. import types as T
from ..diagnostics import Span

LOCAL_KINDS = ("param", "let", "var", "binding", "local_const")
TYPE_KINDS = ("struct", "enum", "union", "interface")
FN_KINDS = ("fn", "method", "assoc_fn", "extern_fn")
VALUE_KINDS = LOCAL_KINDS + ("const", "assoc_const", "field", "variant")
SCRAPE_DOC_KINDS = ("field", "variant", "item")

IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class Def:
    """A definition the editor can navigate to."""

    def __init__(self, kind: str, name: str, name_start: int, name_end: int,
                 node: object = None, parent: "Def | None" = None):
        self.kind = kind
        self.name = name
        self.name_start = name_start
        self.name_end = name_end
        self.start = name_start  # whole declaration
        self.end = name_end
        self.node = node
        self.parent = parent  # enclosing def in the symbol tree
        self.owner: Def | None = None  # struct/enum whose body declares it (for `Self`)
        self.children: list[Def] = []
        self.members: dict[str, Def] = {}  # type defs: fields, variants, assoc decls
        self.doc: str | None = None
        self.type_expr: object = None  # ast.Expr: annotation (values) / return type (fns)
        self.init_expr: object = None  # ast.Expr: initializer (let/var/const)
        self.hir_type: object = None  # types.Type of the value (or fn return type)
        # Phase 4c (decisions D-156, D-161): a local of an unrolled `comptime
        # for` body has one type per iteration -- the distinct ones, in
        # iteration order; a loop pattern's name, the iterations' labels.
        self.hir_types: list[object] = []
        self.unroll_labels: list[str] = []
        self.hlocal: object = None
        self.hfunc: object = None  # hir.HFunction / hir.HExtern
        self.ctype: object = None  # types.StructType / EnumType for type defs
        self.const_value: object = None  # resolve.ConstValue
        self.mutable = False
        self.is_pub = False
        self.visible_from = 0
        self.visible_to = 0
        self.occurrences: list[Occurrence] = []
        # External defs (another module of the program): the file it is in;
        # "" for a def of the indexed document itself.
        self.path = ""
        # An `import` def: what the import names (a module or an item def).
        self.target: "Def | None" = None
        self.module_path = ""  # kind "module": its module path
        # Phase 4f (D-189): an item a macro generated under a name the macro
        # made; its range is the call's.
        self.generated = False
        # Phase 4g (decisions D-194): an interface def's embedded interfaces
        # (their members are its members too); a `comptime W: Writer`
        # parameter's interface def.
        self.embed_defs: list[Def] = []
        self.constraint: "Def | None" = None

    @property
    def is_local(self) -> bool:
        return self.kind in LOCAL_KINDS

    @property
    def is_external(self) -> bool:
        return self.path != ""

    def __repr__(self) -> str:
        return f"<def {self.kind} {self.name}@{self.name_start}>"


class Occurrence:
    """An identifier in the source that refers to ``defn``.

    ``role`` is ``"name"`` for ordinary references and definitions, or
    ``"field"`` for the field-name half of a shorthand struct literal field /
    struct pattern field (``P { x }``), whose span also holds a ``"name"``
    occurrence of the local ``x``."""

    __slots__ = ("start", "end", "defn", "is_def", "role", "source", "write")

    def __init__(self, start: int, end: int, defn: Def, is_def: bool, role: str, source: str):
        self.start = start
        self.end = end
        self.defn = defn
        self.is_def = is_def
        self.role = role
        self.source = source
        self.write = False

    def __repr__(self) -> str:
        return f"<occ {self.start}-{self.end} {self.role} -> {self.defn!r}>"


class FnRange:
    def __init__(self, start: int, end: int, fn: Def | None, owner: Def | None):
        self.start = start
        self.end = end
        self.fn = fn
        self.owner = owner


class Index:
    def __init__(self, text: str, path: str = ""):
        self.text = text
        self.path = path  # the indexed file
        self.scope: object = None  # its resolve.ModuleScope, if resolve ran
        self.program: "ProgramIndex | None" = None
        # External defs by (path, name start, name end).
        self.externals: dict[tuple[str, int, int, str], Def] = {}
        self.defs: list[Def] = []
        self.top: list[Def] = []  # symbol tree roots, in source order
        self.module_scope: dict[str, Def] = {}
        self.occ: dict[tuple[int, int, str], Occurrence] = {}
        self.occ_list: list[Occurrence] = []
        self.occ_starts: list[int] = []  # occ_list[i].start, for bisect
        self.max_occ_len = 0
        # (start, end) -> every occurrence with exactly that span (a shorthand
        # field `P { x }` has two: the field and the local).
        self.occ_by_span: dict[tuple[int, int], list[Occurrence]] = {}
        # (start, end, order, type) of every HIR expression / pattern
        self.expr_types: list[tuple[int, int, int, object]] = []
        # The `??` operators of binary `opt ?? alt` expressions (phase 2.2,
        # decisions D-111), as (start, end) of the token, in source order;
        # `??T` in a type is two option prefixes and is not listed.  With
        # HIR: (left operand type, right-hand side type, result type) of each.
        self.coalesce_ops: list[tuple[int, int]] = []
        self.coalesce_types: dict[tuple[int, int], tuple[object, object, object]] = {}
        # Pipelines `lhs |> rhs` (phase 2.3, decisions D-133), from the AST:
        # the `|>` tokens in source order, each one's (left operand, right-
        # hand side) spans, and every `_` of a right-hand side (outside
        # closure bodies) -> the `|>` of the pipeline it refers to (the
        # nearest one).  With HIR: (topic type, result type) of each
        # pipeline whose topic is a hidden local (a literal topic has none:
        # its `_`s are typed literals in `expr_types`).
        self.pipe_ops: list[tuple[int, int]] = []
        self.pipe_parts: dict[tuple[int, int], tuple[tuple[int, int], tuple[int, int]]] = {}
        self.topic_refs: dict[tuple[int, int], tuple[int, int]] = {}
        self.pipe_types: dict[tuple[int, int], tuple[object, object]] = {}
        # The pipelines whose left operand is a literal: every `_` is that
        # constant (sema makes no hidden local, D-133).
        self.pipe_literal: set[tuple[int, int]] = set()
        # With HIR: the pipelines whose topic sema found to be a constant (a
        # literal, or a constant or constant expression folded to one;
        # ``hir.HProgram.literal_topics``, D-134) -> that literal.
        self.pipe_constants: dict[tuple[int, int], object] = {}
        # With HIR: the callee names of calls of functions with comptime
        # parameters -> the signature of the instance called (phase 4a,
        # ``hir.HProgram.instance_calls``, decisions D-142).
        self.instance_calls: dict[tuple[int, int], str] = {}
        # Phase 4b (decisions D-146, D-147): the type-constructor calls in
        # type positions (callee name -> the type made), the instances of
        # each generic by its declaration span (their display texts, in
        # creation order), and the bodies linked as one instance (body
        # declaration span -> its instance text: hovers inside say so; a
        # pre-checked generic's body is its pre-check function, typed with
        # `T` itself, and has no entry).
        self.type_calls: dict[tuple[int, int], object] = {}
        self.instances_of: dict[tuple[int, int], list[str]] = {}
        self.body_instance: dict[tuple[int, int], str] = {}
        # Phase 4c (decisions D-154..D-158), with HIR: the reflection members
        # sema answered (the member's name -> (type, member, value text), one
        # per instance or `comptime for` iteration), the types `@This()`
        # named, the `@compile_error`s evaluated (-> message), and the
        # distinct types of each expression inside an unrolled `comptime
        # for`, in iteration order.  From the AST: every `@name(...)` call.
        self.reflect_members: dict[tuple[int, int], list[tuple[object, str, str]]] = {}
        self.this_types: dict[tuple[int, int], object] = {}
        self.compile_errors: dict[tuple[int, int], str] = {}
        # Phase 4d (decisions D-167), with HIR: each `@embed_file(..)` call
        # sema checked -> (its type `&[N]u8`, the printed path, the real
        # path of the file it read).
        self.embed_uses: dict[tuple[int, int], tuple[object, str, str]] = {}
        # With HIR (phase 4h, ``hir.HProgram.view_uses``): each `dyn`
        # conversion (its span) and each member used through a view (its
        # name) -> (the view type, the erased concrete type or None, what it
        # borrows / the member's signature).
        self.view_uses: dict[tuple[int, int], tuple[object, object, str]] = {}
        # Phase 5c (decisions D-235..D-238): `linear dyn` conversions and
        # consuming calls, by span: (the type, the erased `Box(T)` or None,
        # the consumed member or "").
        self.ldyn_uses: dict[tuple[int, int], tuple[object, object, str]] = {}
        # With HIR (phase 5.1, decisions D-290): each `errdefer` keyword ->
        # the source texts of the linear values its call names.
        self.errdefers: dict[tuple[int, int], list[str]] = {}
        # With HIR (phase 4i, ``hir.HProgram.untaken_uses``, decisions
        # D-208): the spans of the names sema resolved in untaken `comptime
        # if` branches (and `comptime for` bodies with no iteration), which
        # have no HIR: linked to the defs they name, hovered as "not
        # type-checked".
        self.untaken_spans: set[tuple[int, int]] = set()
        self.unrolled_types: dict[tuple[int, int], list[object]] = {}
        self.ast_builtins: dict[tuple[int, int], A.BuiltinCall] = {}
        # Phase 6a: the attributes written here (`@repr(c)`, `@export("s")`,
        # `@link("z")`, ...), by span, for their hover.
        self.ast_attrs: dict[tuple[int, int], A.Attribute] = {}
        self.locals: list[Def] = []
        self.fn_ranges: list[FnRange] = []
        self.ast_calls: dict[tuple[int, int], A.Call] = {}
        # Phase 4f (decisions D-189): the macro calls expanded here -- (callee
        # start, end, the macro's signature, the expansion's text) -- and the
        # raw `{ ... }` arguments read as `Tokens`.
        self.macro_calls: list[tuple[int, int, str, str]] = []
        # Phase 7b (decisions D-437): the document's `unsafe` sites the HIR
        # saw (``hir.unsafe_sites``, as `charmi0 audit` lists them): their
        # number, how many a macro made, and for each macro call (by the
        # call's start offset) what its expansion made unsafe.
        self.unsafe_total = 0
        self.unsafe_macro = 0
        self.macro_unsafe: dict[int, list[str]] = {}
        # Phase 5e (D-249): the type of each `@type_of(e)` sema checked, by
        # span -> (type, "type_of").  (5e's `.{..}` tuples were removed in
        # phase 5.1c, D-293.)
        self.tuple_types: dict[tuple[int, int], tuple[object, str]] = {}
        self.macro_types: dict[int, list[object]] = {}
        self.raw_token_args: list[tuple[int, int]] = []
        self.ast_fields: dict[tuple[int, int], A.Field] = {}
        self.ast_struct_lits: dict[tuple[int, int], A.StructLit] = {}
        self.ast_struct_pats: dict[tuple[int, int], A.StructPat] = {}
        self.def_by_node: dict[int, Def] = {}
        self.local_by_span: dict[tuple[int, int], Def] = {}
        self.type_by_name_span: dict[tuple[int, int], Def] = {}
        self.fn_by_span: dict[tuple[int, int], Def] = {}
        self.struct_by_uid: dict[int, Def] = {}
        self.has_hir = False
        self.errors: list[str] = []

    # -- construction -------------------------------------------------------

    def add_def(self, d: Def) -> Def:
        self.defs.append(d)
        if d.node is not None:
            self.def_by_node[id(d.node)] = d
        if d.is_local:
            self.locals.append(d)
            self.local_by_span[(d.name_start, d.name_end)] = d
        if d.kind in TYPE_KINDS:
            self.type_by_name_span[(d.name_start, d.name_end)] = d
        self.add_occ(d.name_start, d.name_end, d, True, "name", "ast")
        return d

    def add_occ(self, start: int, end: int, d: Def, is_def: bool, role: str, source: str) -> None:
        if start >= end:
            return
        key = (start, end, role)
        prev = self.occ.get(key)
        if prev is not None:
            if prev.is_def and not is_def:
                return  # a definition site stays a definition
            if prev.source == "hir" and source == "ast":
                return  # HIR is authoritative
        self.occ[key] = Occurrence(start, end, d, is_def, role, source)

    def external(self, kind: str, name: str, span: Span | None, module_path: str = "") -> Def | None:
        """The def of an item of another module (``span``: its name in that
        file), one object per (file, range)."""
        if span is None:
            return None
        path = getattr(span.file, "path", "")
        if path == "" or path == self.path:
            return None
        # The name too: the items one macro call generates share its range
        # (phase 4f, D-189).
        key = (path, span.start, span.end, name)
        d = self.externals.get(key)
        if d is None:
            d = Def(kind, name, span.start, span.end)
            d.path = path
            d.module_path = module_path
            self.externals[key] = d
        return d

    def def_key(self, d: Def) -> tuple[str, int, int, str]:
        """(file, name start, name end, name): a def's identity across
        indexes (the name tells apart the items one macro call generates,
        which share its range; phase 4f, D-189)."""
        path = d.path if d.path != "" else self.path
        return (path, d.name_start, d.name_end, d.name)

    def finish(self) -> None:
        self.coalesce_ops = sorted(set(self.coalesce_ops))
        self.pipe_ops = sorted(set(self.pipe_ops))
        self.occ_list = sorted(self.occ.values(), key=lambda o: (o.start, o.end))
        self.occ_starts = [o.start for o in self.occ_list]
        self.max_occ_len = max((o.end - o.start for o in self.occ_list), default=0)
        self.occ_by_span = {}
        for d in list(self.externals.values()):
            d.occurrences = []
        for d in self.defs:
            d.occurrences = []
        for o in self.occ_list:
            o.defn.occurrences.append(o)
            self.occ_by_span.setdefault((o.start, o.end), []).append(o)

    def _near(self, offset: int) -> list[Occurrence]:
        """The occurrences that may contain or touch ``offset``."""
        lo = bisect.bisect_left(self.occ_starts, offset - self.max_occ_len)
        hi = bisect.bisect_right(self.occ_starts, offset)
        return self.occ_list[lo:hi]

    # -- queries ------------------------------------------------------------

    def occurrence_at(self, offset: int, role: str | None = None) -> Occurrence | None:
        """The occurrence under ``offset`` (inside, or touching its end)."""
        best: Occurrence | None = None
        best_key = None
        for o in self._near(offset):
            if offset > o.end:
                continue
            if role is not None and o.role != role:
                continue
            inside = 0 if offset < o.end else 1
            key = (inside, 0 if o.role == "name" else 1, o.end - o.start)
            if best_key is None or key < best_key:
                best = o
                best_key = key
        return best

    def occurrences_at(self, offset: int) -> list[Occurrence]:
        return [o for o in self._near(offset) if o.start <= offset <= o.end]

    def same_span(self, o: Occurrence) -> list[Occurrence]:
        """Every occurrence with exactly ``o``'s span (``o`` included)."""
        return self.occ_by_span.get((o.start, o.end), [o])

    def type_at(self, offset: int) -> tuple[int, int, object] | None:
        """(start, end, type) of the innermost HIR expression under ``offset``."""
        best = None
        best_key = None
        for (s, e, order, ty) in self.expr_types:
            if s <= offset < e:
                key = (e - s, -order)
                if best_key is None or key < best_key:
                    best = (s, e, ty)
                    best_key = key
        return best

    def pipe_at(self, offset: int) -> tuple[int, int] | None:
        """The ``|>`` operator token containing ``offset``, if any (D-133)."""
        i = bisect.bisect_right(self.pipe_ops, (offset, offset + 2)) - 1
        if i < 0:
            return None
        s, e = self.pipe_ops[i]
        if s <= offset < e:
            return (s, e)
        return None

    def topic_at(self, offset: int) -> tuple[int, int] | None:
        """The span of the pipeline topic ``_`` under ``offset`` (inside it,
        or touching its end), if any (D-133)."""
        if (offset, offset + 1) in self.topic_refs:
            return (offset, offset + 1)
        if (offset - 1, offset) in self.topic_refs:
            return (offset - 1, offset)
        return None

    def topic_uses(self, op: tuple[int, int]) -> list[tuple[int, int]]:
        """Every ``_`` referring to the pipeline whose ``|>`` is ``op``."""
        out = [k for k in self.topic_refs if self.topic_refs[k] == op]
        out.sort()
        return out

    def reflect_at(self, offset: int) -> tuple[int, int, list[tuple[object, str, str]]] | None:
        """The reflection member name under ``offset`` (``size`` in
        ``Point.size``) and what sema answered for it (phase 4c)."""
        for (s, e), uses in self.reflect_members.items():
            if s <= offset <= e:
                return (s, e, uses)
        return None

    def embed_path_at(self, offset: int) -> tuple[A.BuiltinCall, A.Expr] | None:
        """The ``@embed_file(..)`` call whose path literal is under
        ``offset``, and that literal (phase 4d)."""
        for (s, e), node in self.ast_builtins.items():
            if node.name != "embed_file" or len(node.args) != 1:
                continue
            arg = node.args[0]
            if arg.span.start <= offset < arg.span.end:
                return (node, arg)
        return None

    def macro_at(self, offset: int) -> tuple[int, int, str, str] | None:
        """The expanded macro call whose callee is at ``offset``."""
        for m in self.macro_calls:
            if m[0] <= offset < m[1]:
                return m
        return None

    def in_raw_tokens(self, name: str) -> tuple[int, int] | None:
        """A raw `Tokens` argument holding an identifier ``name``: its range."""
        for a, b in self.raw_token_args:
            k = find_word(self.text, name, a, b, last=False)
            if k >= 0:
                return (a, b)
        return None

    def attr_at(self, offset: int) -> A.Attribute | None:
        """The attribute whose ``@name`` is under ``offset`` (phase 6a)."""
        for (s, e), node in self.ast_attrs.items():
            if s <= offset <= s + 1 + len(node.name):
                return node
        return None

    def builtin_at(self, offset: int) -> A.BuiltinCall | None:
        """The innermost ``@name(...)`` call whose ``@name`` is under
        ``offset``."""
        best: A.BuiltinCall | None = None
        for (s, e), node in self.ast_builtins.items():
            if s <= offset <= s + 1 + len(node.name):
                if best is None or s > best.span.start:
                    best = node
        return best

    def type_of_span(self, start: int, end: int) -> object:
        """The type of the HIR expression with exactly this span (the
        outermost, when several share it), or None."""
        best = None
        best_order = -1
        for (s, e, order, ty) in self.expr_types:
            if s == start and e == end and (best_order < 0 or order < best_order):
                best = ty
                best_order = order
        return best

    def coalesce_at(self, offset: int) -> tuple[int, int] | None:
        """The ``??`` operator token containing ``offset``, if any."""
        # The tokens are sorted and never overlap: only the last one that
        # starts at or before `offset` can contain it.
        i = bisect.bisect_right(self.coalesce_ops, (offset, offset + 2)) - 1
        if i < 0:
            return None
        s, e = self.coalesce_ops[i]
        if s <= offset < e:
            return (s, e)
        return None

    def visible_locals(self, offset: int) -> list[Def]:
        """Locals in scope at ``offset``; an inner (later) binding hides an
        outer one with the same name."""
        found: dict[str, Def] = {}
        for d in self.locals:
            if d.visible_from <= offset <= d.visible_to:
                prev = found.get(d.name)
                if prev is None or d.visible_from >= prev.visible_from:
                    found[d.name] = d
        return list(found.values())

    def fn_at(self, offset: int) -> FnRange | None:
        best = None
        for r in self.fn_ranges:
            if r.start <= offset <= r.end:
                if best is None or (r.end - r.start) < (best.end - best.start):
                    best = r
        return best

    def text_of(self, start: int, end: int) -> str:
        return self.text[start:end]

    # -- AST-level type inference (shared with completion) ------------------

    def def_at_span(self, span: Span | None) -> Def | None:
        if span is None:
            return None
        o = self.occ.get((span.start, span.end, "name"))
        if o is None:
            return None
        return o.defn

    def member_lookup(self, tdef: Def | None, name: str, depth: int = 0) -> Def | None:
        """The member ``name`` of a type def; an interface's embedded
        interfaces' members are its own (phase 4g, depth-first)."""
        if tdef is None or depth > 16:
            return None
        m = tdef.members.get(name)
        if m is not None:
            return m
        for e in tdef.embed_defs:
            m = self.member_lookup(e, name, depth + 1)
            if m is not None:
                return m
        return None

    def all_members(self, tdef: Def) -> list[Def]:
        """The member defs of ``tdef`` in table order: an interface's
        embedded interfaces' first (listing order, depth-first, each name
        once), then its own (phase 4g, decisions D-192)."""
        out: list[Def] = []
        self.collect_members(tdef, out, set(), set(), 0)
        return out

    def collect_members(self, d: Def, out: list[Def], names: set[str], visited: set[int], depth: int) -> None:
        if id(d) in visited or depth > 16:
            return
        visited.add(id(d))
        for e in d.embed_defs:
            self.collect_members(e, out, names, visited, depth + 1)
        for m in d.children:
            if m.name not in names and m.kind in ("method", "assoc_fn", "assoc_const", "field", "variant"):
                names.add(m.name)
                out.append(m)

    def type_def_of_expr(self, e: object, depth: int = 0) -> Def | None:
        """The struct/enum/union def a type expression denotes (through
        ``&``, ``&mut``, ``*``, ``*mut``, type aliases), or None."""
        if e is None or depth > 16:
            return None
        while isinstance(e, A.Paren):
            e = e.inner
        if isinstance(e, A.Unary) and e.op in ("&", "&mut", "*"):
            return self.type_def_of_expr(e.operand, depth + 1)
        if isinstance(e, A.PtrType):
            return self.type_def_of_expr(e.pointee, depth + 1)
        if isinstance(e, A.DynType):
            # A view has its interface's members (phase 4h, decisions D-204).
            return self.type_def_of_expr(e.iface, depth + 1)
        if isinstance(e, A.Name):
            d = self.def_at_span(e.span)
            if d is None and e.span is not None and (e.span.start, e.span.end, "name") not in self.occ:
                d = self.module_scope.get(e.ident)  # not walked (yet)
            return self.as_type_def(d, depth)
        if isinstance(e, A.Field):
            d = self.def_at_span(e.name_span)
            if d is not None:
                return self.as_type_def(d, depth)
            base = self.type_def_of_expr(e.base, depth + 1)
            if base is not None:
                return self.as_type_def(self.member_lookup(base, e.name), depth)
        return None

    def as_type_def(self, d: Def | None, depth: int) -> Def | None:
        if d is None:
            return None
        if d.kind in TYPE_KINDS:
            return d
        if d.constraint is not None:
            return d.constraint  # `comptime W: Writer`: `W` has `Writer`'s members (phase 4g)
        if d.kind in ("const", "assoc_const", "local_const") and d.init_expr is not None:
            return self.type_def_of_expr(d.init_expr, depth + 1)  # `const P = Point`
        return None

    def value_type_def(self, d: Def | None, depth: int = 0) -> Def | None:
        """The struct/enum def of the value a value def holds (auto-deref)."""
        if d is None or depth > 16:
            return None
        if d.kind in TYPE_KINDS or d.kind in FN_KINDS:
            return None
        t = self.def_of_type(d.hir_type)
        if t is not None:
            return t
        if d.type_expr is not None:
            return self.type_def_of_expr(d.type_expr, depth + 1)
        if d.init_expr is not None:
            return self.expr_type_def(d.init_expr, depth + 1)
        return None

    def view_of(self, d: Def | None) -> str:
        """"mut" when the value of ``d`` is a `dyn I` view (made from `&mut
        x`), "shared" for a `dyn &I`, else "" (phase 4h): its HIR type, else
        its annotation, else a `dyn` conversion it is initialized with.  For
        a field its declared type, for a function its result (phase 4h
        review)."""
        if d is None:
            return ""
        ht = d.hir_type
        while isinstance(ht, T.RefType):
            ht = ht.pointee
        if isinstance(ht, T.DynType):
            return "mut" if ht.mut else "shared"
        if isinstance(ht, T.LinearDynType):
            return "linear"  # phase 5c: every member, the consuming ones marked
        te = d.type_expr
        while isinstance(te, A.Paren) or (isinstance(te, A.Unary) and te.op in ("&", "&mut")):
            te = te.inner if isinstance(te, A.Paren) else te.operand
        if isinstance(te, A.DynType):
            if te.linear:
                return "linear"
            return "shared" if te.shared else "mut"
        ie = d.init_expr
        while isinstance(ie, A.Paren):
            ie = ie.inner
        if isinstance(ie, A.DynConvert) and ie.linear:
            return "linear"
        if isinstance(ie, A.DynConvert):
            arg = ie.arg
            if isinstance(arg, A.Unary) and arg.op == "&":
                return "shared"
            return "mut"
        return ""

    def ret_type_def(self, d: Def | None, depth: int = 0) -> Def | None:
        if d is None or d.kind not in FN_KINDS:
            return None
        hf = d.hfunc
        if hf is not None:
            t = self.def_of_type(getattr(hf, "ret", None))
            if t is not None:
                return t
        return self.type_def_of_expr(d.type_expr, depth + 1)

    def def_of_type(self, ty: object) -> Def | None:
        """Def of a HIR type's struct/enum (through references and pointers)."""
        n = 0
        while ty is not None and n < 16:
            if isinstance(ty, (T.RefType, T.RawPtrType)):
                ty = ty.pointee
                n += 1
                continue
            uid = getattr(ty, "uid", None)
            if isinstance(uid, int):
                return self.struct_by_uid.get(uid)
            return None
        return None

    def expr_type_def(self, e: object, depth: int = 0) -> Def | None:
        """AST-level inference: the struct/enum def of an expression's value."""
        if e is None or depth > 16:
            return None
        while isinstance(e, A.Paren):
            e = e.inner
        if isinstance(e, A.Name):
            return self.value_type_def(self.def_at_span(e.span), depth + 1)
        if isinstance(e, A.StructLit):
            return self.type_def_of_expr(e.ty, depth + 1)
        if isinstance(e, A.DynConvert):
            return self.type_def_of_expr(e.iface, depth + 1)  # a view (phase 4h)
        if isinstance(e, A.Unary) and e.op in ("&", "&mut", "*"):
            return self.expr_type_def(e.operand, depth + 1)
        if isinstance(e, A.Field):
            m = self.def_at_span(e.name_span)
            if m is None:
                base = self.expr_type_def(e.base, depth + 1)
                if base is not None:
                    m = self.member_lookup(base, e.name)
            return self.value_type_def(m, depth + 1)
        if isinstance(e, A.Call):
            callee = e.callee
            while isinstance(callee, A.Paren):
                callee = callee.inner
            f = None
            if isinstance(callee, A.Name):
                f = self.def_at_span(callee.span)
            elif isinstance(callee, A.Field):
                f = self.def_at_span(callee.name_span)
            if f is not None and f.kind in FN_KINDS:
                return self.ret_type_def(f, depth + 1)
            return None
        if isinstance(e, A.Block):
            return self.expr_type_def(e.tail, depth + 1)
        if isinstance(e, A.If):
            return self.expr_type_def(e.then, depth + 1)
        return None


# ---------------------------------------------------------------------------
# Generic tree helpers


def unparen(e: object) -> object:
    while isinstance(e, A.Paren):
        e = e.inner
    return e


def is_literal_expr(e: object) -> bool:
    """An integer, float, char or bool literal (also negated): a pipeline
    topic sema copies to every `_` instead of binding a local (D-133)."""
    e = unparen(e)
    if isinstance(e, A.Unary) and e.op == "-":
        e = unparen(e.operand)
    return isinstance(e, (A.IntLit, A.FloatLit, A.CharLit, A.BoolLit))


_FIELD_NAMES: dict[type, tuple[str, ...]] = {}


def field_names(node: object) -> tuple[str, ...]:
    cls = type(node)
    names = _FIELD_NAMES.get(cls)
    if names is None:
        try:
            names = tuple(f.name for f in dataclasses.fields(node))
        except TypeError:
            names = ()
        _FIELD_NAMES[cls] = names
    return names


def node_children(node: object) -> list:
    """Child values of a dataclass node (lists/tuples flattened two levels)."""
    out: list = []
    for name in field_names(node):
        if name == "span":
            continue
        _collect(getattr(node, name, None), out, 0)
    return out


def _collect(v: object, out: list, depth: int) -> None:
    if v is None or isinstance(v, (str, bytes, int, float, bool, Span)):
        return
    if isinstance(v, (list, tuple)):
        if depth > 2:
            return
        for x in v:
            _collect(x, out, depth + 1)
        return
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        out.append(v)


def scrape_doc(text: str, decl_start: int) -> str | None:
    """``///`` lines directly above the line containing ``decl_start``."""
    line_start = text.rfind("\n", 0, decl_start) + 1
    lines: list[str] = []
    pos = line_start
    while pos > 0:
        prev_end = pos - 1  # the "\n" ending the previous line
        prev_start = text.rfind("\n", 0, prev_end) + 1
        line = text[prev_start:prev_end].strip()
        if line.startswith("///") and not line.startswith("////"):
            body = line[3:]
            if body.startswith(" "):
                body = body[1:]
            lines.append(body)
            pos = prev_start
            continue
        if line.startswith("@"):  # attributes between the doc and the item
            pos = prev_start
            continue
        break
    if not lines:
        return None
    lines.reverse()
    return "\n".join(lines)


def find_word(text: str, word: str, start: int, end: int, last: bool = True) -> int:
    """Offset of ``word`` as a whole identifier within text[start:end], or -1."""
    best = -1
    for m in IDENT_RE.finditer(text, start, end):
        if m.group(0) == word:
            if not last:
                return m.start()
            best = m.start()
    return best


# ---------------------------------------------------------------------------
# Pass 1: AST


class Scope:
    def __init__(self, parent: "Scope | None", owner: Def | None = None):
        self.parent = parent
        self.names: dict[str, Def] = {}
        if owner is None and parent is not None:
            owner = parent.owner
        self.owner = owner

    def define(self, name: str, d: Def) -> None:
        self.names[name] = d

    def lookup(self, name: str) -> Def | None:
        s: Scope | None = self
        while s is not None:
            d = s.names.get(name)
            if d is not None:
                return d
            s = s.parent
        return None


class AstIndexer:
    def __init__(self, idx: Index, src: object, scope: object = None):
        self.idx = idx
        self.src = src
        self.text = idx.text
        self.pending: list[tuple] = []
        # The module's resolve.ModuleScope (None without resolve): names that
        # are not this file's own resolve through its imports (phase 2.1).
        self.scope = scope if isinstance(scope, R.ModuleScope) else None
        # The `|>` tokens of the pipelines whose right-hand side is being
        # walked, innermost last (D-133); None for one in another file.
        self.pipes: list[tuple[int, int] | None] = []
        # The function whose body is being walked (a type constructor names
        # the type its `struct` expression makes, D-146).
        self.cur_fn: Def | None = None

    def own(self, span: object) -> bool:
        if not isinstance(span, Span):
            return False
        if span.expansion is not None:
            return False  # code a macro made (phase 4f, D-189): no occurrence, no type
        f = span.file
        return f is self.src or getattr(f, "path", None) == getattr(self.src, "path", None)

    def mk(self, kind: str, name: str, name_span: Span | None, node: object, parent: Def | None,
           whole: Span | None = None) -> Def | None:
        if name_span is None or not self.own(name_span):
            return None
        d = Def(kind, name, name_span.start, name_span.end, node, parent)
        if whole is not None and self.own(whole):
            d.start = min(whole.start, name_span.start)
            d.end = max(whole.end, name_span.end)
        doc = getattr(node, "doc", None) if node is not None else None
        if isinstance(doc, str):
            d.doc = doc
        elif (kind in SCRAPE_DOC_KINDS and not hasattr(node, "doc") and whole is not None
              and self.own(whole)):
            # Fields and variants carry no `doc` in the AST: read the `///`
            # lines above them from the text.
            d.doc = scrape_doc(self.text, whole.start)
        d.is_pub = bool(getattr(node, "is_pub", False))
        if parent is not None:
            parent.children.append(d)
        return self.idx.add_def(d)

    def ref(self, span: Span | None, d: Def | None, role: str = "name") -> None:
        if d is None or span is None or not self.own(span):
            return
        self.idx.add_occ(span.start, span.end, d, False, role, "ast")

    # -- items ----------------------------------------------------------------

    def run(self, module: A.Module) -> None:
        for a in getattr(module, "attrs", []) or []:
            self.record_attr(a)  # a module's own `@link(..)` lines (phase 6a)
        for item in module.items:
            try:
                self.declare_item(item, None, None, True)
            except Exception as exc:  # never let one item break the index
                self.idx.errors.append(f"declare {type(item).__name__}: {exc!r}")
        for attr in getattr(module, "attrs", []) or []:
            self.walk_generic(attr, Scope(None))
        # Type bodies (field types) and const initializers first, so member
        # resolution inside fn bodies can follow field and alias types
        # declared anywhere in the file.
        priority = {"type": 0, "const": 1}
        jobs = sorted(self.pending, key=lambda j: priority.get(j[0], 2))
        for job in jobs:
            try:
                self.run_job(job)
            except Exception as exc:
                self.idx.errors.append(f"walk {job[0]}: {exc!r}")

    def register(self, d: Def | None, owner: Def | None, top: bool) -> None:
        if d is None:
            return
        if owner is not None:
            if d.name not in owner.members:
                owner.members[d.name] = d
        elif top:
            if d.name not in self.idx.module_scope:
                self.idx.module_scope[d.name] = d

    def declare_item(self, item: object, parent: Def | None, owner: Def | None, top: bool) -> None:
        name_span = getattr(item, "name_span", None)
        if isinstance(name_span, Span) and name_span.expansion is not None and top:
            # An item a module-level macro call generated under a name the
            # macro made (phase 4f, D-189): a symbol at the call's range,
            # with nothing to rename there and no body to walk.
            self.generated_def(item, name_span)
            return
        if isinstance(item, A.MacroItem):
            self.walk_expr(item.expr, Scope(None, owner))
            return
        if isinstance(item, A.FnDecl):
            self.declare_fn(item, parent, owner, top)
        elif isinstance(item, A.ConstDecl):
            self.declare_const(item, parent, owner, top)
        elif isinstance(item, A.ExternBlock):
            kw = find_word(self.text, "extern", item.span.start, item.span.end, last=False)
            if kw < 0:
                kw = item.span.start
            name_span = Span(item.span.file, kw, min(item.span.end, kw + 6))
            blk = None
            if self.own(item.span):
                # A block a macro made (phase 6a) has no `extern` keyword here.
                blk = self.mk("extern_block", f'extern "{item.abi}"', name_span, item, parent, item.span)
            if blk is not None:
                self.idx.top.append(blk)
            for a in item.attrs:
                self.record_attr(a)  # `@link("z")` (phase 6a)
            for fn in item.fns:
                self.declare_fn(fn, blk, None, True)
        elif isinstance(item, A.ImportDecl):
            self.declare_import(item, parent, top)
        elif isinstance(item, A.TestDecl):
            kw = find_word(self.text, "test", item.span.start, item.span.end, last=False)
            if kw < 0:
                kw = item.span.start
            # `test "adds"`: the keyword through the name literal (phase 5a),
            # so hover works on both.
            end = min(item.span.end, kw + 4)
            label = f'test "{item.name}"'
            if item.name_span is not None and self.own(item.name_span):
                end = item.name_span.end
                label = "test " + self.text[item.name_span.start:item.name_span.end]  # as written
            name_span = Span(item.span.file, kw, end)
            d = self.mk("test", label, name_span, item, parent, item.span)
            if d is not None and parent is None:
                self.idx.top.append(d)
            if d is not None:
                # sema checks it as a function (phase 5a, D-211): HirLinker
                # links that function's type and body to this def.
                self.idx.fn_by_span[(item.span.start, item.span.end)] = d
            scope = Scope(None, owner)
            self.pending.append(("test_params", item, scope, owner))  # phase 5f (D-262)
            self.pending.append(("body", item.body, scope, d, owner))
        elif isinstance(item, A.ComptimeItem):
            self.pending.append(("body", item.body, Scope(None, owner), None, owner))
        elif isinstance(item, A.Node):
            # MacroItem and item kinds added later: named ones become symbols.
            name = getattr(item, "name", None)
            name_span = getattr(item, "name_span", None)
            if isinstance(name, str) and isinstance(name_span, Span):
                d = self.mk("item", name, name_span, item, parent, getattr(item, "span", None))
                if d is not None and parent is None:
                    self.idx.top.append(d)
                self.register(d, owner, top)
            self.pending.append(("generic", item, Scope(None, owner)))

    def declare_import(self, item: A.ImportDecl, parent: Def | None, top: bool) -> None:
        """An import binds a name (an ``import`` def, except for ``.*``).
        When resolve knows what it names (phase 2.1), its path segments
        refer to that module and item, and so do the uses of the bound name
        (its def then has no occurrence of its own: the name is the
        target's), so references and rename work across modules."""
        module, sym, is_item = self.import_targets(item)
        nsegs = len(item.seg_spans)
        target = None
        if sym is not None:
            target = self.symbol_def(sym)
        elif module is not None and not item.star and not is_item:
            target = self.module_def(module)
        if module is not None and nsegs > 0:
            k = nsegs - 1
            if is_item:
                k = nsegs - 2  # `a.b.Item`: `b` is the module
            if k >= 0:
                self.ref(item.seg_spans[k], self.module_def(module))
        if sym is not None and nsegs > 0:
            self.ref(item.seg_spans[nsegs - 1], target)
        if item.star:
            return
        name = item.alias if item.alias else (item.path[len(item.path) - 1] if item.path else "")
        if not name:
            return
        name_span = item.alias_span
        if name_span is None and nsegs > 0:
            name_span = item.seg_spans[nsegs - 1]
        if name_span is None:
            pos = find_word(self.text, name, item.span.start, item.span.end)
            if pos < 0:
                return
            name_span = Span(item.span.file, pos, pos + len(name))
        if target is not None and self.own(name_span) and item.alias_span is None:
            # Listed as a symbol of the file, but its name is the target's
            # (an alias, below, is a name of this file).
            d = Def("import", name, name_span.start, name_span.end, item, parent)
            d.start = item.span.start
            d.end = item.span.end
            d.is_pub = item.is_pub
            d.target = target
            self.idx.defs.append(d)
            self.idx.def_by_node[id(item)] = d
            self.idx.top.append(d)
            self.register(d, None, top)
            return
        d = self.mk("import", name, name_span, item, parent, item.span)
        if d is not None:
            d.target = target
            self.idx.top.append(d)
            self.register(d, None, top)

    def import_targets(self, item: A.ImportDecl) -> tuple[object, object, bool]:
        """(module, item symbol, is an item import) an import resolved to,
        from the resolve scope: (M, None, False) for a module or ``M.*``,
        (M, sym, True) for an item (sym None if it was not found)."""
        ms = self.scope
        if ms is None:
            return None, None, False
        for isym in ms.imports:
            if isym.decl is item:
                return isym.target, None, False
        for name in ms.item_imports:
            it = ms.item_imports[name]
            if it.decl is item:
                return it.from_module, it.target, True
        for star in ms.star_imports:
            if star.decl is item:
                return star.target, None, False
        return None, None, False

    def module_def(self, module: object) -> Def | None:
        """The external def of a module (named by its last segment, the name
        an import without alias binds): the start of its file."""
        if not isinstance(module, R.ModuleScope):
            return None
        span = Span(module.module.span.file, 0, 0)
        short = module.module_path
        if len(module.segs) > 0:
            short = module.segs[len(module.segs) - 1]
        d = self.idx.external("module", short, span, module.module_path)
        if d is None and module is self.scope:
            return None
        return d

    def symbol_def(self, sym: object) -> Def | None:
        """The def of a resolve symbol: this file's own def, or an external
        one for another module's item."""
        if isinstance(sym, R.ImportSymbol):
            decl = sym.decl
            if isinstance(decl, A.ImportDecl) and decl.alias_span is not None and sym.module is not self.scope:
                # `m.alias` through another module's `pub import x as alias`.
                return self.idx.external("import", sym.name, decl.alias_span)
            return self.module_def(sym.target)
        if not isinstance(sym, R.Symbol):
            return None
        decl = getattr(sym, "decl", None)
        if sym.module is self.scope or self.own(getattr(sym, "name_span", None)):
            if decl is not None:
                return self.idx.def_by_node.get(id(decl))
            return None
        kind = "item"
        if isinstance(sym, R.FnSymbol):
            kind = "fn"
            if sym.owner is not None:
                kind = "assoc_fn"
                if isinstance(decl, A.FnDecl) and len(decl.params) > 0 and decl.params[0].name == "self":
                    kind = "method"
        elif isinstance(sym, R.ExternFnSymbol):
            kind = "extern_fn"
        elif isinstance(sym, R.ConstSymbol):
            kind = "const" if sym.owner is None else "assoc_const"
            if isinstance(decl, A.ConstDecl):
                val = unparen(decl.value)
                if isinstance(val, A.StructType):
                    kind = "struct"
                elif isinstance(val, A.EnumType):
                    kind = "enum"
                elif isinstance(val, A.UnionType):
                    kind = "union"
        d = self.idx.external(kind, sym.name, sym.name_span)
        if d is not None and isinstance(sym, R.ConstSymbol):
            ct = sym.struct if sym.struct is not None else sym.enum
            if ct is not None:
                d.ctype = ct  # its kind (linear / free) for hover and semantic tokens
        return d

    def module_of_expr(self, e: object, scope: "Scope") -> object:
        """The module a path expression names (``util``, ``m.sub``), or None."""
        e = unparen(e)
        ms = self.scope
        if ms is None:
            return None
        if isinstance(e, A.Name):
            if scope.lookup(e.ident) is not None:
                return None
            cands = R.lookup_unqualified(ms, e.ident)
            if len(cands) == 1 and isinstance(cands[0], R.ImportSymbol):
                return cands[0].target
            return None
        if isinstance(e, A.Field):
            base = self.module_of_expr(e.base, scope)
            if isinstance(base, R.ModuleScope):
                sym = base.lookup(e.name)
                if isinstance(sym, R.ImportSymbol):
                    return sym.target
            # `std.meta` after `import std.meta`: the full module path names
            # the module when its first segment is not bound (D-178).
            segs: list[str] = []
            cur: object = e
            while isinstance(cur, A.Field):
                segs.append(cur.name)
                cur = unparen(cur.base)
            if isinstance(cur, A.Name) and scope.lookup(cur.ident) is None and \
                    len(R.lookup_unqualified(ms, cur.ident)) == 0:
                segs.append(cur.ident)
                segs.reverse()
                isym = R.import_by_path(ms, segs)
                if isym is not None:
                    return isym.target
        return None

    def declare_fn(self, fn: A.FnDecl, parent: Def | None, owner: Def | None, top: bool) -> None:
        if fn.is_extern:
            kind = "extern_fn"
        elif owner is None:
            kind = "fn"
        elif len(fn.params) > 0 and fn.params[0].name == "self":
            kind = "method"
        else:
            kind = "assoc_fn"
        d = self.mk(kind, fn.name, fn.name_span, fn, parent, fn.span)
        if d is None:
            return
        d.owner = owner
        d.type_expr = fn.ret
        self.idx.fn_by_span[(fn.span.start, fn.span.end)] = d
        if parent is None:
            self.idx.top.append(d)
        self.register(d, owner, top and owner is None)
        self.pending.append(("fn", fn, d, owner))

    def declare_const(self, c: A.ConstDecl, parent: Def | None, owner: Def | None, top: bool) -> None:
        val = unparen(c.value)  # None for a required constant of an interface (phase 4g)
        kind = None
        if isinstance(val, A.StructType):
            kind = "struct"
        elif isinstance(val, A.EnumType):
            kind = "enum"
        elif isinstance(val, A.UnionType):
            kind = "union"
        elif isinstance(val, A.InterfaceType):
            kind = "interface"  # its methods, defaults and constants are members (phase 4g)
        if kind is None:
            d = self.mk("assoc_const" if owner is not None else "const", c.name, c.name_span, c, parent, c.span)
            if d is None:
                return
            d.owner = owner
            d.type_expr = c.ty
            d.init_expr = c.value
            if parent is None:
                self.idx.top.append(d)
            self.register(d, owner, top)
            self.pending.append(("const", c, d, owner))
            return
        d = self.mk(kind, c.name, c.name_span, c, parent, c.span)
        if d is None:
            return
        d.owner = owner
        if parent is None:
            self.idx.top.append(d)
        self.register(d, owner, top)
        for f in getattr(val, "fields", []) or []:
            if isinstance(f, A.FieldDecl):
                fd = self.mk("field", f.name, f.name_span, f, d, f.span)
                if fd is not None:
                    fd.owner = d
                    fd.type_expr = f.ty
                    self.register(fd, d, False)
        for v in getattr(val, "variants", []) or []:
            if isinstance(v, A.VariantDecl):
                vd = self.mk("variant", v.name, v.name_span, v, d, v.span)
                if vd is not None:
                    vd.owner = d
                    vd.type_expr = v.payload
                    self.register(vd, d, False)
        for decl in getattr(val, "decls", []) or []:
            self.declare_item(decl, d, d, False)
        self.pending.append(("type", val, d))

    def run_job(self, job: tuple) -> None:
        kind = job[0]
        if kind == "fn":
            self.walk_fn(job[1], job[2], job[3], None)
        elif kind == "const":
            c, d, owner = job[1], job[2], job[3]
            scope = Scope(None, owner)
            self.walk_attrs(c, scope)
            self.walk_expr(c.ty, scope)
            self.walk_expr(c.value, scope)
        elif kind == "type":
            val, d = job[1], job[2]
            scope = Scope(None, d)
            self.walk_attrs(val, scope)
            for em in getattr(val, "embeds", []) or []:
                # An embedded interface: a reference to it, and its members
                # are this interface's too (phase 4g).
                self.walk_expr(em, scope)
                ed = self.idx.type_def_of_expr(em)
                if ed is not None and ed.kind == "interface" and d is not None and ed is not d:
                    d.embed_defs.append(ed)
            for f in getattr(val, "fields", []) or []:
                self.walk_expr(getattr(f, "ty", None), scope)
            for v in getattr(val, "variants", []) or []:
                self.walk_expr(getattr(v, "payload", None), scope)
            self.walk_expr(getattr(val, "tag_ty", None), scope)
        elif kind == "test_params":
            # `test "x" (env: Env, alloc: Allocator)` (phase 5f, D-262): the
            # parameters are locals of the body, as for a function.
            item, scope, owner = job[1], job[2], job[3]
            for p in item.params:
                self.walk_expr(p.ty, scope)
                if p.name == "_":
                    continue
                pd = self.mk("param", p.name, p.name_span, p, None, p.span)
                if pd is not None:
                    pd.type_expr = p.ty
                    pd.owner = owner
                    pd.visible_from = item.body.span.start
                    pd.visible_to = item.body.span.end
                    scope.define(p.name, pd)
        elif kind == "body":
            body, scope, d, owner = job[1], job[2], job[3], job[4]
            if isinstance(body, A.Node) and self.own(body.span):
                self.idx.fn_ranges.append(FnRange(body.span.start, body.span.end, d, owner))
            self.walk_expr(body, scope)
        elif kind == "generic":
            self.walk_generic(job[1], job[2])

    def walk_attrs(self, node: object, scope: Scope) -> None:
        for a in getattr(node, "attrs", []) or []:
            self.record_attr(a)
            self.walk_generic(a, scope)

    def record_attr(self, a: object) -> None:
        if isinstance(a, A.Attribute) and self.own(a.span):
            self.idx.ast_attrs[(a.span.start, a.span.end)] = a

    def walk_fn(self, fn: A.FnDecl, d: Def | None, owner: Def | None, outer: Scope | None) -> None:
        saved_pipes = self.pipes
        self.pipes = []  # a function body is outside every pipeline
        saved_fn = self.cur_fn
        if d is not None:
            self.cur_fn = d
        scope = Scope(outer, owner)
        self.walk_attrs(fn, scope)
        body = fn.body
        vis_from = fn.span.end
        vis_to = fn.span.end
        if body is not None:
            vis_from = body.span.start
            vis_to = body.span.end
        for p in fn.params:
            self.walk_expr(p.ty, scope)
            if p.name == "_":
                continue  # an unnamed parameter binds no name (D-133)
            pd = self.mk("param", p.name, p.name_span, p, None, p.span)
            if pd is not None:
                pd.type_expr = p.ty
                pd.owner = owner
                pd.visible_from = vis_from
                pd.visible_to = vis_to
                if p.is_comptime:
                    cd = self.idx.type_def_of_expr(p.ty)
                    if cd is not None and cd.kind == "interface":
                        pd.constraint = cd  # `comptime W: Writer` (phase 4g)
                scope.define(p.name, pd)
        self.walk_expr(fn.ret, scope)
        if body is not None:
            if self.own(body.span):
                self.idx.fn_ranges.append(FnRange(fn.span.start, body.span.end, d, owner))
            self.walk_expr(body, scope)
        self.pipes = saved_pipes
        self.cur_fn = saved_fn

    # -- names ------------------------------------------------------------------

    def resolve_name(self, name: str, scope: Scope) -> Def | None:
        d = scope.lookup(name)
        if d is not None:
            return d
        if name == "Self" and scope.owner is not None:
            return scope.owner
        d = self.idx.module_scope.get(name)
        if d is not None:
            if d.kind == "import" and d.target is not None and getattr(d.node, "alias", None) is None:
                return d.target  # the imported item / module itself (an alias stays a name here)
            return d
        if self.scope is not None:
            # Single-item and on-demand imports (spec 7.6).
            cands = R.lookup_unqualified(self.scope, name)
            if len(cands) == 1:
                return self.symbol_def(cands[0])
            if name == "Env" and len(cands) == 0:
                # The soft built-in `Env`: std.env's (phase 5f, D-255).
                graph = getattr(self.scope, "graph", None)
                ems = None
                if graph is not None:
                    ems = graph.by_module_path.get(R.ENV_MODULE)
                if ems is not None:
                    esym = ems.lookup("Env")
                    if esym is not None:
                        return self.symbol_def(esym)
        return None

    # -- expressions ------------------------------------------------------------

    def generated_def(self, item: object, name_span: Span) -> None:
        name = getattr(item, "name", None)
        if not isinstance(name, str) or name_span.expansion is None:
            return
        f = name_span.file
        if not (f is self.src or getattr(f, "path", None) == getattr(self.src, "path", None)):
            return
        kind = "const"
        if isinstance(item, A.FnDecl):
            kind = "fn"
        d = Def(kind, name, name_span.start, name_span.end, item, None)
        d.generated = True
        d.is_pub = bool(getattr(item, "is_pub", False))
        self.idx.defs.append(d)
        self.idx.top.append(d)
        if name not in self.idx.module_scope:
            self.idx.module_scope[name] = d

    def walk_expr(self, e: object, scope: Scope) -> None:
        if e is None:
            return
        if isinstance(e, A.RawGroup):
            # A raw `{ ... }` argument (phase 4f, D-181): its block parse is
            # walked as the code it may be (a block, an `Ast(K)`
            # argument); a DSL whose tokens parse as no block has none.
            if e.block is not None:
                self.walk_expr(e.block, scope)
            return
        if isinstance(e, A.Name) and e.ident == "_":
            # `_` never names a binding; in a right-hand side it is the
            # topic of the nearest pipeline (D-133).
            if len(self.pipes) > 0 and self.pipes[len(self.pipes) - 1] is not None and self.own(e.span):
                op = self.pipes[len(self.pipes) - 1]
                assert op is not None
                self.idx.topic_refs[(e.span.start, e.span.end)] = op
        elif isinstance(e, A.Name):
            self.ref(e.span, self.resolve_name(e.ident, scope))
        elif isinstance(e, A.Binary) and e.op == "|>":
            op: tuple[int, int] | None = None
            if e.op_span is not None and self.own(e.op_span):
                op = (e.op_span.start, e.op_span.end)
                self.idx.pipe_ops.append(op)
                self.idx.pipe_parts[op] = ((e.lhs.span.start, e.lhs.span.end), (e.rhs.span.start, e.rhs.span.end))
                if is_literal_expr(e.lhs):
                    self.idx.pipe_literal.add(op)
            self.walk_expr(e.lhs, scope)
            self.pipes.append(op)
            self.walk_expr(e.rhs, scope)
            self.pipes.pop()
        elif isinstance(e, A.Field):
            self.walk_expr(e.base, scope)
            if self.own(e.span):
                self.idx.ast_fields[(e.span.start, e.span.end)] = e
            module = self.module_of_expr(e.base, scope)
            if isinstance(module, R.ModuleScope):
                # `util.helper`: an item of another module (phase 2.1).
                self.ref(e.name_span, self.symbol_def(module.lookup(e.name)))
            else:
                self.ref(e.name_span, self.member_of(e))
        elif isinstance(e, A.Call):
            if self.own(e.span):
                self.idx.ast_calls[(e.span.start, e.span.end)] = e
            self.walk_expr(e.callee, scope)
            for a in e.args:
                self.walk_expr(a, scope)
        elif isinstance(e, A.BuiltinCall):
            # `@This()`, `@compile_error(msg)` (phase 4c): hovers.
            if self.own(e.span):
                self.idx.ast_builtins[(e.span.start, e.span.end)] = e
            for a in e.args:
                self.walk_expr(a, scope)
            for kw in e.kwargs:
                self.walk_expr(kw[1], scope)
        elif isinstance(e, A.StructLit):
            self.walk_expr(e.ty, scope)
            if self.own(e.span):
                self.idx.ast_struct_lits[(e.span.start, e.span.end)] = e
            sdef = self.idx.type_def_of_expr(e.ty)
            for fi in e.fields:
                self.walk_expr(fi.value, scope)
                if sdef is not None:
                    fd = sdef.members.get(fi.name)
                    if fd is not None and fd.kind == "field":
                        self.ref(fi.name_span, fd, field_role(fi.value, fi.name_span))
        elif isinstance(e, A.Binary) and e.op == "??":
            if e.op_span is not None and self.own(e.op_span):
                self.idx.coalesce_ops.append((e.op_span.start, e.op_span.end))
            self.walk_expr(e.lhs, scope)
            self.walk_expr(e.rhs, scope)
        elif isinstance(e, A.Block):
            inner = Scope(scope)
            end = e.span.end
            for s in e.stmts:
                self.walk_stmt(s, inner, end)
            self.walk_expr(e.tail, inner)
        elif isinstance(e, A.If):
            self.walk_expr(e.cond, scope)
            self.walk_expr(e.then, scope)
            self.walk_expr(e.else_, scope)
        elif isinstance(e, A.While):
            self.walk_expr(e.cond, scope)
            self.walk_expr(e.body, scope)
        elif isinstance(e, A.For):
            self.walk_expr(e.iter, scope)
            inner = Scope(scope)
            self.bind_pattern(e.pattern, inner, e.pattern.span.end, e.span.end, "binding")
            self.walk_expr(e.body, inner)
        elif isinstance(e, A.Match):
            self.walk_expr(e.scrutinee, scope)
            for arm in e.arms:
                inner = Scope(scope)
                pat = getattr(arm, "pattern", None)
                if isinstance(pat, A.Node):
                    self.bind_pattern(pat, inner, pat.span.end, arm.span.end, "binding")
                self.walk_expr(getattr(arm, "body", None), inner)
                for extra in node_children(arm):
                    if extra is not pat and extra is not getattr(arm, "body", None):
                        self.walk_generic(extra, inner)  # e.g. a future guard expression
        elif isinstance(e, A.Closure):
            for c in e.captures:
                if c.name == "_":
                    continue  # T035 / T034: `_` is no variable (D-133)
                d = self.resolve_name(c.name, scope)
                if d is not None and self.own(c.span):
                    pos = find_word(self.text, c.name, c.span.start, c.span.end)
                    if pos >= 0:
                        self.idx.add_occ(pos, pos + len(c.name), d, False, "name", "ast")
            saved_pipes = self.pipes
            self.pipes = []  # `_` in a closure body is no topic (T035, D-133)
            inner = Scope(scope)
            for p in e.params:
                self.walk_expr(p.ty, inner)
                if p.name == "_":
                    continue
                pd = self.mk("param", p.name, p.name_span, p, None, p.span)
                if pd is not None:
                    pd.type_expr = p.ty
                    pd.visible_from = e.body.span.start
                    pd.visible_to = e.body.span.end
                    inner.define(p.name, pd)
            self.walk_expr(e.ret, inner)
            self.walk_expr(e.body, inner)
            self.pipes = saved_pipes
        elif isinstance(e, (A.StructType, A.EnumType, A.UnionType)):
            # An anonymous type expression -- a type constructor's result
            # (phase 4b, decisions D-146): a type def of its own (named after
            # the constructor) whose fields, variants and fns are members, so
            # `List(u8).push(..)` and `self.len` resolve; its body sees the
            # constructor's parameters (`T`).
            tdef = self.anon_type_def(e)
            self.walk_attrs(e, scope)  # `@satisfies(Sink(T))` (phase 5.1c, D-294)
            inner = Scope(scope, tdef if tdef is not None else scope.owner)
            for f in getattr(e, "fields", []) or []:
                self.walk_expr(getattr(f, "ty", None), inner)
            for v in getattr(e, "variants", []) or []:
                self.walk_expr(getattr(v, "payload", None), inner)
            for decl in getattr(e, "decls", []) or []:
                if isinstance(decl, A.FnDecl):
                    fd = self.member_fn_def(decl, tdef)
                    self.walk_fn(decl, fd, tdef if tdef is not None else scope.owner, inner)
                else:
                    self.walk_generic(decl, inner)
        elif isinstance(e, A.Stmt):
            self.walk_stmt(e, scope, scope_end_hint(e))
        elif isinstance(e, A.Pattern):
            self.bind_pattern(e, scope, e.span.end, e.span.end, "binding")
        elif isinstance(e, A.FnDecl):
            self.walk_fn(e, None, scope.owner, None)
        else:
            self.walk_generic(e, scope)

    def anon_type_def(self, e: object) -> Def | None:
        """The type def of a ``struct`` / ``enum`` expression in a body (a
        type constructor's result, D-146): named after the function around
        it, with its fields and variants as members."""
        span = getattr(e, "span", None)
        if not self.own(span):
            return None
        kind = "struct"
        if isinstance(e, A.EnumType):
            kind = "enum"
        elif isinstance(e, A.UnionType):
            kind = "union"
        name = kind
        if self.cur_fn is not None:
            name = self.cur_fn.name
        d = Def(kind, name, span.start, span.start, e, None)
        d.start = span.start
        d.end = span.end
        for f in getattr(e, "fields", []) or []:
            if isinstance(f, A.FieldDecl):
                fd = self.mk("field", f.name, f.name_span, f, d, f.span)
                if fd is not None:
                    fd.owner = d
                    fd.type_expr = f.ty
                    d.members[f.name] = fd
        for v in getattr(e, "variants", []) or []:
            if isinstance(v, A.VariantDecl):
                vd = self.mk("variant", v.name, v.name_span, v, d, v.span)
                if vd is not None:
                    vd.owner = d
                    vd.type_expr = v.payload
                    d.members[v.name] = vd
        for c in getattr(e, "decls", []) or []:
            if isinstance(c, A.ConstDecl):
                # An associated constant (`Box(u8).K`, decisions D-153).
                cd = self.mk("assoc_const", c.name, c.name_span, c, d, c.span)
                if cd is not None:
                    cd.owner = d
                    cd.type_expr = c.ty
                    cd.init_expr = c.value
                    d.members[c.name] = cd
        self.idx.type_by_name_span[(span.start, span.end)] = d
        return d

    def member_fn_def(self, fn: A.FnDecl, owner: Def | None) -> Def | None:
        """The def of a fn declared in a type constructor's ``struct`` (D-146):
        a member of its type def, linked to its HIR by declaration span."""
        if owner is None:
            return None
        kind = "assoc_fn"
        if len(fn.params) > 0 and fn.params[0].name == "self":
            kind = "method"
        d = self.mk(kind, fn.name, fn.name_span, fn, owner, fn.span)
        if d is None:
            return None
        d.owner = owner
        d.type_expr = fn.ret
        owner.members[fn.name] = d
        self.idx.fn_by_span[(fn.span.start, fn.span.end)] = d
        return d

    def walk_generic(self, node: object, scope: Scope) -> None:
        for child in node_children(node):
            if isinstance(child, A.Node):
                self.walk_expr(child, scope)

    def walk_stmt(self, s: object, scope: Scope, block_end: int) -> None:
        if isinstance(s, A.Let):
            self.walk_expr(s.ty, scope)
            self.walk_expr(s.value, scope)
            pat = s.pattern
            if isinstance(pat, A.BindPat):
                d = self.bind_one(pat.name, pat.span, pat, scope, s.span.end, block_end, "let", s.span)
                if d is not None:
                    d.type_expr = s.ty
                    d.init_expr = s.value
            else:
                self.bind_pattern(pat, scope, s.span.end, block_end, "binding")
        elif isinstance(s, A.Var):
            self.walk_expr(s.ty, scope)
            self.walk_expr(s.value, scope)
            if s.name == "_":
                return  # `var _ = e` binds no name (D-133)
            d = self.bind_one(s.name, s.name_span, s, scope, s.span.end, block_end, "var", s.span)
            if d is not None:
                d.mutable = True
                d.type_expr = s.ty
                d.init_expr = s.value
        elif isinstance(s, A.ConstStmt):
            c = s.decl
            self.walk_expr(c.ty, scope)
            self.walk_expr(c.value, scope)
            d = self.bind_one(c.name, c.name_span, c, scope, s.span.end, block_end, "local_const", c.span)
            if d is not None:
                d.type_expr = c.ty
                d.init_expr = c.value
        elif isinstance(s, A.Assign):
            tgt0 = unparen(s.target)
            if not (isinstance(tgt0, A.Name) and tgt0.ident == "_" and s.op == "="):
                self.walk_expr(s.target, scope)  # `_ = e` discards: no topic (D-133)
            self.walk_expr(s.value, scope)
            tgt = unparen(s.target)
            if isinstance(tgt, A.Name) and self.own(tgt.span):
                o = self.idx.occ.get((tgt.span.start, tgt.span.end, "name"))
                if o is not None:
                    o.write = True
        elif isinstance(s, A.ExprStmt):
            self.walk_expr(s.expr, scope)
        elif isinstance(s, A.Defer):
            self.walk_expr(s.body, scope)
        elif isinstance(s, A.ErrDefer):
            self.walk_expr(s.call, scope)
        else:
            self.walk_generic(s, scope)

    def bind_one(self, name: str, span: Span, node: object, scope: Scope, vis_from: int, vis_to: int,
                 kind: str, whole: Span | None) -> Def | None:
        d = self.mk(kind, name, span, node, None, whole)
        if d is None:
            return None
        d.visible_from = vis_from
        d.visible_to = vis_to
        d.owner = scope.owner
        scope.define(name, d)
        return d

    def bind_pattern(self, p: object, scope: Scope, vis_from: int, vis_to: int, kind: str,
                     or_names: dict | None = None) -> None:
        if p is None:
            return
        if isinstance(p, A.BindPat):
            if or_names is not None and p.name in or_names:
                self.ref(p.span, or_names[p.name])
                return
            if p.name == "_":
                return
            self.bind_one(p.name, p.span, p, scope, vis_from, vis_to, kind, p.span)
        elif isinstance(p, A.WildPat):
            return
        elif isinstance(p, A.LitPat):
            self.walk_expr(p.value, scope)
        elif isinstance(p, A.EnumPat):
            self.walk_expr(p.path, scope)
            self.bind_pattern(p.sub, scope, vis_from, vis_to, kind, or_names)
        elif isinstance(p, A.StructPat):
            self.walk_expr(p.path, scope)
            if self.own(p.span):
                self.idx.ast_struct_pats[(p.span.start, p.span.end)] = p
            sdef = self.idx.type_def_of_expr(p.path)
            for fp in p.fields:
                if sdef is not None:
                    fd = sdef.members.get(fp.name)
                    if fd is not None and fd.kind == "field":
                        role = "name"
                        sub = fp.pattern
                        if isinstance(sub, A.BindPat) and same_span(sub.span, fp.name_span):
                            role = "field"
                        self.ref(fp.name_span, fd, role)
                self.bind_pattern(fp.pattern, scope, vis_from, vis_to, kind, or_names)
        elif isinstance(p, A.TuplePat):
            for sub in p.elems:
                self.bind_pattern(sub, scope, vis_from, vis_to, kind, or_names)
        elif isinstance(p, A.OrPat):
            if not p.alts:
                return
            before = dict(scope.names)
            self.bind_pattern(p.alts[0], scope, vis_from, vis_to, kind, or_names)
            names = dict(or_names or {})
            for n, d in scope.names.items():
                if before.get(n) is not d:
                    names[n] = d
            for alt in p.alts[1:]:
                self.bind_pattern(alt, scope, vis_from, vis_to, kind, names)
        else:
            for child in node_children(p):
                if isinstance(child, A.Pattern):
                    self.bind_pattern(child, scope, vis_from, vis_to, kind, or_names)
                elif isinstance(child, A.Node):
                    self.walk_expr(child, scope)

    def member_of(self, e: A.Field) -> Def | None:
        """AST-level resolution of ``base.name``: an associated item / variant
        of a type path, or a field / method of a value of known type."""
        tdef = self.idx.type_def_of_expr(e.base)
        if tdef is not None:
            m = self.idx.member_lookup(tdef, e.name)
            if m is not None:
                return m
        base = unparen(e.base)
        if isinstance(base, (A.Name, A.Field)):
            bd = self.idx.def_at_span(base.span if isinstance(base, A.Name) else base.name_span)
            if bd is not None and bd.kind in TYPE_KINDS:
                return None  # unknown associated item of a known type
        vdef = self.idx.expr_type_def(e.base)
        if vdef is not None:
            m = self.idx.member_lookup(vdef, e.name)
            if m is not None and m.kind in ("field", "method", "assoc_fn", "assoc_const"):
                return m
        return None


def same_span(a: object, b: object) -> bool:
    return (isinstance(a, Span) and isinstance(b, Span) and a.start == b.start and a.end == b.end)


def field_role(value: object, name_span: Span) -> str:
    """``"field"`` for a shorthand field init ``P { x }`` (the value is the
    name itself), else ``"name"``."""
    if isinstance(value, A.Name) and same_span(value.span, name_span):
        return "field"
    return "name"


def scope_end_hint(s: object) -> int:
    span = getattr(s, "span", None)
    if isinstance(span, Span):
        return span.end
    return 0


# ---------------------------------------------------------------------------
# Pass 2: HIR


_SYMBOL_CLASSES = tuple(c for c in (getattr(H, "HLocal", None), getattr(H, "HFunction", None),
                                    getattr(H, "HExtern", None), getattr(H, "HProgram", None))
                        if isinstance(c, type))
_FUNC_CLASSES = tuple(c for c in (getattr(H, "HFunction", None), getattr(H, "HExtern", None))
                      if isinstance(c, type))


# Control-flow expressions whose type is noise when hovering a keyword or
# whitespace somewhere inside them.
BLOCK_LIKE = ("HBlock", "HIf", "HWhile", "HLoop", "HMatch", "HFor", "HMatchArm", "HDefer", "HUnrolled",
              "HErrDefer")


def is_hir_node(v: object) -> bool:
    if not dataclasses.is_dataclass(v) or isinstance(v, type):
        return False
    if isinstance(v, _SYMBOL_CLASSES) or isinstance(v, T.Type):
        return False
    mod = type(v).__module__
    return mod == H.__name__ or mod.startswith(H.__name__ + "_") or mod.startswith(H.__name__ + ".")


def hir_children(node: object) -> list:
    out = []
    for c in node_children(node):
        if is_hir_node(c):
            out.append(c)
    return out


def is_error_type(ty: object) -> bool:
    return ty is None or type(ty).__name__ == "ErrorType"


class HirLinker:
    def __init__(self, idx: Index, src: object, hprog: object, scope: object,
                 program: "ProgramIndex | None" = None):
        self.idx = idx
        self.src = src
        self.hprog = hprog
        self.scope = scope
        self.program = program
        self.order = 0
        self.linked_syms: set[int] = set()
        # The defs of `struct` expressions whose field types are set, and
        # the constructed types that set them (decisions D-153).
        self.typed_defs: set[int] = set()

    def own(self, span: object) -> bool:
        if not isinstance(span, Span):
            return False
        if span.expansion is not None:
            return False  # code a macro made (phase 4f, D-189): no occurrence, no type
        f = span.file
        return f is self.src or getattr(f, "path", None) == getattr(self.src, "path", None)

    def run(self) -> None:
        self.idx.has_hir = True
        self.link_macros()
        self.link_unsafe()
        for f in list(getattr(self.hprog, "prechecks", []) or []) + list(getattr(self.hprog, "functions", []) or []):
            # The field types of a `struct` expression's def are those of
            # the type whose member body is linked there (the first one,
            # like ``bodies`` below; decisions D-153).
            owner = getattr(f, "owner", None)
            if owner is not None and getattr(owner, "constructed", False) and self.own(getattr(f, "span", None)):
                self.link_type(owner)
        for entry in list(getattr(self.hprog, "literal_topics", []) or []):
            op, lit = entry
            if self.own(op) and (op.start, op.end) not in self.idx.pipe_constants:
                self.idx.pipe_constants[(op.start, op.end)] = lit
        for entry in list(getattr(self.hprog, "instance_calls", []) or []):
            name, sig = entry
            if self.own(name):
                self.idx.instance_calls[(name.start, name.end)] = sig
        for entry in list(getattr(self.hprog, "type_calls", []) or []):
            name, ty = entry
            if self.own(name):
                self.idx.type_calls[(name.start, name.end)] = ty
        for entry in list(getattr(self.hprog, "reflect_uses", []) or []):
            # `Point.size`: the type, member and value sema found (D-154).
            name, rty, member, text = entry
            if self.own(name):
                self.idx.reflect_members.setdefault((name.start, name.end), []).append((rty, member, text))
        for entry in list(getattr(self.hprog, "this_uses", []) or []):
            tspan, tty = entry
            if self.own(tspan):
                self.idx.this_types[(tspan.start, tspan.end)] = tty
        for entry in list(getattr(self.hprog, "compile_errors", []) or []):
            cspan, msg = entry
            if self.own(cspan):
                self.idx.compile_errors[(cspan.start, cspan.end)] = msg
        for entry in list(getattr(self.hprog, "embed_uses", []) or []):
            espan, ety, printed, real = entry
            if self.own(espan):
                self.idx.embed_uses[(espan.start, espan.end)] = (ety, printed, real)
        for entry in list(getattr(self.hprog, "view_uses", []) or []):
            vspan, vty, concrete, text = entry
            if self.own(vspan) and (vspan.start, vspan.end) not in self.idx.view_uses:
                self.idx.view_uses[(vspan.start, vspan.end)] = (vty, concrete, text)
        for entry in list(getattr(self.hprog, "iface_uses", []) or []):
            # A member of another module's interface used here (`w.write_all`
            # through a `dyn io.Writer`; phase 5c): linked to its declaration.
            uspan, uit, uname = entry
            if not self.own(uspan) or (uspan.start, uspan.end, "name") in self.idx.occ:
                continue
            um = uit.member(uname) if isinstance(uit, T.InterfaceType) else None
            udecl = getattr(um, "decl", None)
            ustart = getattr(udecl, "name_span", None)
            if ustart is None or self.own(ustart):
                continue
            ukind = "method" if isinstance(udecl, A.FnDecl) else "assoc_const"
            ud = self.idx.external(ukind, uname, ustart)
            if ud is not None:
                self.idx.add_occ(uspan.start, uspan.end, ud, False, "name", "hir")
        for entry in list(getattr(self.hprog, "ldyn_uses", []) or []):
            lspan, lty, boxed, member = entry
            if self.own(lspan) and (lspan.start, lspan.end) not in self.idx.ldyn_uses:
                self.idx.ldyn_uses[(lspan.start, lspan.end)] = (lty, boxed, member)
        for entry in list(getattr(self.hprog, "member_uses", []) or []):
            # `Box(u8).K`: the constant of the constructor's `struct`
            # (decisions D-153).
            name, csym = entry
            cdecl = getattr(csym, "decl", None)
            cd = self.idx.def_by_node.get(id(cdecl)) if cdecl is not None else None
            if cd is not None and self.own(name):
                if cd.const_value is None:
                    cd.const_value = getattr(csym, "value", None)
                self.idx.add_occ(name.start, name.end, cd, False, "name", "hir")
        if self.scope is not None:
            for sym in list(getattr(self.scope, "order", []) or []):
                self.link_symbol(sym)
        types = []
        for attr in ("structs", "enums", "unions", "types"):
            v = getattr(self.hprog, attr, None)
            if isinstance(v, list):
                types.extend(v)
        for st in types:
            self.link_type(st)
        funcs = list(getattr(self.hprog, "functions", []) or [])
        for f in funcs + list(getattr(self.hprog, "externs", []) or []):
            span = getattr(f, "span", None)
            if self.own(span):
                d = self.idx.fn_by_span.get((span.start, span.end))
                if d is not None and d.hfunc is None and getattr(f, "instance_text", "") == "":
                    d.hfunc = f
                    d.hir_type = getattr(f, "ret", None)
                text = getattr(f, "instance_short", "") or getattr(f, "instance_text", "")
                if text:
                    self.idx.instances_of.setdefault((span.start, span.end), []).append(text)
        # One HIR body per declaration (phase 4b, decisions D-147): a
        # generic's pre-check function when it has one (typed with `T`),
        # else its first instance; so `expr_types` holds one entry per span.
        bodies: list[object] = []
        chosen: dict[tuple[int, int], object] = {}
        comptime_fns = list(getattr(self.hprog, "comptime_fns", []) or [])  # phase 4e: macros and the like
        for f in list(getattr(self.hprog, "prechecks", []) or []) + funcs + comptime_fns:
            span = getattr(f, "span", None)
            if not self.own(span):
                continue
            key = (span.start, span.end)
            if key in chosen:
                continue
            chosen[key] = f
            bodies.append(f)
            text = getattr(f, "instance_short", "") or getattr(f, "instance_text", "")
            owner = getattr(f, "owner", None)
            if text == "" and getattr(owner, "constructed", False) and not getattr(owner, "precheck_only", False):
                text = getattr(f, "name", "")  # a member of a constructed type: `Box(u8).get` (D-153)
            if text and not getattr(f, "precheck", False):
                self.idx.body_instance[key] = text
        for f in bodies:
            for loc in list(getattr(f, "params", []) or []) + list(getattr(f, "locals", []) or []):
                self.link_local(loc)
            body = getattr(f, "body", None)
            if body is not None:
                self.walk(body)
        self.link_view_members()
        self.link_untaken()

    def link_untaken(self) -> None:
        """The names sema resolved in untaken `comptime if` branches (phase
        4i, decisions D-208; ``HProgram.untaken_uses``): no HIR exists there,
        so each use is linked to the def of what it names -- an item by its
        declaration (another module's: an external def, like the AST pass's
        ``symbol_def``), a local by its declaration's span (the AST pass
        declared the branch's own locals) -- so definition, references,
        highlight, rename and semantic tokens include them."""
        uses = list(getattr(self.hprog, "untaken_uses", []) or [])
        if len(uses) == 0:
            return
        # Uses another instance type-checks (it takes the branch): linked,
        # but no untaken note, whichever instance's body HIR came from.
        checked: set[tuple[int, int]] = set()
        for cs in list(getattr(self.hprog, "untaken_checked", []) or []):
            if self.own(cs):
                checked.add((cs.start, cs.end))
        resolver = AstIndexer(self.idx, self.src, self.scope)
        for entry in uses:
            span, target, def_span = entry
            if not self.own(span):
                continue
            d: Def | None = None
            if isinstance(target, R.Symbol):
                d = resolver.symbol_def(target)
            elif isinstance(def_span, Span) and self.own(def_span):
                d = self.idx.local_by_span.get((def_span.start, def_span.end))
            if d is None:
                continue
            text = self.idx.text[span.start:span.end]
            if text != d.name:
                continue  # `Self`, a macro call's span: not the name itself
            prev = self.idx.occ.get((span.start, span.end, "name"))
            if prev is not None and prev.source == "hir":
                # Another instance takes this branch and checked the name:
                # that use, with its type, is the one to show (D-208).
                continue
            is_def = isinstance(def_span, Span) and same_span(span, def_span)
            self.idx.add_occ(span.start, span.end, d, is_def, "name", "hir")
            if (span.start, span.end) not in checked:
                self.idx.untaken_spans.add((span.start, span.end))

    def link_view_members(self) -> None:
        """A member used through a view (phase 4h review, decisions D-205):
        its name is an occurrence of the interface member, also where the
        AST walk cannot type the receiver (`arr[0].get()`), so hover and
        definition work there too.  Run last: the interface defs are bound
        to their types by then."""
        for entry in list(getattr(self.hprog, "view_uses", []) or []):
            vspan, vty, concrete, _text = entry
            if concrete is not None or not isinstance(vty, T.DynType) or not self.own(vspan):
                continue
            if (vspan.start, vspan.end, "name") in self.idx.occ:
                continue
            name = self.idx.text[vspan.start:vspan.end]
            if IDENT_RE.fullmatch(name) is None:
                continue  # an upcast: the whole `dyn J(v)`
            idef = self.idx.struct_by_uid.get(vty.iface.uid)
            m = self.idx.member_lookup(idef, name)
            if m is not None:
                self.idx.add_occ(vspan.start, vspan.end, m, False, "name", "hir")

    def link_unsafe(self) -> None:
        """Phase 7b (decisions D-437): count this file's `unsafe` sites for
        the code lens, and note each macro-made one at its call for the
        macro's hover.  A macro-made site is the file's where the macro was
        called (the audit lists it there too)."""
        for site in H.unsafe_sites(self.hprog):
            origin = site.origin
            if origin is None:
                if self.own(site.span):
                    self.idx.unsafe_total += 1
                continue
            if not self.own(origin.call):
                continue
            self.idx.unsafe_total += site.copies
            self.idx.unsafe_macro += site.copies
            what = "`unsafe fn`" if site.kind == "fn" else "`unsafe` block"
            where = origin.def_span.file.path + ":" + str(origin.def_span.line)
            self.idx.macro_unsafe.setdefault(origin.call.start, []).append(
                f"makes an {what}, attributed to the macro `{origin.macro}` (defined at {where}); "
                "`charmi0 audit` lists it here")

    def link_macros(self) -> None:
        """Phase 4f (decisions D-189): each macro call sema expanded in this
        file (hover: the macro's signature and the expansion's text), and
        the raw `{ ... }` arguments read as `Tokens` (no rename inside)."""
        for entry in list(getattr(self.hprog, "expansions", []) or []):
            call, callee, sig, text = entry
            if self.own(call) and self.own(callee):
                self.idx.macro_calls.append((callee.start, callee.end, sig, text))
        for sp in list(getattr(self.hprog, "raw_token_args", []) or []):
            if self.own(sp):
                self.idx.raw_token_args.append((sp.start, sp.end))
        for entry in list(getattr(self.hprog, "type_uses", []) or []):
            tsp, tty, what = entry
            if self.own(tsp) and tsp.expansion is None:
                self.idx.tuple_types[(tsp.start, tsp.end)] = (tty, what)
            elif what == "type_of" and isinstance(tsp, Span) and self.own(MC.strip_link(tsp)):
                # Made by a macro (its span is the call's): `fmt`'s
                # `@type_of(args)`, for the call's hover (phase 5e, D-252).
                self.idx.macro_types.setdefault(tsp.start, []).append(tty)

    def link_symbol(self, sym: object) -> None:
        if sym is None or id(sym) in self.linked_syms:
            return
        self.linked_syms.add(id(sym))
        decl = getattr(sym, "decl", None)
        d = self.idx.def_by_node.get(id(decl)) if decl is not None else None
        if d is None:
            return
        hfn = getattr(sym, "hfn", None)
        if hfn is None:
            hfn = getattr(sym, "hext", None)
        if hfn is not None:
            d.hfunc = hfn
            d.hir_type = getattr(hfn, "ret", None)
        if hasattr(sym, "value") and getattr(sym, "state", None) is not None:
            d.const_value = getattr(sym, "value", None)
        for attr in ("struct", "enum", "type_value"):
            ct = getattr(sym, attr, None)
            if isinstance(ct, T.Type) and getattr(ct, "uid", None) is not None:
                self.bind_type(d, ct)
        cv = d.const_value
        tv = getattr(cv, "type_value", None)
        if d.kind in TYPE_KINDS and isinstance(tv, T.Type) and getattr(tv, "uid", None) is not None:
            self.bind_type(d, tv)
        if cv is not None and getattr(cv, "kind", None) in ("int", "float", "bool"):
            d.hir_type = getattr(cv, "ty", None)

    def bind_type(self, d: Def, ct: object) -> None:
        if d.ctype is ct:
            return
        d.ctype = ct
        self.idx.struct_by_uid[ct.uid] = d
        self.link_type(ct)

    def link_type(self, st: object) -> None:
        uid = getattr(st, "uid", None)
        if not isinstance(uid, int):
            return
        d = self.idx.struct_by_uid.get(uid)
        if d is None:
            span = getattr(st, "span", None)
            if self.own(span):
                d = self.idx.type_by_name_span.get((span.start, span.end))
                if d is not None:
                    d.ctype = st
                    self.idx.struct_by_uid[uid] = d
        if d is None:
            return
        if getattr(st, "constructed", False):
            # One def for every type a `struct` expression made: the first
            # type linked (the one of the body linked there) types its
            # fields (decisions D-153).
            if uid in self.typed_defs or id(d) in self.typed_defs:
                return
            self.typed_defs.add(id(d))
            self.typed_defs.add(uid)
        for f in list(getattr(st, "fields", []) or []):
            fd = d.members.get(getattr(f, "name", ""))
            if fd is not None and fd.kind == "field":
                fd.hir_type = getattr(f, "ty", None)
        for v in list(getattr(st, "variants", []) or []):
            vd = d.members.get(getattr(v, "name", ""))
            if vd is not None and vd.kind == "variant":
                vd.hir_type = getattr(v, "payload", None)
        assoc = getattr(st, "assoc", None)
        if isinstance(assoc, dict):
            for asym in list(assoc.values()):
                self.link_symbol(asym)

    def link_local(self, loc: object) -> Def | None:
        span = getattr(loc, "span", None)
        if not self.own(span) or getattr(loc, "topic", False):
            return None  # a pipeline's hidden `_` has no def of its own (D-133)
        d = self.idx.local_by_span.get((span.start, span.end))
        if d is None:
            return None
        d.hlocal = loc
        d.hir_type = getattr(loc, "ty", None)
        if isinstance(d.hir_type, T.Type):
            known = False
            for t in d.hir_types:
                if t is d.hir_type or t == d.hir_type:
                    known = True
            if not known:
                d.hir_types.append(d.hir_type)  # one per unrolled iteration (D-161)
        if getattr(loc, "mutable", False):
            d.mutable = True
        return d

    def func_def(self, f: object) -> Def | None:
        span = getattr(f, "span", None)
        if not isinstance(span, Span):
            return None
        if not self.own(span):
            # A function of another module: its name in that file (phase 2.1).
            if self.program is None:
                return None
            hit = self.program.fn_name(span)
            if hit is None:
                return None
            return self.idx.external(hit[1], hit[0].name, hit[0].name_span)
        return self.idx.fn_by_span.get((span.start, span.end))

    def walk(self, root: object) -> None:
        stack = [root]
        seen: set[int] = set()
        while stack:
            node = stack.pop()
            if id(node) in seen:
                continue
            seen.add(id(node))
            try:
                self.visit(node)
            except Exception as exc:
                self.idx.errors.append(f"hir {type(node).__name__}: {exc!r}")
            kids = hir_children(node)
            i = len(kids) - 1
            while i >= 0:
                stack.append(kids[i])
                i -= 1

    def visit(self, node: object) -> None:
        span = getattr(node, "span", None)
        if not self.own(span):
            return
        self.order += 1
        ty = getattr(node, "ty", None)
        if isinstance(ty, T.Type) and type(node).__name__ not in BLOCK_LIKE:
            self.idx.expr_types.append((span.start, span.end, self.order, ty))
        text = self.idx.text[span.start:span.end]
        for fname in field_names(node):
            v = getattr(node, fname, None)
            if isinstance(v, getattr(H, "HLocal", ())):
                d = self.link_local(v)
                if d is not None and not same_span(span, getattr(v, "span", None)) and text == v.name:
                    self.idx.add_occ(span.start, span.end, d, False, "name", "hir")
            elif _FUNC_CLASSES and isinstance(v, _FUNC_CLASSES):
                fd = self.func_def(v)
                if fd is None:
                    continue
                if text == fd.name:
                    self.idx.add_occ(span.start, span.end, fd, False, "name", "hir")
                else:
                    call = self.idx.ast_calls.get((span.start, span.end))
                    if call is not None:
                        callee = unparen(call.callee)
                        if isinstance(callee, A.Name) and callee.ident == fd.name:
                            self.idx.add_occ(callee.span.start, callee.span.end, fd, False, "name", "hir")
                        elif isinstance(callee, A.Field) and callee.name == fd.name:
                            self.idx.add_occ(callee.name_span.start, callee.name_span.end, fd, False,
                                             "name", "hir")
        cls = type(node).__name__
        if cls == "HBlock":
            self.visit_block(node)
        elif cls == "HMatch":
            self.visit_match(node)
        elif cls == "HField":
            self.visit_field(node, span)
        elif cls == "HStructLit":
            self.visit_struct_lit(node, span)
        elif cls == "HPatStruct":
            self.visit_struct_pat(node, span)
        elif cls == "HUnrolled":
            self.visit_unrolled(node)
        elif cls == "HErrDefer":
            self.visit_errdefer(node)

    def visit_errdefer(self, node: object) -> None:
        """An ``HErrDefer`` (phase 5.1, D-290): its keyword and the values
        its call names, for the hover on `errdefer`."""
        kw = getattr(node, "kw_span", None)
        if not self.own(kw):
            return
        names: list[str] = []
        for n in list(getattr(node, "named", []) or []):
            nspan = getattr(n, "span", None)
            if isinstance(nspan, Span) and self.own(nspan):
                t = self.idx.text[nspan.start:nspan.end]
                if t not in names:
                    names.append(t)
        self.idx.errdefers[(kw.start, kw.end)] = names

    def visit_unrolled(self, node: object) -> None:
        """An unrolled `comptime for` (phase 4c, decisions D-156): its body
        was checked once per iteration, so a span has one type per
        iteration; record the distinct ones in iteration order.  The loop
        pattern's names get their element type and the iterations' labels
        (D-161)."""
        labels = [str(x) for x in list(getattr(node, "labels", []) or [])]
        for entry in list(getattr(node, "bindings", []) or []):
            bspan, bty = entry
            if not self.own(bspan):
                continue
            bd = self.idx.local_by_span.get((bspan.start, bspan.end))
            if bd is not None:
                bd.hir_type = bty
                bd.unroll_labels = labels
        for blk in list(getattr(node, "blocks", []) or []):
            stack = [blk]
            seen: set[int] = set()
            while stack:
                n = stack.pop()
                if id(n) in seen:
                    continue
                seen.add(id(n))
                nspan = getattr(n, "span", None)
                nty = getattr(n, "ty", None)
                if (self.own(nspan) and isinstance(nty, T.Type) and type(n).__name__ not in BLOCK_LIKE
                        and type(n).__name__ != "HUnrolled"):
                    lst = self.idx.unrolled_types.setdefault((nspan.start, nspan.end), [])
                    found = False
                    for t in lst:
                        if t is nty or t == nty:
                            found = True
                    if not found:
                        lst.append(nty)
                kids = hir_children(n)
                i = len(kids) - 1
                while i >= 0:
                    stack.append(kids[i])
                    i -= 1

    def visit_block(self, node: object) -> None:
        """The ``HBlock`` of a pipeline ``lhs |> rhs`` (``end_span`` the
        ``|>`` token, a first ``let`` of its hidden local ``_``, D-133):
        record the topic and result types."""
        es = getattr(node, "end_span", None)
        if not self.own(es):
            return
        key = (es.start, es.end)
        if self.idx.text[es.start:es.end] != "|>" or key in self.idx.pipe_types:
            return
        stmts = getattr(node, "stmts", None) or []
        if len(stmts) == 0:
            return
        pat = getattr(stmts[0], "pattern", None)
        local = getattr(pat, "local", None)
        if local is None or not getattr(local, "topic", False):
            return
        self.idx.pipe_types[key] = (getattr(local, "ty", None), getattr(node, "ty", None))

    def visit_match(self, node: object) -> None:
        """An ``HMatch`` desugared from ``opt ?? alt`` (its ``match_span``
        is the ``??`` token, D-111): record the operand and result types."""
        ms = getattr(node, "match_span", None)
        if not self.own(ms):
            return
        key = (ms.start, ms.end)
        if self.idx.text[ms.start:ms.end] != "??" or key in self.idx.coalesce_types:
            return
        arms = getattr(node, "arms", None) or []
        scrut = getattr(node, "scrutinee", None)
        if len(arms) != 2 or scrut is None:
            return
        self.idx.coalesce_types[key] = (getattr(scrut, "ty", None), getattr(arms[1].body, "ty", None),
                                        getattr(node, "ty", None))

    def struct_field_def(self, st: object, name: str) -> Def | None:
        sd = self.idx.def_of_type(st)
        if sd is None:
            # A struct of another module: an external def of its field.
            while isinstance(st, (T.RefType, T.RawPtrType)):
                st = st.pointee
            if isinstance(st, T.StructType) and not self.own(st.span):
                for f in st.fields:
                    if f.name == name and isinstance(f.span, Span):
                        return self.idx.external("field", name, f.span)
            return None
        fd = sd.members.get(name)
        if fd is not None and fd.kind == "field":
            return fd
        return None

    def visit_field(self, node: object, span: Span) -> None:
        af = self.idx.ast_fields.get((span.start, span.end))
        if af is None:
            return
        base = getattr(node, "base", None)
        fd = self.struct_field_def(getattr(base, "ty", None), getattr(node, "name", af.name))
        if fd is not None:
            self.idx.add_occ(af.name_span.start, af.name_span.end, fd, False, "name", "hir")

    def visit_struct_lit(self, node: object, span: Span) -> None:
        lit = self.idx.ast_struct_lits.get((span.start, span.end))
        if lit is None:
            return
        st = getattr(node, "struct", None) or getattr(node, "ty", None)
        for fi in lit.fields:
            fd = self.struct_field_def(st, fi.name)
            if fd is not None:
                self.idx.add_occ(fi.name_span.start, fi.name_span.end, fd, False,
                                 field_role(fi.value, fi.name_span), "hir")

    def visit_struct_pat(self, node: object, span: Span) -> None:
        pat = self.idx.ast_struct_pats.get((span.start, span.end))
        if pat is None:
            return
        st = getattr(node, "struct", None) or getattr(node, "ty", None)
        for fp in pat.fields:
            fd = self.struct_field_def(st, fp.name)
            if fd is None:
                continue
            role = "name"
            if isinstance(fp.pattern, A.BindPat) and same_span(fp.pattern.span, fp.name_span):
                role = "field"
            self.idx.add_occ(fp.name_span.start, fp.name_span.end, fd, False, role, "hir")


class ProgramIndex:
    """The indexes of the modules of one analysis (phase 2.1): the
    document's own, and, built on demand, those of the other modules its
    imports reached (``index_for``), so that external defs can be followed
    (hover, definition) and references found in every module."""

    def __init__(self, analysis: object):
        self.analysis = analysis
        self.by_path: dict[str, Index] = {}
        self.fn_names: dict[tuple[str, int, int], tuple[object, str]] | None = None

    def modules(self) -> list:
        scope = getattr(self.analysis, "scope", None)
        graph = getattr(scope, "graph", None)
        if graph is None:
            return []
        return list(graph.modules)

    def module_for(self, path: str) -> object:
        for ms in self.modules():
            if ms.path == path:
                return ms
        return None

    def source_text(self, path: str) -> str | None:
        ms = self.module_for(path)
        if ms is None:
            return None
        return ms.module.span.file.text

    def index_for(self, path: str) -> Index | None:
        """The index of module ``path`` of this analysis (built once)."""
        if path in self.by_path:
            return self.by_path[path]
        ms = self.module_for(path)
        if ms is None:
            return None
        from .analysis import deep_recursion

        with deep_recursion():
            idx = index_module(ms, getattr(self.analysis, "hprog", None), self)
        self.by_path[path] = idx
        return idx

    def all_indexes(self) -> list[Index]:
        out: list[Index] = []
        for ms in self.modules():
            idx = self.index_for(ms.path)
            if idx is not None:
                out.append(idx)
        return out

    def resolve(self, d: Def) -> tuple[Index, Def] | None:
        """The index and def an external def stands for (its own module's)."""
        if not d.is_external:
            return None
        idx = self.index_for(d.path)
        if idx is None:
            return None
        o = idx.occ.get((d.name_start, d.name_end, "name"))
        if o is None:
            return None
        return idx, o.defn

    def fn_name(self, span: Span) -> tuple[object, str] | None:
        """(the FnDecl, its def kind) of a function declared at ``span`` in
        any module of the program (HIR functions carry only their whole span)."""
        if self.fn_names is None:
            self.fn_names = {}
            for ms in self.modules():
                collect_fn_decls(ms.module.items, None, self.fn_names)
        return self.fn_names.get((getattr(span.file, "path", ""), span.start, span.end))


def collect_fn_decls(items: list, owner: object, out: dict) -> None:
    for it in items:
        if isinstance(it, A.FnDecl):
            kind = "fn"
            if it.is_extern:
                kind = "extern_fn"
            elif owner is not None:
                kind = "assoc_fn"
                if len(it.params) > 0 and it.params[0].name == "self":
                    kind = "method"
            out[(it.span.file.path, it.span.start, it.span.end)] = (it, kind)
        elif isinstance(it, A.ConstDecl):
            val = unparen(it.value)
            if isinstance(val, (A.StructType, A.EnumType, A.UnionType)):
                collect_fn_decls(list(getattr(val, "decls", []) or []), val, out)
        elif isinstance(it, A.ExternBlock):
            collect_fn_decls(list(it.fns), None, out)


def index_module(ms: object, hprog: object, program: ProgramIndex) -> Index:
    """The index of another module of an analysis (from its AST and the
    analysis's HIR)."""
    src = ms.module.span.file
    idx = Index(src.text, ms.path)
    idx.scope = ms
    idx.program = program
    try:
        AstIndexer(idx, src, ms).run(ms.module)
    except Exception as exc:
        idx.errors.append(f"ast index: {exc!r}")
    if hprog is not None:
        try:
            HirLinker(idx, src, hprog, ms, program).run()
        except Exception as exc:
            idx.errors.append(f"hir link: {exc!r}")
    idx.finish()
    return idx


def build_index(analysis: object) -> Index:
    from .analysis import deep_recursion

    with deep_recursion():
        return _build_index(analysis)


def _build_index(analysis: object) -> Index:
    idx = Index(analysis.text, getattr(analysis, "path", ""))
    program = ProgramIndex(analysis)
    idx.program = program
    module = getattr(analysis, "module", None)
    src = getattr(analysis, "source", None)
    scope = getattr(analysis, "scope", None)
    idx.scope = scope
    if module is not None:
        try:
            AstIndexer(idx, src, scope).run(module)
        except Exception as exc:
            idx.errors.append(f"ast index: {exc!r}")
    hprog = getattr(analysis, "hprog", None)
    if hprog is not None:
        try:
            HirLinker(idx, src, hprog, scope, program).run()
        except Exception as exc:
            idx.errors.append(f"hir link: {exc!r}")
    idx.finish()
    program.by_path[idx.path] = idx
    return idx
