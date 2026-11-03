"""The ``check`` namespace of the build cache (phase 7c, decisions D-446;
spec 8.7, docs/internals.md "Build cache"): the results of the three CIR
checkers (linearity.py, borrow.py, ranges.py) per function.

An entry is keyed by the function's *fingerprint* for one checker: sha256
of a canonical serialization of everything that checker can read when it
checks the function, taken right before it runs (so borrow and ranges see
linearity's rewrite):

* the function itself -- every field, every local, every block, every
  instruction and terminator with all of their fields (``Assign.proven``,
  ``Call.in_unsafe``, spans, ...), blocks named by their ``id``;
* every other function reached (a ``Call.func``, a ``Const`` function
  address, a table's method): its signature and flags, not its body or
  its spans (``callee_shadow``; of the locals only the parameters' ids,
  types, kinds and mutability), so a body edit changes the fingerprints
  of the function itself only;
* every nominal type reached (struct, enum, interface, generic parameter):
  its structure, numbered in the order the walk first reaches it
  (``nominal_shadow``), never its ``uid``;
* every span as its file's path and ``value_path``, its offsets and the
  text it covers (what the checkers read of a span: ``span_text``,
  ``in_std_file``); a stored report's spans are rebound to this compile's
  file of that path, which gives them their lines when they are printed.
  A ``SourceFile`` reached other than through a span counts with the
  sha256 of its whole text.

The walk is pickle's (``Fingerprint.dispatch_table``, ``ReduceTable``): every object the
checkers can reach that is not cut above is serialized whole, so a field
added to a CIR class is covered without a change here.  A cut class's
fields are listed in ``SHADOWED`` / ``NOT_READ`` and a unit test fails for
one in neither.  An object of any class not in ``ALLOWED`` (HIR, AST, a
scope, a comptime value) makes the function uncacheable: it is checked
every time.  A Charmi port writes the walk as one serializer per class.

An entry holds what the checker did: the ``error`` / ``warning`` calls it
made on ``Diagnostics`` (``Diagnostics.recording``), replayed through the
same calls on a hit so the limit, the pre-check marks, macro-expansion
links and ``instance_seen`` behave as without the cache; and its changes to
the CIR -- linearity's errdefer rewrite (the markers that run) and ranges'
``Assign.proven`` -- reapplied on a hit.  A check that raised (an internal
error, ``TooManyErrors``) stores nothing.  ``CHARMI0_DATAFLOW_CHECK=1``
bypasses the namespace.

All entries of one compile are one *pack* (one file of ``check/``, keyed by
the front-end key, ``buildcache.front_parts``), read once and written once
with the entries this compile used or made and, for a few more writes, the
ones it did not use (``Session.finish``).
"""

from __future__ import annotations

import hashlib
import io
import operator
import pickle

from . import buildcache
from . import cir
from . import comptime
from . import phases
from . import sema
from . import types as T
from .diagnostics import Diagnostics, ExpansionLink, Label, SourceFile, Span

CHECKERS = ("linearity", "borrow", "ranges")


class Uncacheable(Exception):
    """The function reaches an object the fingerprint does not cover."""


