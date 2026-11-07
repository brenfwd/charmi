"""Name resolution and the module graph (spec 7.6, 8.1 step 3; phases 2d, 2.1).

``resolve(module, diags, stdlib, search)`` resolves the entry module and,
through its ``import`` items, every module it reaches (transitively,
cycles allowed): it reads and parses each imported file once, builds one
``ModuleScope`` per module -- one symbol per top-level ``const`` / ``fn``
/ extern fn, duplicates are N002 -- and binds each import.

Imports are absolute module paths resolved on the *search path*
(``project.SearchPath``: the package's source roots, ``[source] path``,
``-I`` roots, then the standard library as package ``std``; decisions
D-100).  A module's path is its file path under its source root
(``src/net/http/client.charmi`` is ``net.http.client``, in package
``net.http``); a directory is a package, never a module.  The five forms
of spec 7.6 (decisions D-103):

* ``import a.b.c`` / ``import a.b.c as x``: module ``a.b.c``, bound as
  ``c`` / ``x`` (an ``ImportSymbol``, in the module's ``symbols``);
* ``import a.b.c.Item`` (when there is no module ``a.b.c.Item``): the item
  ``Item`` of module ``a.b.c`` (an ``ItemImportSymbol``, in
  ``item_imports``), which must be visible to the importer;
* ``import a.b.c.*``: every visible item of module ``a.b.c``, on demand;
* ``import a.b.*`` (no module ``a.b``): every module of package ``a.b`` by
  its short name, on demand (``StarImport``, in ``star_imports``).

``lookup_unqualified`` applies the Java rules (decisions D-105): a
module's own declarations and module imports first, then single-item
imports, then on-demand names; a name supplied by two on-demand imports is
ambiguous (sema reports N012 where it is used).  Two imports binding one
name, or an import named like a declaration, are N011.  Relative imports
(``./x``, ``../x``) and ``mod.charmi`` are gone: N009 with a help naming
the absolute path.  The file's ``package a.b`` line must name its
directory (N010).  A module path found in more than one root is taken
from the first, with warning N013 (the shadowed file is not compiled).

The result is the entry module's scope; ``scope.graph`` lists every
module, the entry first.  Local scopes (``let``/``var`` bindings, local
constants) are created by sema while it walks function bodies;
``LocalScope`` lives here so the two stages share one definition of
shadowing.

Symbols are plain classes.  Every symbol knows its defining ``module``
(``ModuleScope``), whether it is ``is_pub`` (visible everywhere) or
``pub_package`` (visible in the modules of its package directory;
decisions D-086, D-104).  Sema fills in the "result" fields
(``FnSymbol.hfn``, ``ExternFnSymbol.hext``, ``ConstSymbol.value``) as it
checks declarations; ``types.StructType.assoc`` / ``types.EnumType.assoc``
map associated-item names to ``FnSymbol`` / ``ConstSymbol`` objects
created by sema for struct and enum bodies.
"""

from __future__ import annotations

import os

from . import ast
from . import buildcache
from . import inputs
from . import project as P
from .diagnostics import Diagnostics, Label, SourceFile, Span
from . import types as T


# Names that denote built-in types.  They cannot be redefined by items or
# local bindings (N002), which keeps type and value lookup unambiguous
# (decisions D-023).
RESERVED_TYPE_NAMES: set[str] = set(T.PRIMITIVES.keys())

# The built-in variants of Option and Result (decisions D-040, D-067).  A
# declaration or a single-item import of one of these names shadows them;
# an on-demand import never does (decisions D-109).
BUILTIN_VARIANT_NAMES: set[str] = {"Some", "None", "Ok", "Err"}


def import_by_path(ms: "ModuleScope", segs: list[str]) -> "ImportSymbol | None":
    """The module import of ``ms`` whose module's path is ``segs`` (``import
    a.b`` or ``import a.b as m`` for ``["a", "b"]``): the target of a fully
    qualified path ``a.b.x`` (phase 4e, decisions D-178)."""
    path = ".".join(segs)
    for isym in ms.imports:
        if isym.target is not None and isym.target.module_path == path:
            return isym
    return None


# The soft built-in type names of macros (phase 4e, decisions D-170; the
# list is ``macros.META_TYPE_NAMES``): a declaration or a single-item import
# of one wins, an on-demand import never supplies one.
SOFT_BUILTIN_NAMES: set[str] = {"Tokens", "Ast", "AstKind", "Token", "Group", "TokenTree", "TokenKind",
                                "Delimiter", "Span", "ParseError", "NodeKind", "AstChild", "CallNode",
                                "BinaryNode", "FieldNode"}


# std.env, the module of the soft built-in name ``Env`` (phase 5f, D-255).
ENV_MODULE = "std.env"


def is_builtin_name(name: str) -> bool:
    """A built-in type name (``u8``, ``void``), built-in variant (``None``,
    ``Ok``) or soft built-in type of macros (``Tokens``, ``Span``): names an
    on-demand import never supplies (D-109, D-170)."""
    return name in RESERVED_TYPE_NAMES or name in BUILTIN_VARIANT_NAMES or name in SOFT_BUILTIN_NAMES


# ---------------------------------------------------------------------------
# Symbols


class Symbol:
    """Base class of module-level (and associated) symbols.  ``module`` is
    the defining ``ModuleScope`` (set by ``ModuleScope.define``, and by sema
    for associated items); ``is_pub``: visible everywhere (D-086);
    ``pub_package``: visible in the modules of its package directory
    (``pub(package)``, D-104)."""

    def __init__(self, name: str, name_span: Span, decl: ast.Node):
        self.name = name
        self.name_span = name_span
        self.decl = decl
        self.module: ModuleScope | None = None
        self.is_pub = False
        self.pub_package = False
        # Phase 4f (decisions D-183): an item a module-level macro call
        # generated (also found by the names of its macro's code).
        self.generated = False
        # ... under a `std.meta.gensym` name: kept under ``hkey(name, N)``,
        # shown as ``name``.
        self.gensym = 0
        # The qualified name its link name spells instead of ``qual_name``
        # (``link_name``): ``hkey(qual, N)`` for a gensym item and
        # ``<owner link base>.<name>`` for the members of a type bound to a
        # gensym name (``types.StructType.link_base``), so they can never
        # meet another function's link name (``#`` is no identifier
        # character; phase 4f, decisions D-185).
        self.link_qual: str | None = None
        if isinstance(decl, ast.Item):
            self.is_pub = decl.is_pub
            self.pub_package = decl.pub_package


# FnSymbol body-check states (phase 3c, decisions D-124; also comptime
# calls, phase 4a, D-143).
BODY_UNCHECKED = 0
BODY_CHECKING = 1
BODY_CHECKED = 2

# FnSymbol signature states (phase 4a, decisions D-143): a constant may
# call a function before step 3 declares every signature, so signatures
# are declared on demand; one that needs itself is T018.
SIG_UNDECLARED = 0
SIG_DECLARING = 1
SIG_DECLARED = 2


class ComptimeParam:
    """A ``comptime`` parameter of a function (phase 4b, decisions D-145):
    ``kind`` "type" (``comptime T: type``) or "value" (``comptime n:
    usize``), ``ty`` its declared type (``types.TYPE`` for a type parameter;
    None if it failed to evaluate), ``constraint`` the interface of 4g's
    ``comptime W: I``: a ``types.InterfaceType`` the argument must
    satisfy (phase 4g, decisions D-195), else None."""

    def __init__(self, name: str, kind: str, ty: object, span: Span | None):
        self.name = name
        self.kind = kind
        self.ty = ty
        self.span = span
        self.constraint: object = None