# Classes serialized whole by pickle (every field).  Anything else that is
# not cut (``CUT``, ``Fingerprint.reduce_cut``) makes a function uncacheable.
ALLOWED: frozenset = frozenset([
    cir.Local, cir.ProjField, cir.ProjIndex, cir.ProjVariant, cir.ProjDeref, cir.Place, cir.Copy, cir.Move,
    cir.Const, cir.Use, cir.Ref, cir.RawAddr, cir.OpSite, cir.BoundsSite, cir.BinOp, cir.UnOp, cir.Cast,
    cir.BitCast, cir.MakeStruct, cir.MakeAggregate, cir.RepeatArray, cir.MakeSlice, cir.MakeEnum,
    cir.Discriminant, cir.IndexRef, cir.OverflowOp, cir.TakeElem, cir.EnterRecursion, cir.VTable, cir.MakeView,
    cir.MakeLinearDyn, cir.LinearDynView, cir.ViewConst, cir.Upcast, cir.Intrinsic, cir.VectorOp, cir.ViewSlot,
    cir.Assign, cir.Call, cir.StorageLive, cir.StorageDead, cir.Discard, cir.Destructure, cir.IterEnd,
    cir.Forget, cir.ErrDeferBegin, cir.ErrDeferEnd, cir.Goto, cir.Branch, cir.Return, cir.Unreachable,
    cir.ExternFn,
    T.IntType, T.RangeType, T.FloatType, T.BoolType, T.VoidType, T.NeverType, T.ComptimeIntType,
    T.ComptimeFloatType, T.TypeType, T.AnyFreeType, T.AnyValueType, T.RefType, T.RawPtrType, T.TupleType,
    T.ArrayType, T.VectorType, T.SliceType, T.FnType, T.DynType, T.LinearDynType, T.ErasedType, T.ViewLayout,
    ExpansionLink, Label,
    # Frozen comptime data a ``Const`` holds (static memory, phase 4a, D-140).
    comptime.MemObject, comptime.VoidValue, comptime.VAgg, comptime.VEnum, comptime.VVector, comptime.VType,
    comptime.VRef, comptime.VSlice, comptime.VPtr,
    # The type of what the pre-check of a generic cannot type (a result such as `JoinHandle(F.result)` of an
    # opaque `F`, spec 6.2): valid code reaches it there (review finding 7c #4).  It has no fields.
    sema.ErrorType,
])

NOMINAL = (T.StructType, T.EnumType, T.InterfaceType, T.ParamType)

# The fields of each cut class that its shadow serializes, and those it
# leaves out with the reason (tests/unit/test_incremental.py checks that
# every field of the class is in one of the two).
SHADOWED: dict[str, tuple[str, ...]] = {
    "Function": ("name", "symbol", "params", "ret", "locals", "blocks", "span", "end_span", "is_unsafe",
                 "is_export", "c_abi", "c_symbol", "is_pub", "reachable", "target_features", "foreign_target",
                 "callable_once", "max_depth", "recursive_span", "name_span", "frozen_result", "frozen_locals",
                 "precheck_params", "instance_notes", "debug_name", "test_name", "thread_spawn", "thread_start",
                 "thread_entries"),
    # A function other than the one checked (a callee, a function address, a table's method).
    "callee": ("name", "symbol", "params", "ret", "locals", "is_unsafe", "is_export", "c_abi", "c_symbol", "is_pub",
               "reachable", "target_features", "foreign_target", "callable_once", "max_depth", "frozen_result",
               "precheck_params", "instance_notes", "debug_name", "test_name", "thread_spawn", "thread_start",
               "thread_entries"),
    "BasicBlock": ("id", "insts", "term", "merge_span", "loop_span", "iterations"),
    "StructType": ("name", "declared_linear", "fields", "assoc", "span", "module", "repr_c", "packed", "is_union",
                   "pub_destructure", "exported", "closure", "package_destructure", "package_exported",
                   "constructed", "precheck_only", "comptime_only", "link_base", "hygiene", "owner",
                   "sealed_fields", "interior", "kind_complete", "not_send", "send_attr", "sync_attr"),
    "StructField": ("name", "ty", "span", "is_pub", "pub_package"),
    "ClosureInfo": ("params", "ret", "self_kind", "modes", "has_error"),
    "EnumType": ("name", "declared_linear", "variants", "tag_type", "assoc", "span", "module", "pub_destructure",
                 "exported", "builtin", "package_destructure", "package_exported", "args", "niche", "layout_known",
                 "error_set", "constructed", "precheck_only", "comptime_only", "link_base", "hygiene",
                 "kind_complete", "not_send", "send_attr", "sync_attr"),
    "EnumVariant": ("name", "payload", "span"),
    "ErrorSetInfo": ("fn_name", "sources", "resolved", "has_error"),
    "ErrorSource": ("kind", "ty", "name", "span"),
    "InterfaceType": ("name", "span", "module", "exported", "package_exported", "embeds", "members", "by_name",
                      "self_param", "built", "has_error", "constructed", "hygiene", "precheck_only", "view_layout",
                      "view_types"),
    "InterfaceMember": ("name", "kind", "iface", "default_iface", "has_error", "default_checked", "text"),
    "ParamType": ("name", "linear", "constraint", "item_of"),
}

NOT_READ: dict[str, dict[str, str]] = {
    "Function": {},
    "callee": {
        "blocks": "its body: the checkers of another function never read it",
        "span": "where it is written (read only for its own reports)",
        "end_span": "as span",
        "recursive_span": "as span",
        "name_span": "as span",
        "frozen_locals": "its own frame (comptime code lowered for the checkers only)",
    },
    "BasicBlock": {},
    "StructType": {
        "uid": "an identity: the checkers use it only as a visited-set or memo key",
        "layout_info": "a cache of struct_layout_info, a function of the fields and the target (in the pack key)",
        "reflect_cache": "comptime reflection lists (sema only)",
        "kind_cache": "a cache of is_linear / contains_ref / contains_mut_ref, functions of the shadowed fields",
    },
    "StructField": {},
    "ClosureInfo": {"call": "the hir.HFunction of the call (sema and lowering only)"},
    "EnumType": {
        "uid": "an identity (as for StructType)",
        "layout_cache": "a cache of enum_layout, a function of the variants and the target",
        "reflect_cache": "comptime reflection lists (sema only)",
        "kind_cache": "as for StructType",
    },
    "EnumVariant": {},
    "ErrorSetInfo": {"owner": "the resolve.FnSymbol of the owner (sema only)"},
    "ErrorSource": {},
    "InterfaceType": {
        "uid": "an identity (as for StructType)",
        "node": "the ast.InterfaceType (sema only)",
        "env": "comptime bindings its signatures are evaluated in (sema only)",
    },
    "InterfaceMember": {
        "decl": "the ast declaration (sema only); its signature as text is `text`",
        "default_decl": "the ast declaration of the default (sema only); whether there is one is shadowed",
        "default_value": "a resolve.ConstValue (sema only)",
    },
    "ParamType": {"uid": "an identity (as for StructType)"},
}


def module_name(m: object) -> str:
    """A defining module as its file path and module path (the checkers do
    not read the scope; the names keep two same-named types apart)."""
    if m is None:
        return ""
    from . import resolve
    if isinstance(m, resolve.ModuleScope):
        return m.path + "|" + m.module_path + "|" + m.display_name
    raise Uncacheable("module " + type(m).__name__)


def ref(tag: str, value: object) -> tuple:
    """The reduce value standing for a cut object: ``(tag, value)``."""
    return (tuple, ((tag, value),))


# Every object of these classes goes through ``Fingerprint.reduce_cut``.
CUT: frozenset = frozenset([cir.BasicBlock, cir.Function, Span, SourceFile, T.StructType, T.EnumType,
                            T.InterfaceType, T.ParamType])

# The reduction of an ``ALLOWED`` object: pickle's own (every field), called
# from C without a Python frame.
DEFAULT_REDUCE = operator.methodcaller("__reduce_ex__", 4)


class ReduceTable(dict):
    """The pickler's ``dispatch_table`` (class -> reduction), filled on first
    sight of a class: ``ALLOWED`` -> ``DEFAULT_REDUCE``, ``CUT`` -> the
    session's ``reduce_cut``; any other class raises ``Uncacheable``."""

    def __init__(self, session: "Session"):
        super().__init__()
        self.session = session

    def __missing__(self, cls: object) -> object:
        if cls in ALLOWED:
            self[cls] = DEFAULT_REDUCE
            return DEFAULT_REDUCE
        if cls is Span:
            g = self.session.reduce_span  # the most frequent cut object: one call
            self[cls] = g
            return g
        if cls in CUT:
            f = self.session.reduce_cut
            self[cls] = f
            return f
        raise Uncacheable(str(cls))