class FnSymbol(Symbol):
    """A Charmi function (top-level or associated with a struct or enum)."""

    def __init__(self, name: str, name_span: Span, decl: ast.FnDecl,
                 owner: T.Type | None, qual_name: str):
        super().__init__(name, name_span, decl)
        self.owner = owner  # struct or enum whose body declares the fn, or None
        self.qual_name = qual_name  # "ok", "Ticket.redeem"
        self.hfn = None  # hir.HFunction, set by sema once the signature is known
        # "value" | "ref" | "mut" if the first param is `self: Self/&Self/&mut Self`
        self.self_kind: str | None = None
        # Phase 3c (decisions D-124): the inferred error set `name.Error` of
        # a fn returning `!T` (a types.EnumType, made by sema on demand);
        # the state of its body check (BODY_UNCHECKED / BODY_CHECKING /
        # BODY_CHECKED: sema checks a body early when another one needs its
        # error set); `sets_ready`: every error set its signature mentions
        # is resolved.
        self.error_set = None
        self.body_state = BODY_UNCHECKED
        self.sets_ready = False
        # Phase 4a (comptime, decisions D-137, D-142, D-143): the signature
        # state; ``body_errors``: checking the body reported errors (a
        # comptime call of it stops silently); ``comptime_only``: the result
        # type is comptime-only (``comptime_int`` / ``comptime_float``), so
        # every call is evaluated at compile time and the function is never
        # lowered; ``is_template``: it has ``comptime`` parameters -- only
        # its instances (one per distinct tuple of comptime arguments) are
        # checked and lowered.  For an instance: ``template`` is the
        # function it instantiates, ``comptime_binds`` its comptime
        # parameters as (name, ConstValue) in order, ``first_call`` the call
        # that made it, ``instance_text`` its display name (``zeros(n = 4)``)
        # and ``link_suffix`` the deterministic part of its link name.
        self.sig_state = SIG_UNDECLARED
        self.body_errors = False
        # Phase 5.1c: an M006 in its variadic parameter was reported, so its
        # calls report nothing more (decisions D-292).
        self.rest_error = False
        self.comptime_only = False
        self.is_template = False
        self.template: "FnSymbol | None" = None
        self.comptime_binds: list[tuple[str, ConstValue]] = []
        self.first_call: Span | None = None
        self.instance_text = ""
        self.link_suffix = ""
        # Phase 4b: an instance as types and error sets name it, with its
        # arguments only (``max(i32)``: ``max(i32).Error``, D-147).
        self.short_text = ""
        # Phase 5.3 (decisions D-325): the names of its `@target_features`
        # (None until sema read them), whether one belongs to another
        # architecture, and the extra features a generic instance inherited
        # from the `@target_features` function that instantiated it.
        self.tf_names: list[str] | None = None
        self.tf_foreign = False
        self.inherited_features: tuple[str, ...] = ()
        # Phase 4b (decisions D-146, D-147, D-148, D-149): ``env`` -- the
        # comptime environment of an associated fn of a constructed type
        # (the constructor's bindings), the parent scope of its signature and
        # body; ``memoized``: the result type holds ``type``, so comptime
        # calls are memoized per argument tuple; ``link_symbol``: an
        # instance's link name (``charmi.max(i32)``, a ``#k`` suffix when two
        # spell alike); ``arg_spans``: the type arguments of the call that
        # made an instance, by parameter name (C010); ``lazy``: a member of a
        # constructed type, checked and emitted only once used
        # (``lazy_queued`` then); ``precheck``: the pre-check of a ``pub``
        # generic, never compiled.
        self.env: "LocalScope | None" = None
        # The comptime parameters of a template, in order (phase 4b).
        self.comptime_params: list[ComptimeParam] = []
        self.memoized = False
        self.link_symbol = ""
        self.arg_spans: dict[str, Span] = {}
        self.lazy = False
        self.lazy_queued = False
        # Phase 4c: where a lazy member was first used (its member note) and
        # the instances whose checking used it there (their notes, innermost
        # first; decisions D-161).  ``body_deferred``: a real instance the
        # generic pre-check asked for -- its signature is declared, its body
        # is checked (and the instance compiled) only once real code uses
        # it, so the pre-check never evaluates a `@compile_error` in it
        # (D-157, D-161).
        self.first_use: Span | None = None
        self.first_use_notes: list[str] = []
        self.body_deferred = False
        self.precheck = False
        # A type constructor's instance: ``result_expr`` -- its body returns
        # a `struct` / `enum` expression (directly or through an immutable
        # local), whose type is named after the call and is the type under
        # construction; ``types_made`` -- the types checking its body made
        # (its constants), numbered before those of its calls (D-146 (a)).
        self.result_expr = False
        self.types_made = 0
        # Phase 4e (spec 6.4, decisions D-170, D-173): ``intrinsic`` -- the
        # name of the compiler operation a body-less std function declared
        # ``@intrinsic("meta.lit")`` stands for ("" otherwise);
        # ``macro_params`` -- a macro whose comptime parameters are all
        # ``Tokens`` / ``Ast(K)`` and whose result is code: it is no
        # template (one signature, one body, checked at its definition) and
        # those parameters are ordinary parameters of a comptime-only
        # function (its calls run at compile time).
        self.intrinsic = ""
        self.macro_params = False
        # Phase 4g (spec 3.5, 6.2; decisions D-195, D-196): ``constrained``
        # -- a comptime parameter is constrained by an interface known at the
        # declaration (``comptime W: Writer``), so the body is checked once
        # at its definition (``defn_state``: 0 not yet, 1 running, 2 done);
        # ``defn_failed`` -- that check reported an error (C006, ...), so its
        # calls make no instances (nothing cascades); ``late_constraint``
        # -- a comptime parameter's annotation names an earlier comptime
        # parameter (``comptime S: Sink(T)``), so whether it is a constraint
        # is known only once the definition check evaluates it (D-199).
        self.constrained = False
        self.late_constraint = False
        self.constraints_probed = False
        self.defn_state = 0
        self.defn_failed = False
        # Phase 5a (spec 7.5, decisions D-211): a `test "name" { ... }`
        # block checked as this parameterless `!void` function (sema makes
        # the symbol and its ``decl``; it is defined in no scope, so nothing
        # can name it): the test item, and its link name
        # ``charmi:test:<module>:<k>``.
        self.test_decl: ast.TestDecl | None = None
        self.test_symbol = ""


class ExternFnSymbol(Symbol):
    """A function declared in an ``extern "c" { ... }`` block."""

    def __init__(self, name: str, name_span: Span, decl: ast.FnDecl, abi: str):
        super().__init__(name, name_span, decl)
        self.abi = abi
        self.hext = None  # hir.HExtern, set by sema


# ConstSymbol evaluation states.
CONST_UNEVALUATED = 0
CONST_EVALUATING = 1
CONST_DONE = 2


class ConstValue:
    """The value of a ``const`` item (or of a comptime parameter bound in a
    function instance): an integer, a float, a bool, a type, or any other
    comptime value.

    kind in {"int", "float", "bool", "type", "value", "error", "runtime",
    "opaque"}.  For "int" and "float", ``ty`` is the constant's type
    (``comptime_int`` / ``comptime_float`` if unannotated, decisions D-003,
    D-056).  Phase 4a (decisions D-140, D-143): "value" holds a frozen
    ``comptime`` value of type ``ty`` in ``value`` (a struct, tuple, array,
    enum, reference, slice, function value, ``void``); ``static_obj`` is the
    read-only static object an aggregate constant is emitted as (made once,
    so a constant used in several functions is one global).  ``is_param``:
    the value of a comptime parameter in an instance -- a name in a pattern
    shadows it like any parameter instead of matching it (decisions D-144).
    Phase 4b: "type" is a type (``type_value``; also a type parameter's
    argument, D-145); "runtime" a local of a type constructor's body that
    had no compile-time value when its ``struct`` expression was evaluated
    (C008 where the type's body uses it; ``decl_span`` its declaration,
    D-146); "opaque" a comptime value parameter in the generic pre-check
    (a value of type ``ty`` that is not known, D-148).
    """

    def __init__(self, kind: str, ty: T.Type | None, int_value: int = 0,
                 bool_value: bool = False, type_value: T.Type | None = None,
                 float_value: float = 0.0, value: object = None):
        self.kind = kind
        self.ty = ty
        self.int_value = int_value
        self.bool_value = bool_value
        self.type_value = type_value
        self.float_value = float_value
        self.value = value
        self.static_obj: object = None
        self.is_param = False
        self.decl_span: Span | None = None
        # Phase 4g (decisions D-196): the interface a comptime type
        # parameter's argument satisfies (``comptime W: Writer`` bound to
        # ``File``; also a default method's ``Self``): in that instance the
        # type has the interface's members, defaults included.
        self.constraint: object = None

    def __repr__(self) -> str:
        if self.kind == "int":
            return f"<const int {self.int_value}: {self.ty}>"
        if self.kind == "float":
            return f"<const float {self.float_value}: {self.ty}>"
        if self.kind == "bool":
            return f"<const bool {self.bool_value}>"
        if self.kind == "type":
            return f"<const type {self.type_value}>"
        if self.kind == "value":
            return f"<const value {self.value!r}: {self.ty}>"
        return "<const error>"


class ConstSymbol(Symbol):
    """A ``const`` item (top-level or inside a struct body)."""

    def __init__(self, name: str, name_span: Span, decl: ast.ConstDecl,
                 owner: T.Type | None, qual_name: str):
        super().__init__(name, name_span, decl)
        self.owner = owner
        self.qual_name = qual_name
        self.state = CONST_UNEVALUATED
        self.value: ConstValue | None = None
        # Phase 4b (decisions D-146): the comptime environment of an
        # associated const of a constructed type (the constructor's bindings).
        self.env: "LocalScope | None" = None
        # The nominal struct type created by this const (`const P = struct {...}`).
        self.struct: T.StructType | None = None
        # The nominal enum type created by this const (`const E = enum {...}`).
        self.enum: T.EnumType | None = None


class ImportSymbol(Symbol):
    """``import net.http.client`` / ``import std.net as n``: the name of an
    imported module (also the modules a package ``.*`` import supplies,
    D-103).  ``target`` is that module's scope, or None if the import could
    not be resolved (N009 / D001 / a parse error was reported).  ``pub
    import`` re-exports the module: ``m.util.f()`` from a module importing
    ``m`` (decisions D-086)."""

    def __init__(self, name: str, name_span: Span, decl: ast.ImportDecl):
        super().__init__(name, name_span, decl)
        self.target: ModuleScope | None = None