class Fingerprint(pickle.Pickler):
    """Pickles one function for one checker into a byte string whose sha256
    is the entry key (see the module docstring)."""

    def __init__(self, out: io.BytesIO, root: cir.Function, session: "Session"):
        super().__init__(out, protocol=4)
        self.root = root
        self.session = session
        self.queue: list[object] = []
        self.count = 0
        self.dispatch_table = session.table

    def number(self, obj: object) -> tuple:
        k = self.count
        self.count += 1
        self.queue.append(obj)
        return ref("n", k)

    def reduce_cut(self, obj: object) -> object:
        cls = type(obj)
        if cls is cir.BasicBlock:
            return ref("bb", obj.id)  # listed by the function's shadow
        if cls is Span:
            return self.session.reduce_span(obj)
        if cls is SourceFile:
            return ref("src", self.session.file_token(obj))
        if cls is cir.Function:
            if obj is self.root:
                return ref("self", 0)
            return self.number(obj)
        if isinstance(obj, NOMINAL):
            return self.number(obj)
        raise Uncacheable(cls.__name__)

    def run(self) -> None:
        self.session.current = self
        try:
            self.dump(function_shadow(self.root))
            i = 0
            while i < len(self.queue):
                obj = self.queue[i]
                i += 1
                if isinstance(obj, cir.Function):
                    self.dump(callee_shadow(obj))
                else:
                    self.dump(nominal_shadow(obj))
        finally:
            self.session.current = None


def block_shadow(b: cir.BasicBlock) -> tuple:
    return (b.id, b.insts, b.term, b.merge_span, b.loop_span, b.iterations)


def entries_shadow(entries: list) -> list:
    """``thread_entries``: (stack size, the spawn call, kind...) -- the call
    is an HIR node only P007 reads (callgraph.py, after the checkers)."""
    out: list = []
    for e in entries:
        if isinstance(e, tuple) and len(e) >= 2:
            out.append((len(e), e[0], e[2:]))
        else:
            raise Uncacheable("thread entry")
    return out


def function_shadow(fn: cir.Function) -> tuple:
    blocks: list = []
    for b in fn.blocks:
        blocks.append(block_shadow(b))
    return ("fn", fn.name, fn.symbol, fn.params, fn.ret, fn.locals, blocks, fn.span, fn.end_span, fn.is_unsafe,
            fn.is_export, fn.c_abi, fn.c_symbol, fn.is_pub, fn.reachable, fn.target_features, fn.foreign_target,
            fn.callable_once, fn.max_depth, fn.recursive_span, fn.name_span, fn.frozen_result,
            sorted(fn.frozen_locals), fn.precheck_params, fn.instance_notes, fn.debug_name, fn.test_name,
            fn.thread_spawn, fn.thread_start, entries_shadow(fn.thread_entries))


def callee_shadow(fn: cir.Function) -> tuple:
    """A callee as its callers' checkers see it (``SHADOWED["callee"]``):
    its signature and flags, not its body or where it is written -- the
    checkers read ``callable_once``, ``thread_spawn`` and, through
    ``cir.call_ret`` / ``call_param_types``, its result and parameter
    types; the rest is kept to be safe."""
    params: list = []
    for lid in fn.params:
        loc = fn.locals[lid]
        params.append((loc.id, loc.ty, loc.kind, loc.mutable))
    return ("callee", fn.name, fn.symbol, fn.params, fn.ret, params, fn.is_unsafe, fn.is_export, fn.c_abi,
            fn.c_symbol, fn.is_pub, fn.reachable, fn.target_features, fn.foreign_target, fn.callable_once,
            fn.max_depth, fn.frozen_result, fn.precheck_params, fn.instance_notes, fn.debug_name, fn.test_name,
            fn.thread_spawn, fn.thread_start, entries_shadow(fn.thread_entries))


def struct_shadow(t: T.StructType) -> tuple:
    fields: list = []
    for f in t.fields:
        fields.append((f.name, f.ty, f.span, f.is_pub, f.pub_package))
    closure = None
    c = t.closure
    if c is not None:
        closure = (c.params, c.ret, c.self_kind, c.modes, c.has_error)
    return ("struct", t.name, t.declared_linear, fields, sorted(t.assoc.keys()), t.span, module_name(t.module),
            t.repr_c, t.packed, t.is_union, t.pub_destructure, t.exported, closure, t.package_destructure,
            t.package_exported, t.constructed, t.precheck_only, t.comptime_only, t.link_base, t.hygiene, t.owner,
            t.sealed_fields, t.interior, t.kind_complete, t.not_send, t.send_attr, t.sync_attr)


def enum_shadow(t: T.EnumType) -> tuple:
    variants: list = []
    for v in t.variants:
        variants.append((v.name, v.payload, v.span))
    es = None
    if t.error_set is not None:
        sources: list = []
        for s in t.error_set.sources:
            sources.append((s.kind, s.ty, s.name, s.span))
        es = (t.error_set.fn_name, sources, t.error_set.resolved, t.error_set.has_error)
    return ("enum", t.name, t.declared_linear, variants, t.tag_type, sorted(t.assoc.keys()), t.span,
            module_name(t.module), t.pub_destructure, t.exported, t.builtin, t.package_destructure,
            t.package_exported, t.args, t.niche, t.layout_known, es, t.constructed, t.precheck_only,
            t.comptime_only, t.link_base, t.hygiene, t.kind_complete, t.not_send, t.send_attr, t.sync_attr)


def interface_shadow(t: T.InterfaceType) -> tuple:
    members: list = []
    for m in t.members:
        if not isinstance(m, T.InterfaceMember):
            raise Uncacheable("interface member")
        members.append((m.name, m.kind, m.iface, m.default_iface, m.has_default(), m.has_error,
                        m.default_checked, m.text))
    return ("iface", t.name, t.span, module_name(t.module), t.exported, t.package_exported, t.embeds, members,
            list(t.by_name.keys()), t.self_param, t.built, t.has_error, t.constructed, t.hygiene, t.precheck_only,
            t.view_layout, t.view_types)


def nominal_shadow(t: object) -> tuple:
    if isinstance(t, T.StructType):
        return struct_shadow(t)
    if isinstance(t, T.EnumType):
        return enum_shadow(t)
    if isinstance(t, T.InterfaceType):
        return interface_shadow(t)
    if isinstance(t, T.ParamType):
        return ("param", t.name, t.linear, t.constraint, t.item_of)
    raise Uncacheable("nominal")


# ---------------------------------------------------------------------------
# Stored diagnostics: pickled with each source file as its path, rebound to
# this compile's file of that path on a hit.


class RecordPickler(pickle.Pickler):
    def persistent_id(self, obj: object) -> object:
        if type(obj) is SourceFile:
            return ("src", obj.path)
        return None


class RecordUnpickler(pickle.Unpickler):
    def __init__(self, data: io.BytesIO, session: "Session"):
        super().__init__(data)
        self.session = session

    def persistent_load(self, pid: object) -> object:
        if not isinstance(pid, tuple) or len(pid) != 2 or pid[0] != "src":
            raise pickle.UnpicklingError("unknown persistent id")
        sf = self.session.files.get(pid[1])
        if sf is None or pid[1] in self.session.ambiguous:
            raise pickle.UnpicklingError("file not in this compile")
        return sf


def pack_records(records: list) -> bytes | None:
    buf = io.BytesIO()
    try:
        RecordPickler(buf, protocol=4).dump(records)
    except Exception:
        return None
    return buf.getvalue()