class ItemImportSymbol(Symbol):
    """``import net.http.client.Request``: the single item ``Request`` of
    module ``from_module`` (D-103).  ``target`` is the imported symbol, or
    None if the import failed (an error was reported: uses of the name
    are then silently erroneous).  Not a member of the importing module:
    ``m.Request`` does not see it (no re-exports of items)."""

    def __init__(self, name: str, name_span: Span, decl: ast.ImportDecl, item: str):
        super().__init__(name, name_span, decl)
        self.item = item
        self.from_module: ModuleScope | None = None
        self.target: Symbol | None = None
        # Phase 4f (decisions D-183): the item is not declared in the target,
        # which has module-level macro calls -- bound by sema once they are
        # expanded (``Checker.bind_pending_imports``).
        self.pending = False


class ErrorSymbol(Symbol):
    """What a name denotes after its lookup already reported an error (a
    failed single-item import, or a name two on-demand imports supply:
    N012, D-105): its uses are silently erroneous, so nothing cascades."""

    def __init__(self, name: str, name_span: Span, decl: ast.Node):
        super().__init__(name, name_span, decl)


class StarImport:
    """An on-demand import (D-103): ``kind`` "module" (``import a.b.*``:
    the visible items of ``target``) or "package" (``import a.*``: the
    modules of package ``package``, ``modules`` maps their short names to
    ``ImportSymbol``s).  ``target`` / ``modules`` are None / empty if the
    import failed."""

    def __init__(self, decl: ast.ImportDecl, kind: str, package: str):
        self.decl = decl
        self.kind = kind
        self.package = package
        self.target: ModuleScope | None = None
        self.modules: dict[str, ImportSymbol] = {}

    def text(self) -> str:
        return import_text(self.decl)


# ---------------------------------------------------------------------------
# Scopes


class ModuleScope:
    """All top-level names of one module (one file, spec 7.6), in
    declaration order, plus the module's place in the graph.

    * ``path``: the file path diagnostics print (``ast.Module.path``);
      ``real_path``: ``os.path.realpath`` of it.
    * ``segs`` / ``module_path``: the module path (``["net", "http",
      "client"]`` / ``"net.http.client"``); ``package_path``: its package
      (``"net.http"``, "" directly under a root); ``package_dir``: the real
      path of the file's directory, which decides ``pub(package)``
      (D-104); ``root``: its ``project.SourceRoot`` (None for an entry file
      outside every root).  Phase 7a (D-424): ``package``: the
      ``project.PackageInfo`` it belongs to (None: the root package, or an
      entry file outside every root); ``local_segs`` / ``local_package_path``:
      the module path in its own package (``client`` for ``http.client`` in
      package ``http``; ``segs`` is the global path), which ``package a.b``
      lines and the module's own imports use.
    * ``display_name``: prefix of the module's qualified names in messages
      and type names (``net.http.client.Request``); "" for the entry module
      (decisions D-085).  ``link_prefix``: prefix of its functions' link
      names after ``charmi.`` (``charmi.util:util.f``); "" for the entry.
    * ``symbols`` / ``order``: declarations and module imports;
      ``imports``: its ``ImportSymbol``s in source order; ``item_imports``:
      single-item imports by bound name; ``star_imports``: on-demand
      imports in source order; ``clash_reported``: imports already
      reported as N011; ``graph``: the ``ModuleGraph`` it belongs to;
      ``index``: its position there.
    """

    def __init__(self, module: ast.Module):
        self.module = module
        self.symbols: dict[str, Symbol] = {}
        self.order: list[Symbol] = []
        self.path = module.path
        self.real_path = module.path
        self.segs: list[str] = []
        self.module_path = ""
        self.package_path = ""
        self.package_dir = ""
        self.root: P.SourceRoot | None = None
        self.package: P.PackageInfo | None = None
        self.local_segs: list[str] = []
        self.local_package_path = ""
        self.display_name = ""
        self.link_prefix = ""
        self.index = 0
        self.imports: list[ImportSymbol] = []
        self.item_imports: dict[str, ItemImportSymbol] = {}
        self.star_imports: list[StarImport] = []
        # Span starts of imports already reported as N011 (once each, D-109).
        self.clash_reported: set[int] = set()
        self.graph: ModuleGraph | None = None

    def lookup(self, name: str) -> Symbol | None:
        """A declaration or module import of this module (what ``m.name``
        names from elsewhere); see ``lookup_unqualified`` for the names a
        module's own code sees."""
        if name in self.symbols:
            return self.symbols[name]
        return None

    def qualify(self, name: str) -> str:
        """The qualified display name of a top-level item ``name``."""
        if self.display_name == "":
            return name
        return self.display_name + "." + name

    def define(self, sym: Symbol, diags: Diagnostics) -> bool:
        """Add the declaration ``sym``; report N002 and return False on a
        duplicate.  A generated item with a ``gensym`` name (phase 4f) is
        kept under ``hkey(name, N)``, apart from every other name."""
        if not check_item_name(sym.name, sym.name_span, diags):
            return False
        key = hkey(sym.name, sym.gensym)
        prev = self.lookup(key)
        if prev is not None:
            report_duplicate(sym.name, sym.name_span, prev.name_span, diags)
            return False
        sym.module = self
        self.symbols[key] = sym
        self.order.append(sym)
        return True

    def set_module_path(self, segs: list[str], root: P.SourceRoot | None) -> None:
        self.segs = segs
        self.module_path = ".".join(segs)
        pkg: list[str] = []
        i = 0
        while i + 1 < len(segs):
            pkg.append(segs[i])
            i += 1
        self.package_path = ".".join(pkg)
        self.package_dir = os.path.dirname(inputs.realpath(self.path))
        self.root = root
        local = segs
        self.package = None
        if root is not None:
            self.package = root.package
            if root.kind == "dep" and len(segs) >= len(root.prefix):
                local = segs[len(root.prefix):]
        self.local_segs = local
        lpkg: list[str] = []
        j = 0
        while j + 1 < len(local):
            lpkg.append(local[j])
            j += 1
        self.local_package_path = ".".join(lpkg)

    def view(self) -> list[tuple[P.SourceRoot, list[str]]]:
        """The roots this module's imports search, with the prefix each is
        imported under (``SearchPath.view_for``, D-424)."""
        assert self.graph is not None
        tests = self.root is not None and self.root.kind == "tests"
        return self.graph.search.view_for(self.package, tests)

    def in_dependency(self) -> bool:
        """The module is a file of a dependency package (not the root
        package, not the standard library)."""
        return self.root is not None and self.root.kind == "dep"


class ModuleGraph:
    """Every module of a program: the entry module first, then the imported
    ones in the order they were first reached (breadth first, imports in
    source order).  ``search`` is the search path (``project.SearchPath``);
    ``stdlib`` its standard library directory.  ``entry_main``: the first
    module is the program's entry point, whose ``main`` sema checks (False
    when the language server analyzes another module of a package)."""

    def __init__(self, search: P.SearchPath):
        self.search = search
        self.stdlib = search.stdlib
        self.modules: list[ModuleScope] = []
        self.by_real_path: dict[str, ModuleScope] = {}
        self.by_module_path: dict[str, ModuleScope] = {}
        self.display_names: set[str] = set()
        self.shadow_reported: set[str] = set()
        self.case_reported: set[str] = set()
        self.entry_main = True
        # In-memory texts by real path (the language server's open
        # documents) used instead of the files on disk.
        self.overlay: dict[str, str] = {}

    def add(self, ms: ModuleScope) -> None:
        ms.index = len(self.modules)
        ms.graph = self
        self.modules.append(ms)
        self.by_real_path[ms.real_path] = ms
        # An entry file outside every root is named by its stem but cannot
        # be imported: its stem may be another file's module path (D-100).
        # Nor can a file whose module path an earlier root also has (an
        # entry file in a later root): imports of that path name the first
        # root's file (spec 7.6, decisions D-109).
        if (ms.root is not None and ms.module_path != "" and ms.module_path not in self.by_module_path
                and P.split_module_path(ms.module_path) is not None):
            if self.first_on_search_path(ms):
                self.by_module_path[ms.module_path] = ms

    def first_on_search_path(self, ms: ModuleScope) -> bool:
        """True unless an earlier root of the search path has another file
        for ``ms``'s module path (the first root wins, spec 7.6)."""
        found = self.search.module_files(ms.segs)
        if len(found) == 0:
            return True  # e.g. a language-server document not yet saved
        return inputs.realpath(found[0][1]) == ms.real_path


def hkey(name: str, hygiene: int) -> str:
    """The key a local binding is kept under (phase 4f, spec 6.4 "Hygiene",
    decisions D-185): its name for code the user wrote, ``name#N`` for a
    name made in the hygiene context N (an expansion or a ``gensym``), so a
    macro's ``let tmp`` neither captures nor is captured by a caller's
    ``tmp`` (``#`` never occurs in an identifier)."""
    if hygiene == 0:
        return name
    return name + "#" + str(hygiene)


def hkey_name(key: str) -> str:
    """The name a ``hkey`` key shows in messages: ``tmp`` for ``tmp#3``."""
    k = key.find("#")
    if k < 0:
        return key
    return key[:k]