def replay(diags: Diagnostics, records: list) -> None:
    """Make the ``Diagnostics`` calls a checker made (``Diagnostics.recording``)."""
    for r in records:
        if r[0] == "error":
            diags.error(r[1], r[2], r[3], label=r[4], secondary=r[5], notes=r[6], help=r[7])
        elif r[0] == "warning":
            diags.warning(r[1], r[2], r[3], label=r[4], secondary=r[5], notes=r[6], help=r[7])
        else:
            diags.note(r[2], r[3], help=r[7])


# ---------------------------------------------------------------------------
# The per-compile session


class Session:
    """The ``check`` pack of one compile: the entries read (``old``, loaded
    at the first lookup) and those this compile used or made (``new``)."""

    def __init__(self, key: str):
        self.key = key
        self.old: dict | None = None
        self.new: dict[str, tuple] = {}
        self.dirty = False
        # path -> the SourceFile of that path the fingerprints reached (one
        # object per path; a second object of one path makes it ambiguous).
        self.files: dict[str, SourceFile] = {}
        self.ambiguous: set[str] = set()
        self.digests: dict[str, str] = {}
        # id(fn) -> linearity's ``body_digest`` of a function linearity
        # did not change (``fingerprint``).
        self.base: dict[int, str] = {}
        self.table = ReduceTable(self)
        self.current: Fingerprint | None = None
        # The language server's session (``lsp_session``): an entry whose
        # fingerprint reached an unsaved buffer (``SourceFile.volatile``) is
        # used but not stored.
        self.skip_volatile = False
        self.cur_volatile = False
        self.volatile: set[str] = set()

    def reduce_cut(self, obj: object) -> object:
        fp = self.current
        if fp is None:
            raise Uncacheable("no fingerprint")
        return fp.reduce_cut(obj)

    def reduce_span(self, obj: Span) -> object:
        """``Fingerprint.reduce_cut`` of a ``Span``, inlined (``register``,
        ``ref``): what the checkers read of a span -- its file's path and
        ``value_path`` (``borrow.in_std_file``), its offsets and its text
        (``linearity.span_text``); messages get their lines when they are
        printed, from the file of this compile."""
        sf = obj.file
        if sf.volatile:
            self.cur_volatile = True
        got = self.files.get(sf.path)
        if got is None:
            self.files[sf.path] = sf
        elif got is not sf:
            self.ambiguous.add(sf.path)
        return (tuple, (("span", (sf.path, sf.value_path, obj.start, obj.end, sf.text[obj.start:obj.end],
                                  obj.expansion)),))

    def register(self, sf: SourceFile) -> None:
        """Note the file of a span the fingerprints reached (a stored
        report's spans are rebound to it)."""
        if sf.volatile:
            self.cur_volatile = True
        got = self.files.get(sf.path)
        if got is None:
            self.files[sf.path] = sf
        elif got is not sf:
            self.ambiguous.add(sf.path)

    def file_token(self, sf: SourceFile) -> tuple:
        self.register(sf)
        if self.files.get(sf.path) is not sf:
            return (sf.path, sf.value_path, hashlib.sha256(sf.text.encode("utf-8", "surrogateescape")).hexdigest())
        d = self.digests.get(sf.path)
        if d is None:
            d = hashlib.sha256(sf.text.encode("utf-8", "surrogateescape")).hexdigest()
            self.digests[sf.path] = d
        return (sf.path, sf.value_path, d)

    def body_digest(self, fn: cir.Function) -> str | None:
        """sha256 of ``fn``'s serialization (``Fingerprint``); None:
        uncacheable."""
        buf = io.BytesIO()
        fp = Fingerprint(buf, fn, self)
        self.cur_volatile = False
        try:
            fp.run()
        except Uncacheable:
            phases.count("check_uncacheable", 1)
            return None
        except (pickle.PicklingError, RecursionError, TypeError, AttributeError):
            phases.count("check_uncacheable", 1)
            return None
        d = hashlib.sha256(buf.getvalue()).hexdigest()
        if self.cur_volatile:
            self.volatile.add(d)
        return d

    def fingerprint(self, checker: str, fn: cir.Function) -> str | None:
        """The entry key of ``fn`` for ``checker`` (None: uncacheable).

        The serialization linearity's key is made of serves borrow and
        ranges too when linearity left ``fn`` as it was (no `errdefer`
        markers to rewrite): the checkers change nothing else that a
        serialization holds (a callee's shadow has no blocks; ranges'
        ``proven`` is in no other function's).  ``CHARMI0_CHECK_VERIFY=1``
        recomputes it and fails on a difference."""
        d: str | None = None
        if checker == "linearity":
            d = self.body_digest(fn)
            self.base.pop(id(fn), None)
            if d is not None and not has_errdefer_markers(fn):
                self.base[id(fn)] = d
        else:
            d = self.base.get(id(fn))
            if d is None:
                d = self.body_digest(fn)
            elif verify_enabled() and self.body_digest(fn) != d:
                raise RuntimeError(f"build cache: `{fn.name}` changed between the checkers (D-446)")
        if d is None:
            return None
        key = hashlib.sha256((checker + "\0" + d).encode()).hexdigest()
        if d in self.volatile:
            self.volatile.add(key)
        return key

    def lookup(self, fp: str) -> tuple | None:
        if self.old is None:
            got = buildcache.load_quiet("check", self.key)
            self.old = got if isinstance(got, dict) else {}
        e = self.new.get(fp)
        if e is None:
            e = self.old.get(fp)
        if e is None or not isinstance(e, tuple) or len(e) != 3 or not isinstance(e[0], bytes):
            phases.count("check_misses", 1)
            return None
        try:
            records = RecordUnpickler(io.BytesIO(e[0]), self).load()
        except Exception:
            phases.count("check_misses", 1)
            return None
        if not isinstance(records, list):
            phases.count("check_misses", 1)
            return None
        phases.count("check_hits", 1)
        if fp not in self.new:
            self.new[fp] = (e[0], e[1], 0)
        return (records, e[1])

    def add(self, fp: str, records: list, extra: object) -> None:
        if self.skip_volatile and fp in self.volatile:
            return
        data = pack_records(records)
        if data is None:
            return
        self.new[fp] = (data, extra, 0)
        self.dirty = True

    def finish(self) -> None:
        """Write the pack when this compile made an entry: the entries it
        used or made (age 0) and those of the old pack it did not use, one
        write older, until they are ``KEEP_WRITES`` writes old.  So an edit
        that is reverted (A, B, A; an editor's undo) finds A's entries
        again (review finding 7c #5), and the pack holds at most the
        program plus what the last few edits replaced."""
        if self.old is None or not self.dirty:
            return
        out: dict[str, tuple] = {}
        for fp, e in self.new.items():
            out[fp] = e
        for fp, e in self.old.items():
            if fp in out or not isinstance(e, tuple) or len(e) != 3 or not isinstance(e[2], int):
                continue
            if e[2] + 1 < KEEP_WRITES:
                out[fp] = (e[0], e[1], e[2] + 1)
        buildcache.store("check", self.key, out)