class LocalScope:
    """A block scope inside a function body.

    Entries are ``hir.HLocal`` (bindings) or ``ConstValue`` (local ``const``).
    Redefining a name in the same scope shadows the earlier binding (``let x
    = 1`` then ``let x = x +% 1``).  Keys are ``hkey(name, hygiene)`` (phase
    4f): bindings, comptime parameters and local ``const`` declarations are
    all hygienic (decisions D-185).
    """

    def __init__(self, parent: "LocalScope | None"):
        self.parent = parent
        self.names: dict[str, object] = {}
        # Phase 4i review (decisions D-208): a statement-position macro call
        # of this block failed to expand (its error is reported, or dropped
        # by the generic pre-check), so the names its code would declare are
        # missing; an untaken branch after it reports no N001 for them.
        self.macro_failed = False

    def define(self, name: str, entry: object) -> None:
        self.names[name] = entry

    def lookup(self, name: str) -> object | None:
        scope: LocalScope | None = self
        while scope is not None:
            if name in scope.names:
                return scope.names[name]
            scope = scope.parent
        return None

    def after_failed_macro(self) -> bool:
        """This block, or one it is nested in, has a ``macro_failed``."""
        scope: LocalScope | None = self
        while scope is not None:
            if scope.macro_failed:
                return True
            scope = scope.parent
        return False


# ---------------------------------------------------------------------------
# Visibility and name lookup (decisions D-086, D-104, D-105)


def same_package(a: ModuleScope | None, b: ModuleScope | None) -> bool:
    """True if two modules are in the same package directory (``pub(package)``,
    D-104)."""
    if a is None or b is None:
        return False
    if a is b:
        return True
    if is_std_module(a) and is_std_module(b):
        # The standard library is one package for `pub(package)` (phase 6f,
        # decisions D-368): std.crypto.random reaches std.sys / std.os, and
        # std.env makes and retires std.crypto's `Random` token.
        return True
    return a.package_dir != "" and a.package_dir == b.package_dir


def is_std_module(ms: ModuleScope) -> bool:
    """The module is a file of the standard library: its source root is
    std's, or (reached through another root that contains the library
    directory, as `Sema.in_stdlib` allows) its real path is under it."""
    if ms.root is not None and ms.root.kind == "std":
        return True
    g = ms.graph
    if g is None or g.search is None or g.search.stdlib is None or g.search.stdlib == "":
        return False
    top = inputs.realpath(g.search.stdlib)
    return ms.real_path.startswith(top + os.sep)


def visible_from(sym: Symbol, ms: ModuleScope | None) -> bool:
    """A ``pub`` symbol is visible everywhere, a ``pub(package)`` one in its
    package directory, any other one only in its own module."""
    if sym.is_pub or sym.module is None or sym.module is ms:
        return True
    if sym.pub_package and same_package(sym.module, ms):
        return True
    return False


def symbol_identity(sym: Symbol) -> object:
    """What two candidates must share to be the same name: the module of an
    ``ImportSymbol``, else the symbol itself."""
    if isinstance(sym, ImportSymbol) and sym.target is not None:
        return sym.target
    return sym


def lookup_unqualified(ms: ModuleScope, name: str) -> list[Symbol]:
    """The module-level symbols the name ``name`` may denote in the code of
    module ``ms`` (Java rules, D-105): ``[]`` (unknown), ``[sym]``, or
    several symbols supplied by different on-demand imports (ambiguous:
    N012 where it is used).  A failed single-item import yields an
    ``ErrorSymbol`` (uses are silently erroneous).  On-demand imports
    never supply a built-in name (``is_builtin_name``, D-109)."""
    own = ms.lookup(name)
    if own is not None:
        return [own]
    single = ms.item_imports.get(name)
    if single is not None:
        if single.target is not None:
            return [single.target]
        return [ErrorSymbol(name, single.name_span, single.decl)]
    out: list[Symbol] = []
    if is_builtin_name(name):
        # An on-demand import never shadows a built-in name: a module
        # `p/u8.charmi` or an item `None` of `import p.*` is reachable only
        # by an explicit import (Java: an on-demand import never shadows;
        # decisions D-109).
        return out
    seen: list[object] = []
    for star in ms.star_imports:
        cand: Symbol | None = None
        if star.kind == "module" and star.target is not None:
            s = star.target.lookup(name)
            if s is not None and visible_from(s, ms):
                cand = s
        elif star.kind == "package":
            if name in star.modules:
                cand = star.modules[name]
        if cand is None:
            continue
        ident = symbol_identity(cand)
        dup = False
        for x in seen:
            if x is ident:
                dup = True
        if not dup:
            seen.append(ident)
            out.append(cand)
    return out


def star_source(ms: ModuleScope, sym: Symbol) -> str:
    """Which on-demand import of ``ms`` supplies ``sym`` (for N012's
    message): ``import a.b.*``."""
    for star in ms.star_imports:
        if star.kind == "module" and star.target is not None:
            s = star.target.lookup(sym.name)
            if s is sym:
                return "`import " + star.text() + "`"
        elif star.kind == "package":
            s2 = star.modules.get(sym.name)
            if s2 is not None and symbol_identity(s2) is symbol_identity(sym):
                return "`import " + star.text() + "`"
    return "an on-demand import"


def symbol_origin(sym: Symbol) -> str:
    """``fn `f` of module `a.b` `` -- for messages naming a candidate."""
    what = "item"
    if isinstance(sym, FnSymbol):
        what = "fn"
    elif isinstance(sym, ExternFnSymbol):
        what = "extern fn"
    elif isinstance(sym, ConstSymbol):
        what = "const"
    elif isinstance(sym, ImportSymbol):
        if sym.target is not None:
            return f"module `{sym.target.module_path}`"
        return "a module"
    where = ""
    if sym.module is not None:
        where = f" of module `{sym.module.module_path}`"
    return f"{what} `{sym.name}`{where}"


# ---------------------------------------------------------------------------
# Helpers shared with sema


def report_duplicate(name: str, span: Span, first: Span | None, diags: Diagnostics) -> None:
    secondary = []
    if first is not None:
        secondary.append(Label(first, f"first definition of `{name}` here"))
    diags.error("N002", f"`{name}` is defined more than once", span,
                label=f"`{name}` redefined here", secondary=secondary)


def check_definable_name(name: str, span: Span, diags: Diagnostics) -> bool:
    """Built-in type names cannot be redefined (decisions D-023)."""
    if name in RESERVED_TYPE_NAMES:
        diags.error("N002", f"`{name}` is a built-in type and cannot be redefined", span,
                    label="redefines a built-in type")
        return False
    return True


def check_item_name(name: str, span: Span, diags: Diagnostics) -> bool:
    """The name of an item, an import, an associated item, an enum variant
    or a local constant: ``check_definable_name``, and never ``_`` (N015),
    which is the topic of a pipeline, the discard and the wildcard but
    never a name (decisions D-133, D-134)."""
    if name == "_":
        diags.error("N015", "`_` cannot name an item", span, label="`_` is not a name",
                    help="`_` is the value of a pipeline in its right-hand side (`x |> f(_)`), the discard "
                         "`_ = e` and the wildcard pattern, so nothing could refer to this item; give it a "
                         "name (decisions D-134)")
        return False
    return check_definable_name(name, span, diags)


def import_name(decl: ast.ImportDecl) -> str:
    """The name an import binds: its alias, else the last path segment."""
    if decl.alias is not None:
        return decl.alias
    if decl.path:
        return decl.path[len(decl.path) - 1]
    return "<import>"


def import_name_span(decl: ast.ImportDecl) -> Span:
    """The span of the name an import binds (its alias or last segment),
    else the whole import."""
    if decl.alias_span is not None:
        return decl.alias_span
    if len(decl.seg_spans) > 0:
        return decl.seg_spans[len(decl.seg_spans) - 1]
    return decl.span


def import_text(decl: ast.ImportDecl) -> str:
    """The import path as written: ``net.http.client``, ``net.http.*``,
    ``./util``, ``../x/y``."""
    if not decl.relative:
        text = ".".join(decl.path)
        if decl.star:
            text = text + ".*"
        return text
    text = "/".join(decl.path)
    if len(decl.path) > 0 and decl.path[0] == "..":
        return text
    return "./" + text


def link_name(sym: Symbol) -> str:
    """The link name of a Charmi function: ``charmi.`` + the module's link
    prefix + the qualified name (``charmi.Ticket.redeem`` in the entry
    module, ``charmi.util:util.f`` elsewhere; decisions D-085)."""
    prefix = ""
    if sym.module is not None:
        prefix = sym.module.link_prefix
    qual = sym.name
    if isinstance(sym, FnSymbol):
        qual = sym.qual_name
    # A member of a constructed type is named after its call (`Pair(i32,
    # u8).swap`); link names spell it without spaces (decisions D-147).
    if sym.link_qual is not None:
        qual = sym.link_qual  # a `gensym` name or a member of its type (phase 4f, D-185)
    return "charmi." + prefix + link_safe(qual)


def link_safe(text: str) -> str:
    """``text`` as link names spell it: ``", "`` as ``","``, any other space
    as ``.``, and a control character (from a string argument of an
    instance, ``Formatted("a\\n", ..)``) as ``\\xNN``,
    so every symbol is one printable line LLVM's frame-size report can
    name (phase 5e, decisions D-252)."""
    t = text.replace(", ", ",").replace(" ", ".")
    out: list[str] = []
    for ch in t:
        o = ord(ch)
        if o < 0x20 or o == 0x7F:
            out.append("\\x%02x" % o)
        else:
            out.append(ch)
    return "".join(out)