# How many writes of a pack an entry no compile used survives (``Session.finish``).
KEEP_WRITES = 8


def verify_enabled() -> bool:
    """``CHARMI0_CHECK_VERIFY=1`` (a test switch, D-446): on a hit the
    checker runs anyway and its reports and CIR changes must be the
    entry's (``verify``)."""
    import os
    return os.environ.get("CHARMI0_CHECK_VERIFY", "") == "1"


def verify(checker: str, fn: cir.Function, hit: tuple, records: list, extra: object) -> None:
    """Under ``CHARMI0_CHECK_VERIFY=1``: the cold check's ``records`` and
    ``extra`` equal the cached ``hit``'s, else an internal error."""
    if pack_records(records) != pack_records(hit[0]) or extra != hit[1]:
        raise RuntimeError(f"build cache: the `check` entry of `{fn.name}` for {checker} differs from "
                           f"checking it (D-446)")


def int_list(value: object) -> bool:
    """``value`` is a list of ints (linearity's entry: the errdefer runs).
    An entry of another shape is ignored and the function checked again
    (spec 8.7)."""
    if not isinstance(value, list):
        return False
    for v in value:
        if not isinstance(v, int) or isinstance(v, bool):
            return False
    return True


def has_errdefer_markers(fn: cir.Function) -> bool:
    for b in fn.blocks:
        for inst in b.insts:
            if isinstance(inst, cir.ErrDeferBegin) or isinstance(inst, cir.ErrDeferEnd):
                return True
    return False


def begin(diags: Diagnostics) -> list:
    records: list = []
    diags.recording = records
    return records


def end(diags: Diagnostics) -> None:
    diags.recording = None


def session_for(path: str, opts: object) -> Session | None:
    """The ``check`` session of a compile, or None when the namespace is
    off (``--no-cache``, ``CHARMI0_CACHE_ONLY`` without it, the corpus hooks,
    the language server, ``CHARMI0_DATAFLOW_CHECK=1``, a library caller)."""
    from .linearity import dataflow_check_enabled
    if not buildcache.check_enabled() or dataflow_check_enabled():
        return None
    if not opts.use_cache or opts.embed_cache is not None:  # type: ignore[attr-defined]
        return None
    parts = buildcache.front_parts(path, opts)
    if parts is None:
        return None
    return Session(buildcache.key_of("check", parts))


def lsp_session(path: str, target: str | None) -> Session | None:
    """The language server's ``check`` session for an analysis of ``path``
    (``charmi0/lsp/analysis.py``): its entries are read for any text, and
    stored only for functions whose fingerprints reached no unsaved buffer
    (docs/lsp.md).  The pack key is the document and the target (the
    fingerprints hold everything else)."""
    import os
    from .linearity import dataflow_check_enabled
    if not buildcache.check_enabled() or dataflow_check_enabled():
        return None
    parts = ["lsp", path, os.path.realpath(path), repr(target)]
    for p in buildcache.environment_parts():
        parts.append(p)
    s = Session(buildcache.key_of("check", parts))
    s.skip_volatile = True
    return s


# ---------------------------------------------------------------------------
# What a checker changed in the CIR


def proven_of(fn: cir.Function) -> list[tuple[int, int]]:
    """The (block index, instruction index) of every ``Assign`` that is
    ``proven`` (ranges.py's change to the CIR)."""
    out: list[tuple[int, int]] = []
    bi = 0
    for b in fn.blocks:
        ii = 0
        for inst in b.insts:
            if isinstance(inst, cir.Assign) and inst.proven:
                out.append((bi, ii))
            ii += 1
        bi += 1
    return out


def proven_fits(fn: cir.Function, positions: object) -> bool:
    """``positions`` (from ``proven_of``) names ``Assign``s of ``fn``."""
    if not isinstance(positions, list):
        return False
    for p in positions:
        if not isinstance(p, tuple) or len(p) != 2:
            return False
        if p[0] < 0 or p[0] >= len(fn.blocks):
            return False
        b = fn.blocks[p[0]]
        if p[1] < 0 or p[1] >= len(b.insts) or not isinstance(b.insts[p[1]], cir.Assign):
            return False
    return True


def set_proven(fn: cir.Function, positions: list[tuple[int, int]]) -> None:
    """Reapply ``proven_of``'s result (checked by ``proven_fits``)."""
    marks: set[tuple[int, int]] = set()
    for p in positions:
        marks.add(p)
    bi = 0
    for b in fn.blocks:
        ii = 0
        for inst in b.insts:
            if isinstance(inst, cir.Assign):
                inst.proven = (bi, ii) in marks
            ii += 1
        bi += 1