def default_stdlib() -> str:
    """``<repo>/std``: the ``std`` directory next to the ``charmi0`` package."""
    return P.default_stdlib()


# ---------------------------------------------------------------------------
# Display names (decisions D-085, D-089, D-100)


def top_level_consts(ms: ModuleScope) -> list[str]:
    """The names of the top-level ``const`` declarations of ``ms`` (from its
    syntax tree: display names are chosen before names are defined)."""
    out: list[str] = []
    for item in ms.module.items:
        if isinstance(item, ast.ConstDecl):
            out.append(item.name)
    return out


def item_prefix(ms: ModuleScope) -> str:
    """What the items of ``ms`` print after: "" for the entry module, its
    display name once chosen, else (not chosen yet) its module path."""
    if ms.index == 0:
        return ""
    if ms.display_name != "":
        return ms.display_name
    return ms.module_path


def display_name_taken(graph: ModuleGraph, ms: ModuleScope, name: str) -> bool:
    """True if module ``ms`` displayed as ``name`` would print like
    something else: another module's display name, or the nested items of a
    top-level ``const`` of another module -- the entry's ``const util =
    struct { pub const P = ... }`` prints its ``P`` as ``util.P``, module
    ``a``'s ``const b`` its nested ``c`` as ``a.b.c``, like module
    ``a.b``'s ``c`` (decisions D-100, D-109)."""
    if name == "" or name in graph.display_names:
        return True
    for other in graph.modules:
        if other is ms:
            continue
        prefix = item_prefix(other)
        for k in top_level_consts(other):
            p = k
            if prefix != "":
                p = prefix + "." + k
            if name == p or name.startswith(p + "."):
                return True
    return False


def module_display_name(graph: ModuleGraph, ms: ModuleScope) -> str:
    """The display name of a module: its module path (``net.http.client``),
    or, if that is taken (``display_name_taken``), its file path under its
    source root without ``.charmi`` (``sub/util``, ``./util`` directly
    under the root, ``std/net`` in the standard library), then ``#N``.  A
    ``/`` is in no Charmi name, so a path form never prints like an item."""
    name = ms.module_path
    if not display_name_taken(graph, ms, name):
        return name
    key = "/".join(ms.segs)
    if "/" not in key:
        key = "./" + key
    if not display_name_taken(graph, ms, key):
        return key
    n = len(graph.modules)
    while display_name_taken(graph, ms, key + "#" + str(n)):
        n += 1
    return key + "#" + str(n)


def assign_display_names(graph: ModuleGraph) -> None:
    """Choose every imported module's display name and link prefix, in
    graph order, once all modules are loaded (so a clash is found whichever
    module was loaded first); the entry module keeps "" (D-085)."""
    for ms in graph.modules:
        if ms.index == 0:
            continue
        ms.display_name = module_display_name(graph, ms)
        ms.link_prefix = ms.display_name + ":"
        graph.display_names.add(ms.display_name)


# ---------------------------------------------------------------------------
# Loading modules


def read_module_source(graph: ModuleGraph, path: str, span: Span | None,
                       diags: Diagnostics) -> SourceFile | None:
    """Read a module file (or its overlay text); D001 at ``span`` if it
    cannot be read."""
    real = inputs.realpath(path)
    if real in graph.overlay:
        src = SourceFile(path, graph.overlay[real])
        src.volatile = overlay_differs(path, src.text)  # an unsaved buffer is never cached (phase 7c)
        return src
    try:
        text = inputs.read_text(path)
    except (OSError, UnicodeDecodeError) as exc:
        diags.error("D001", f"cannot read module file `{path}`: {exc}", span, label="imported here")
        return None
    return SourceFile(path, text)


def overlay_differs(path: str, text: str) -> bool:
    """The overlay ``text`` of ``path`` (an open editor buffer) is not what
    the file holds on disk."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read() != text
    except (OSError, UnicodeDecodeError):
        return True


def file_start_span(graph: ModuleGraph, path: str) -> Span | None:
    """The first line of the file ``path`` (where a warning about a whole
    file is reported), or None if it cannot be read."""
    src = read_module_source(graph, path, None, Diagnostics())
    if src is None:
        return None
    end = src.text.find("\n")
    if end < 0:
        end = len(src.text)
    return Span(src, 0, end)


def check_package_decl(ms: ModuleScope, diags: Diagnostics) -> None:
    """N010 if the file's ``package a.b`` line does not name its directory
    (D-102)."""
    pkg = ms.module.package
    if pkg is None:
        return
    span = ms.module.package_span
    written = ".".join(pkg)
    if written == ms.local_package_path and ms.root is not None:
        return
    if ms.root is None:
        reason = ""
        if ms.graph is not None:
            reason = ms.graph.search.no_module_path_reason(ms.path)
        if reason != "":
            diags.error("N010", f"`package {written}` in `{ms.path}`, which belongs to no package: {reason}",
                        span, label="no package here",
                        help="remove the `package` line, or rename the directory to a name an import can spell "
                             "(spec 7.6; decisions D-102, D-109)")
            return
        diags.error("N010", f"`package {written}` in a file outside every source root", span,
                    label="no package here",
                    help="remove the `package` line: only files under a source root belong to a package "
                         "(spec 7.6; decisions D-102)")
        return
    if ms.local_package_path == "":
        diags.error("N010", f"`package {written}` does not match the directory of `{ms.path}`: it is directly "
                    f"under the source root `{ms.root.dir}`", span, label="wrong package",
                    help="remove the `package` line: files directly under a source root have no package "
                         "(spec 7.6; decisions D-102)")
        return
    diags.error("N010", f"`package {written}` does not match the directory of `{ms.path}`: it is in package "
                f"`{ms.local_package_path}`", span, label="wrong package",
                help=f"write `package {ms.local_package_path}`, or move the file to the directory of package "
                     f"`{written}` (spec 7.6; decisions D-102)")


def case_clash(graph: ModuleGraph, path: str, span: Span | None, diags: Diagnostics) -> None:
    """N016 (once per directory entry) if module file ``path`` has a sibling
    module file or package directory whose name differs only in case
    (``Format.charmi`` beside ``format.charmi``, ``net/`` beside ``Net.charmi``):
    the two cannot both exist on a case-insensitive file system such as
    macOS's APFS or Windows's NTFS (decisions D-514)."""
    d = os.path.dirname(path)
    base = os.path.basename(path)
    stem = base[:len(base) - len(P.SOURCE_EXT)]
    try:
        names = inputs.listdir(d)
    except OSError:
        return
    others: list[str] = []
    for n in sorted(names):
        other = n
        if n.endswith(P.SOURCE_EXT):
            other = n[:len(n) - len(P.SOURCE_EXT)]
        if other != stem and other.casefold() == stem.casefold() and (n.endswith(P.SOURCE_EXT) or
                                                                       inputs.isdir(os.path.join(d, n))):
            others.append(os.path.join(d, n))
    key = os.path.join(d, stem.casefold())
    if len(others) == 0 or key in graph.case_reported:
        return
    graph.case_reported.add(key)
    diags.error("N016", f"module file `{path}` and `{others[0]}` differ only in case", span,
                label="case-only clash",
                notes=["a case-insensitive file system (macOS, Windows) cannot hold both, so the package "
                       "cannot be checked out there"],
                help="rename one of them (decisions D-514)")


def warn_shadowed(graph: ModuleGraph, module_path: str, found: list[tuple[P.SourceRoot, str]],
                  span: Span | None, diags: Diagnostics) -> None:
    """N013 (once per module path) if a later root also has the module
    (spec 7.6 "Search path"; D-106)."""
    if len(found) < 2 or module_path in graph.shadow_reported:
        return
    first_root, first_path = found[0]
    first_real = inputs.realpath(first_path)
    entry_real = ""
    if len(graph.modules) > 0:
        entry_real = graph.modules[0].real_path
    i = 1
    while i < len(found):
        root, path = found[i]
        real = inputs.realpath(path)
        if real != first_real:
            graph.shadow_reported.add(module_path)
            order = (f"the first source root containing a module wins: {first_root.describe()} comes before "
                     f"{root.describe()} on the search path")
            if real == entry_real:
                # The entry file lies in the later root: it is compiled as
                # the program's entry, but cannot be imported by its path
                # (D-109).
                diags.warning("N013", f"module `{module_path}` in the entry file `{path}` is shadowed by "
                              f"`{first_path}`", span, label=f"resolved to `{first_path}`",
                              notes=[f"{order}, so this import names `{first_path}`; the entry module "
                                     f"`{path}` is compiled but cannot be imported by its path"],
                              help="rename one of the modules, or build the entry from the first root "
                                   "(decisions D-106, D-109)")
                return
            diags.warning("N013", f"module `{module_path}` in `{path}` is shadowed by `{first_path}`", span,
                          label="resolved to the first",
                          notes=[f"{order}, and `{path}` is not compiled"],
                          help="rename one of the modules, or remove the root that should not provide it "
                               "(decisions D-106)")
            return
        i += 1


def load_module(graph: ModuleGraph, root: P.SourceRoot, path: str, segs: list[str], span: Span | None,
                diags: Diagnostics) -> ModuleScope | None:
    """The scope of module ``segs`` (file ``path`` in ``root``), reading
    and parsing it the first time (None if it cannot be read)."""
    key = ".".join(segs)
    if key in graph.by_module_path:
        return graph.by_module_path[key]
    real = inputs.realpath(path)
    if real in graph.by_real_path:
        return graph.by_real_path[real]  # one file reached through overlapping roots
    src = read_module_source(graph, path, span, diags)
    if src is None:
        return None
    # One file has one module path whichever import reaches it: its path
    # under the first root that contains it (overlapping roots such as
    # `src` and `src/net`; D-109), as for the entry file.
    loc = graph.search.locate(path)
    in_std = root.kind == "std"
    if loc is not None:
        in_std = loc[0].kind == "std"
    src, module = buildcache.parse_cached(src, diags, in_std)  # the `ast` namespace (phase 7c)
    ms = ModuleScope(module)
    ms.real_path = real
    if loc is not None:
        root = loc[0]
        segs = loc[1]
    if root.kind == "std" and len(segs) > 1:
        # Code values show a standard-library file by its place in the
        # library, not where it is installed (phase 4e, decisions D-179).
        src.value_path = "<std>/" + "/".join(segs[1:]) + P.SOURCE_EXT
    elif root.kind == "dep" and root.package is not None:
        # ... and a dependency's by its place in the package, so the package
        # cache's path reaches no code value or binary (phase 7a, D-424).
        src.value_path = root.package.name + "/" + "/".join(segs[1:]) + P.SOURCE_EXT
    ms.set_module_path(segs, root)
    graph.add(ms)  # its display name is chosen once every module is loaded
    return ms


# ---------------------------------------------------------------------------
# Import resolution (decisions D-103)


class ImportPlan:
    """What an import resolved to, before names are bound: ``kind`` is
    "module", "item", "star-module", "star-package" or "" (failed);
    ``target`` the module (the item's module for "item"); ``modules`` the
    package's modules by short name for "star-package"."""

    def __init__(self, decl: ast.ImportDecl, kind: str):
        self.decl = decl
        self.kind = kind
        self.target: ModuleScope | None = None
        self.modules: list[tuple[str, ModuleScope]] = []


def path_text(segs: list[str]) -> str:
    return ".".join(segs)


def relative_help(decl: ast.ImportDecl, importer: ModuleScope, search: P.SearchPath) -> str:
    """The help of the N009 for a relative import: the absolute module path
    the file it names has (spec 7.6; D-103)."""
    base = os.path.dirname(importer.path)
    for seg in decl.path:
        base = os.path.join(base, seg)
    base = os.path.normpath(base)
    flat = base + P.SOURCE_EXT
    nested = os.path.join(base, "mod" + P.SOURCE_EXT)
    alias = ""
    if decl.alias is not None:
        alias = " as " + decl.alias
    if not inputs.isfile(flat) and inputs.isfile(nested):
        loc = search.locate(nested)
        if loc is not None:
            segs = loc[1][:len(loc[1]) - 1]
            return (f"`mod.charmi` no longer names its directory: move `{nested}` to `{flat}` and write "
                    f"`import {path_text(segs)}{alias}` (spec 7.6; decisions D-103)")
    loc = search.locate(flat)
    if loc is None:
        reason = search.no_module_path_reason(flat)
        if reason != "":
            return (f"imports are absolute module paths on the search path ({search.describe()}); `{flat}` has "
                    f"none: {reason} (spec 7.6; decisions D-103, D-109)")
        return (f"imports are absolute module paths on the search path ({search.describe()}); `{flat}` is "
                "not under any of them (spec 7.6; decisions D-103)")
    return f"write `import {path_text(loc[1])}{alias}`: imports are absolute module paths (spec 7.6; decisions D-103)"


def view_of(importer: ModuleScope | None) -> list[tuple[P.SourceRoot, list[str]]] | None:
    """The importing module's package view, or None (the global paths) for
    an import made by no module (the implicit ones)."""
    if importer is None or importer.graph is None:
        return None
    return importer.view()


def not_found_error(decl: ast.ImportDecl, segs: list[str], search: P.SearchPath, diags: Diagnostics,
                    importer: ModuleScope | None = None) -> None:
    text = path_text(segs)
    view = view_of(importer)
    if len(segs) > 0 and segs[0] in search.failed_packages and importer is not None:
        return  # the dependency itself failed (D004, D008, D009): reported once, not at every import
    odd = search.odd_module_paths(segs, view)
    if len(odd) > 0:
        diags.error("N009", f"cannot find module `{text}`: `{odd[0]}` is not a regular file", decl.span,
                    label="not a module file",
                    help="a module is a file `name.charmi`; a directory is a package (decisions D-103)")
        return
    help = f"module `{text}` is the file `{'/'.join(segs)}.charmi` under a source root (spec 7.6; decisions D-100)"
    if importer is not None:
        hidden = search.hidden_package(segs, importer.package, importer.root is not None
                                       and importer.root.kind == "tests")
        if hidden is not None:
            where = "the root `charmi.toml`" if importer.package is None or importer.package.kind != "dep" \
                else f"the `charmi.toml` of `{importer.package.name}`"
            if hidden.dev_only and (importer.package is None or importer.package.kind != "dep"):
                help = (f"`{hidden.name}` is a `[dev-dependencies]` entry, visible only to modules of the "
                        f"`tests/` root (decisions D-424)")
            else:
                help = (f"add `{hidden.name}` to `[dependencies]` in {where}: a package sees its own direct "
                        f"dependencies only (decisions D-424)")
    diags.error("N009", f"cannot find module `{text}` on the search path ({search.describe(view)})", decl.span,
                label="module not found", help=help)


def package_error(decl: ast.ImportDecl, segs: list[str], dirs: list[tuple[P.SourceRoot, str]],
                  diags: Diagnostics) -> None:
    """``import a.b`` where ``a.b`` is only a package (a directory)."""
    text = path_text(segs)
    d = dirs[0][1]
    nested = os.path.join(d, "mod" + P.SOURCE_EXT)
    help = (f"import one of its modules (`import {text}.name`) or all of them (`import {text}.*`) "
            "(decisions D-103)")
    if inputs.isfile(nested):
        help = (f"`mod.charmi` no longer names its directory: move `{nested}` to `{d}{P.SOURCE_EXT}` to make "
                f"it module `{text}` (spec 7.6; decisions D-103)")
    diags.error("N009", f"`{text}` is a package (the directory `{d}`), not a module", decl.span,
                label="a package", help=help)


def find_module(graph: ModuleGraph, segs: list[str], span: Span | None, diags: Diagnostics,
                importer: ModuleScope | None = None) -> tuple[bool, ModuleScope | None]:
    """(exists, scope) of module ``segs`` as ``importer`` imports it (its
    package view; default the global paths): the first root that has it
    wins (N013 for the others); scope is None if the file cannot be read."""
    entries = graph.search.module_entries(segs, view_of(importer))
    if len(entries) == 0:
        return False, None
    found: list[tuple[P.SourceRoot, str]] = []
    for e in entries:
        found.append((e[0], e[1]))
    gsegs = entries[0][2]
    warn_shadowed(graph, path_text(gsegs), found, span, diags)
    root, path = found[0]
    case_clash(graph, path, span, diags)
    return True, load_module(graph, root, path, gsegs, span, diags)


def package_modules(graph: ModuleGraph, segs: list[str], dirs: list[tuple[P.SourceRoot, str]], span: Span,
                    diags: Diagnostics, importer: ModuleScope | None = None) -> list[tuple[str, ModuleScope]]:
    """Every module of package ``segs`` (``import a.b.*``), by short name,
    sorted by name: each ``*.charmi`` file directly in one of its
    directories, the first root winning (D-103)."""
    names: list[str] = []
    for root, d in dirs:
        try:
            entries = sorted(inputs.listdir(d))
        except OSError:
            continue
        for fn in entries:
            if not fn.endswith(P.SOURCE_EXT):
                continue
            stem = fn[:len(fn) - len(P.SOURCE_EXT)]
            if not P.is_identifier(stem) or stem in names:
                continue
            if inputs.isfile(os.path.join(d, fn)):
                names.append(stem)
    names.sort()
    out: list[tuple[str, ModuleScope]] = []
    for name in names:
        msegs = list(segs)
        msegs.append(name)
        exists, ms = find_module(graph, msegs, span, diags, importer)
        if exists and ms is not None:
            out.append((name, ms))
    return out


def plan_import(graph: ModuleGraph, importer: ModuleScope, decl: ast.ImportDecl,
                diags: Diagnostics) -> ImportPlan:
    """Resolve an import's path to a module, an item of a module, or a
    package (loading the modules it names), reporting N009 / T015."""
    search = graph.search
    view = view_of(importer)
    if decl.relative:
        diags.error("N009", f"relative imports were removed: `import {import_text(decl)}`", decl.span,
                    label="relative import", help=relative_help(decl, importer, search))
        return ImportPlan(decl, "")
    segs = decl.path
    if len(segs) == 0:
        return ImportPlan(decl, "")
    exported = decl.is_pub or decl.pub_package
    if decl.star:
        exists, ms = find_module(graph, segs, decl.span, diags, importer)
        if exists:
            plan = ImportPlan(decl, "star-module")
            plan.target = ms
        else:
            dirs = search.package_dirs(segs, view)
            if len(dirs) == 0:
                not_found_error(decl, segs, search, diags, importer)
                return ImportPlan(decl, "")
            plan = ImportPlan(decl, "star-package")
            plan.modules = package_modules(graph, segs, dirs, decl.span, diags, importer)
        if exported:
            diags.error("T015", f"an on-demand import cannot be `pub`: `import {import_text(decl)}`", decl.span,
                        label="re-exports names",
                        help="only a module import (`pub import a.b`) can be re-exported (decisions D-103)")
        return plan
    exists, ms = find_module(graph, segs, decl.span, diags, importer)
    if exists:
        plan = ImportPlan(decl, "module")
        plan.target = ms
        return plan
    if len(segs) >= 2:
        prefix: list[str] = []
        i = 0
        while i + 1 < len(segs):
            prefix.append(segs[i])
            i += 1
        pexists, pms = find_module(graph, prefix, decl.span, diags, importer)
        if pexists:
            plan = ImportPlan(decl, "item")
            plan.target = pms
            if exported:
                diags.error("T015", f"a single item cannot be re-exported: `import {import_text(decl)}`",
                            decl.span, label="re-exports an item",
                            help="only a module import (`pub import a.b`) can be re-exported; import the item "
                                 "where it is used (decisions D-103)")
            return plan
    dirs = search.package_dirs(segs, view)
    if len(dirs) > 0:
        package_error(decl, segs, dirs, diags)
        return ImportPlan(decl, "")
    not_found_error(decl, segs, search, diags, importer)
    return ImportPlan(decl, "")


def conflict_error(name: str, span: Span, other: Span, other_what: str, diags: Diagnostics) -> None:
    """N011: an import binding ``name`` clashes with ``other`` (D-105)."""
    diags.error("N011", f"the import of `{name}` conflicts with {other_what} of `{name}`", span,
                label=f"`{name}` imported here", secondary=[Label(other, f"`{name}` also bound here")],
                help="use `as` to import it under another name (decisions D-105)")


def bind_module_import(ms: ModuleScope, plan: ImportPlan, diags: Diagnostics) -> None:
    """``import a.b`` / ``import a.b as x``: bind the module's name in
    ``ms`` (N002 for a built-in type name, N011 for a clash)."""
    decl = plan.decl
    name = import_name(decl)
    nspan = import_name_span(decl)
    if not check_item_name(name, nspan, diags):
        return
    isym = ImportSymbol(name, decl.span, decl)
    isym.target = plan.target
    prev = ms.lookup(name)
    if prev is not None:
        if isinstance(prev, ImportSymbol) and prev.target is not None and prev.target is plan.target:
            return  # the same module imported again under the same name (D-105)
        what = "the declaration"
        if isinstance(prev, ImportSymbol):
            what = "another import"
        if isinstance(prev, ImportSymbol) and prev.decl.span.start > decl.span.start:
            conflict_error(name, prev.decl.span, decl.span, "another import", diags)
            return
        conflict_error(name, decl.span, prev.name_span, what, diags)
        return
    isym.module = ms
    ms.symbols[name] = isym
    ms.order.append(isym)
    ms.imports.append(isym)


def bind_item_import(ms: ModuleScope, plan: ImportPlan, diags: Diagnostics) -> None:
    """``import a.b.Item``: N001 / N007 for a missing / invisible item,
    N011 for a clash (D-103, D-105)."""
    decl = plan.decl
    item = decl.path[len(decl.path) - 1]
    name = import_name(decl)
    nspan = import_name_span(decl)
    if not check_item_name(name, nspan, diags):
        return
    isym = ItemImportSymbol(name, decl.span, decl, item)
    isym.module = ms
    isym.from_module = plan.target
    target = plan.target
    if target is not None:
        found = target.lookup(item)
        item_span = decl.seg_spans[len(decl.seg_spans) - 1] if len(decl.seg_spans) > 0 else decl.span
        if found is None and has_macro_items(target):
            isym.pending = True  # a macro item may generate it (phase 4f, D-183)
        elif found is None:
            help = None
            for other in target.module.items:
                if isinstance(other, ast.ImportDecl) and not other.star and import_name(other) == item:
                    help = (f"`{item}` is imported by `{target.module_path}`, not declared there: import it from "
                            f"where it is declared (`import {import_text(other)}`; decisions D-103)")
            diags.error("N001", f"cannot find `{item}` in module `{target.module_path}` (and there is no module "
                        f"`{import_text(decl)}`)", item_span, label="not found in this module", help=help)
        else:
            if not visible_from(found, ms):
                report_private(found, target, item_span, diags)
            isym.target = found
    prev = ms.lookup(name)
    if prev is not None:
        if prev is isym.target:
            return  # importing a module's own item into it (D-105)
        if isinstance(prev, ImportSymbol) and prev.decl.span.start > decl.span.start:
            # The later module import is the offending one: reported once,
            # however many item imports it clashes with; this item import
            # may still clash with an earlier one (D-109).
            if prev.decl.span.start not in ms.clash_reported:
                ms.clash_reported.add(prev.decl.span.start)
                conflict_error(name, prev.decl.span, decl.span, "another import", diags)
        else:
            what = "the declaration"
            if isinstance(prev, ImportSymbol):
                what = "another import"
            conflict_error(name, decl.span, prev.name_span, what, diags)
            return
    first = ms.item_imports.get(name)
    if first is not None:
        if first.target is not None and first.target is isym.target:
            return  # the same item imported twice (D-105)
        conflict_error(name, decl.span, first.decl.span, "another import", diags)
        return
    ms.item_imports[name] = isym


def has_macro_items(ms: ModuleScope) -> bool:
    for it in ms.module.items:
        if isinstance(it, ast.MacroItem):
            return True
    return False


def report_private(sym: Symbol, target: ModuleScope, span: Span, diags: Diagnostics) -> None:
    """N007 for importing an item the importer cannot see (D-086, D-104)."""
    if sym.pub_package:
        diags.error("N007", f"`{sym.name}` is visible only in package `{package_label(target)}`", span,
                    label="package-private item", secondary=[Label(sym.name_span, f"`{sym.name}` defined here")],
                    help=f"declare it `pub` in `{target.path}` to use it from other packages (decisions D-104)")
        return
    diags.error("N007", f"`{sym.name}` is private to module `{target.module_path}`", span,
                label="private item", secondary=[Label(sym.name_span, f"`{sym.name}` defined here")],
                help=f"declare it `pub` in `{target.path}` to use it from other modules (decisions D-086)")


def package_label(ms: ModuleScope) -> str:
    """``net.http``, or the directory for modules directly under a root;
    ``std`` for every standard-library module (one package, D-368)."""
    if is_std_module(ms):
        return "std"
    if ms.package_path != "":
        return ms.package_path
    if ms.root is not None:
        return f"<{ms.root.dir}>"
    return f"<{os.path.dirname(ms.path)}>"


def bind_star_import(ms: ModuleScope, plan: ImportPlan) -> None:
    decl = plan.decl
    if plan.kind == "star-module":
        star = StarImport(decl, "module", "")
        star.target = plan.target
        ms.star_imports.append(star)
        return
    star = StarImport(decl, "package", path_text(decl.path))
    for name, target in plan.modules:
        isym = ImportSymbol(name, decl.span, decl)
        isym.module = ms
        isym.is_pub = False
        isym.pub_package = False
        isym.target = target
        star.modules[name] = isym
    ms.star_imports.append(star)


# ---------------------------------------------------------------------------
# Entry points


def define_module_names(scope: ModuleScope, diags: Diagnostics) -> None:
    """One symbol per top-level declaration of ``scope.module`` (N002 on
    duplicates).  Imports are bound by ``resolve`` once their targets are
    known.  A ``test`` defines no name, but two tests of one module named
    alike are N002 too, labelled at both (phase 5a, decisions D-210)."""
    tests: dict[str, Span] = {}
    for item in scope.module.items:
        if isinstance(item, ast.TestDecl):
            span = item.name_span if item.name_span is not None else item.span
            first = tests.get(item.name)
            if first is not None:
                diags.error("N002", f"two tests are named `test \"{item.name}\"`", span,
                            label="second test of this name", secondary=[Label(first, "first test of this name")],
                            help="test names identify tests in `charmi0 test` output and `--filter`; rename one "
                                 "(decisions D-210)")
            else:
                tests[item.name] = span
            continue
        if isinstance(item, ast.FnDecl):
            if item.is_extern:
                abi = item.abi if item.abi is not None else "c"
                scope.define(ExternFnSymbol(item.name, item.name_span, item, abi), diags)
            else:
                scope.define(FnSymbol(item.name, item.name_span, item, None, scope.qualify(item.name)), diags)
        elif isinstance(item, ast.ConstDecl):
            scope.define(ConstSymbol(item.name, item.name_span, item, None, scope.qualify(item.name)), diags)
        elif isinstance(item, ast.ExternBlock):
            for fn in item.fns:
                esym = ExternFnSymbol(fn.name, fn.name_span, fn, item.abi)
                if item.is_pub:
                    esym.is_pub = True  # `pub extern "c" { ... }` exports every fn
                if item.pub_package and not esym.is_pub:
                    esym.pub_package = True
                scope.define(esym, diags)
        # ImportDecl: bound by resolve; ComptimeItem / MacroItem define no
        # names (a macro's generated items are defined by sema).


def standalone_graph(scope: ModuleScope) -> ModuleGraph:
    """A graph holding only ``scope`` (a module checked on its own, e.g. a
    scope built by hand in unit tests)."""
    graph = ModuleGraph(P.make_search_path(None, os.path.dirname(scope.path), [], None))
    graph.add(scope)
    return graph


def setup_entry(entry: ModuleScope, search: P.SearchPath) -> None:
    """The entry module's path: where it lies under a root, else its stem
    (a file outside every root, D-100)."""
    entry.real_path = inputs.realpath(entry.path)
    loc = search.locate(entry.path)
    if loc is not None:
        entry.set_module_path(loc[1], loc[0])
        return
    stem = os.path.splitext(os.path.basename(entry.path))[0]
    dloc = search.locate_dir(os.path.dirname(entry.path))
    if dloc is not None:
        # Named unlike a module (`src/net/my-test.charmi`): in the package
        # of its directory (its `package net` line is right and it sees
        # `pub(package)` items), but it cannot be imported (D-109).
        segs = list(dloc[1])
        segs.append(stem)
        entry.set_module_path(segs, dloc[0])
        return
    entry.set_module_path([stem], None)


def resolve(module: ast.Module, diags: Diagnostics, stdlib: str | None = None,
            search: P.SearchPath | None = None, entry_main: bool = True,
            overlay: dict[str, str] | None = None, extra: list[str] | None = None,
            implicit: list[list[str]] | None = None) -> ModuleScope:
    """Resolve ``module`` and every module its imports reach.  Returns the
    entry module's scope; ``scope.graph.modules`` lists all of them.

    ``search``: the search path (default: from the ``charmi.toml`` above
    ``module.path``, or its directory, plus ``stdlib``); ``entry_main``:
    the entry module is the program's entry point (its ``main`` is
    checked); ``overlay``: in-memory texts by real path used instead of
    the files (the language server's open documents).  Phase 5a
    (decisions D-216): ``extra`` -- files loaded as modules of the program
    too (`charmi0 test` of a package: every file of its own roots and its
    ``tests/`` root; of the standard library: every ``std.*`` file), each
    by its module path on the search path (the first root wins, N013 for
    the shadowed file); ``implicit`` -- module paths loaded when they
    exist (std.testing for the test runner, D-215)."""
    if search is None:
        search = P.search_path_for_file(module.path, [], stdlib, diags)
    graph = ModuleGraph(search)
    graph.entry_main = entry_main
    if overlay is not None:
        for k in overlay:
            graph.overlay[k] = overlay[k]
    entry = ModuleScope(module)
    setup_entry(entry, search)
    graph.add(entry)
    if extra is not None:
        for path in extra:
            if inputs.realpath(path) in graph.by_real_path:
                continue
            loc = search.locate(path)
            if loc is None:
                continue
            found = search.module_files(loc[1])
            if len(found) == 0:
                continue
            if inputs.realpath(found[0][1]) != inputs.realpath(path):
                # This file is shadowed by an earlier root's (`tests/util`
                # by `src/util`): N013 at its first line, and it is not
                # compiled (spec 7.6; D-106, D-216).
                warn_shadowed(graph, ".".join(loc[1]), found, file_start_span(graph, path), diags)
            load_module(graph, found[0][0], found[0][1], loc[1], None, diags)
    if implicit is not None:
        for segs in implicit:
            if ".".join(segs) not in graph.by_module_path:
                find_module(graph, segs, None, diags)
    plans: dict[int, list[ImportPlan]] = {}
    i = 0
    while i < len(graph.modules):
        ms = graph.modules[i]
        if ms.module.names_env and ENV_MODULE not in graph.by_module_path:
            # `Env` is a soft built-in name for std.env's `Env` (phase 5f,
            # D-255): the module is loaded on first mention (the
            # standard library's own modules, and a std without
            # env.charmi -- N009 at the use -- load nothing).
            find_module(graph, ["std", "env"], None, diags)
        check_package_decl(ms, diags)
        mplans: list[ImportPlan] = []
        for item in ms.module.items:
            if isinstance(item, ast.ImportDecl):
                mplans.append(plan_import(graph, ms, item, diags))
        plans[i] = mplans
        i += 1
    # Every module is loaded: choose display names (they qualify the
    # symbols' names), then define each module's declarations.
    assign_display_names(graph)
    for ms in graph.modules:
        define_module_names(ms, diags)
    # Bind names once every module is loaded (cycles need no special case):
    # module imports first, so a single-item import can name a module
    # re-exported by `pub import`; then items and on-demand imports.
    for ms in graph.modules:
        for plan in plans[ms.index]:
            if plan.kind == "module":
                bind_module_import(ms, plan, diags)
    for ms in graph.modules:
        for plan in plans[ms.index]:
            if plan.kind == "item":
                bind_item_import(ms, plan, diags)
            elif plan.kind == "star-module" or plan.kind == "star-package":
                bind_star_import(ms, plan)
    # Failed imports last: their names must not clash with real ones.
    for ms in graph.modules:
        for plan in plans[ms.index]:
            if plan.kind == "" and not plan.decl.star:
                bind_failed_import(ms, plan)
    return entry


def bind_failed_import(ms: ModuleScope, plan: ImportPlan) -> None:
    """A failed non-star import still binds its name (to nothing), so
    that its uses are silently erroneous instead of N001 cascades: as a
    module whose target is None (``m.x`` under it is ERR)."""
    decl = plan.decl
    name = import_name(decl)
    if name in RESERVED_TYPE_NAMES or ms.lookup(name) is not None or name in ms.item_imports:
        return
    isym = ImportSymbol(name, decl.span, decl)
    isym.module = ms
    ms.symbols[name] = isym
    ms.order.append(isym)
    ms.imports.append(isym)


# ---------------------------------------------------------------------------
# `--dump-modules` (phase 8b, decisions D-482; docs/internals.md "charmc and
# the differential harness")


def dump_path(path: str, stdlib: str) -> str:
    """A path as the dumps print it: ``$STD/<rel>`` below the standard
    library, ``$ROOT/<rel>`` below the working directory, else as given --
    so no install path or checkout location reaches a golden."""
    real = inputs.realpath(path)
    std = inputs.realpath(stdlib)
    if real == std:
        return "$STD"
    if real.startswith(std + os.sep):
        return "$STD/" + real[len(std) + 1:]
    root = inputs.realpath(os.getcwd())
    if real == root:
        return "$ROOT"
    if real.startswith(root + os.sep):
        return "$ROOT/" + real[len(root) + 1:]
    return path


def import_targets(ms: ModuleScope, decl: ast.ImportDecl) -> str:
    """What one import of ``ms`` resolved to: the module path(s) it names
    (``|``-separated for a package ``.*``), ``?`` if it failed."""
    for imp in ms.imports:
        if imp.decl is decl and imp.target is not None:
            return imp.target.module_path
    for name in ms.item_imports:
        it = ms.item_imports[name]
        if it.decl is decl and it.from_module is not None:
            return it.from_module.module_path
    for st in ms.star_imports:
        if st.decl is decl:
            if st.target is not None:
                return st.target.module_path
            paths: list[str] = []
            for short in st.modules:
                t = st.modules[short].target
                if t is not None:
                    paths.append(t.module_path)
            paths.sort()
            if len(paths) > 0:
                return "|".join(paths)
    return "?"


def format_modules(entry: ModuleScope, extra: list[str], implicit: list[list[str]]) -> str:
    """One line per module of ``entry``'s graph, in load order::

        module NAME path=PATH roots=[KIND:DIR,...] imports=[IMPORT->TARGET,...] [extra] [implicit]

    ``roots``: the roots its imports search (``ModuleScope.view``);
    ``imports``: each import declaration in source order and the module it
    resolved to; ``extra``: a file the test runner loads as a module
    (``resolve(extra=...)``), ``implicit``: a module loaded without an
    import (std.testing for the test runner)."""
    graph = entry.graph
    assert graph is not None
    stdlib = graph.stdlib
    extra_real: list[str] = []
    for f in extra:
        extra_real.append(inputs.realpath(f))
    implicit_paths: list[str] = []
    for segs in implicit:
        implicit_paths.append(".".join(segs))
    out: list[str] = []
    for ms in graph.modules:
        roots: list[str] = []
        for r, prefix in ms.view():
            text = r.kind + ":" + dump_path(r.dir, stdlib)
            if len(prefix) > 0:
                text = text + "@" + ".".join(prefix)
            roots.append(text)
        imports: list[str] = []
        for item in ms.module.items:
            if isinstance(item, ast.ImportDecl):
                imports.append(import_text(item) + "->" + import_targets(ms, item))
        line = (f"module {ms.module_path} path={dump_path(ms.path, stdlib)} roots=[{', '.join(roots)}] "
                f"imports=[{', '.join(imports)}]")
        if ms.index > 0 and ms.real_path in extra_real:
            line += " extra"
        if ms.module_path in implicit_paths:
            line += " implicit"
        out.append(line + "\n")
    return "".join(out)
