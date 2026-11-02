"""Charmi source for the declarations ``walk.py`` collected (phase 6b,
decisions D-340).

``assign_names`` gives every emitted declaration, field and parameter its
Charmi name: C's ordinary identifiers (functions, typedefs, enumerators,
then macros) keep their names first, tags (``struct``, ``union``,
``enum``) after them, and a name that is a Charmi keyword or built-in name
(``type``, ``u8``, ``None``, ``_``) or is already taken gets a trailing
``_``, recorded in a ``// renamed:`` comment.  An extern function cannot
be renamed (an extern's Charmi name is its C symbol), so such a function is
skipped with a comment instead.  Anonymous records are named
``Parent_field`` (``Parent_anonN`` for a C11 anonymous member).

``render`` writes the module: the header line, ``@link`` (``--link``), the
types and constants in source order (each struct and union followed by its
``comptime`` layout assertions), then one ``extern "c" { .. }`` block of
the functions in source order.  The text is then formatted with
``charmi0 fmt``'s formatter by the caller.
"""

from __future__ import annotations

import os

from .. import lexer, resolve
from . import types as TY
from . import walk as W

EXTRA_RESERVED = ("_", "Self", "Range", "Vector", "Option", "Result")


def is_reserved(name: str) -> bool:
    if name in lexer.KEYWORDS or name in resolve.RESERVED_TYPE_NAMES or name in resolve.BUILTIN_VARIANT_NAMES:
        return True
    for r in EXTRA_RESERVED:
        if name == r:
            return True
    return False


def charmi_ident(name: str) -> str:
    """``name`` with every character that cannot be in a Charmi identifier
    (C's `$`, a universal character name) replaced by `_`."""
    out = ""
    for ch in name:
        if lexer.is_ident_char(ch):
            out += ch
        else:
            out += "_"
    if out == "" or lexer.is_digit(out[0]):
        out = "_" + out
    return out


def why_reserved(name: str) -> str:
    if name in lexer.KEYWORDS:
        return "a Charmi keyword"
    if name in resolve.RESERVED_TYPE_NAMES:
        return "a Charmi built-in type"
    return "a Charmi built-in name"


class Names:
    def __init__(self) -> None:
        self.taken: set[str] = set()

    def claim(self, name: str) -> tuple[str, str]:
        """(the Charmi name for C ``name``, the reason it differs or "")."""
        out = charmi_ident(name)
        why = ""
        if out != name:
            why = "not a Charmi identifier"
        elif is_reserved(out):
            why = why_reserved(out)
            out += "_"
        while out in self.taken or is_reserved(out):
            if why == "":
                why = "the name is taken"
            out += "_"
        self.taken.add(out)
        return out, why


def local_names(items: list) -> None:
    """Fields or parameters: unique within their list, never reserved."""
    seen: set[str] = set()
    for it in items:
        out = charmi_ident(it.c_name)
        why = ""
        if out != it.c_name:
            why = "not a Charmi identifier"
        elif is_reserved(out):
            why = why_reserved(out)
            out += "_"
        while out in seen or is_reserved(out):
            if why == "":
                why = "the name is taken"
            out += "_"
        seen.add(out)
        it.name = out
        if out != it.c_name:
            it.note = f"renamed: C `{it.c_name}` is `{out}` ({why})"


def emitted(d: W.Decl) -> bool:
    return d.status == "ok" or d.status == "opaque"


def assign_names(decls: list[W.Decl]) -> None:
    names = Names()
    # Ordinary identifiers first: functions, typedefs, enumerators.
    for d in decls:
        if d.kind == "func" and d.status == "ok":
            if charmi_ident(d.c_name) != d.c_name:
                d.status = "skipped"
                d.problem = "its name is not a Charmi identifier and an extern's Charmi name is its C symbol"
                continue
            if is_reserved(d.c_name):
                d.status = "skipped"
                d.problem = (f"its name is {why_reserved(d.c_name)} and an extern's Charmi name is its C symbol")
                continue
            d.name, why = names.claim(d.c_name)
            local_names(d.params)
    for d in decls:
        if d.kind == "typedef" and emitted(d):
            claim_into(names, d, d.c_name, "")
    for d in decls:
        if d.kind == "enum" and d.status == "ok":
            for cname, _value in d.consts:
                n, why = names.claim(cname)
                d.const_names.append(n)
                if why != "":
                    d.note += f"// renamed: C `{cname}` is `{n}` ({why})\n"
    # Tags.
    for d in decls:
        if (d.kind == "record" or d.kind == "enum") and emitted(d) and not d.anonymous:
            what = "struct"
            if d.kind == "enum":
                what = "enum"
            elif d.is_union:
                what = "union"
            claim_into(names, d, d.c_name, what)
    # Anonymous records, parents first (worklist order: a parent is found
    # before the records its fields reach).
    by_key: dict[str, W.Decl] = {}
    for d in decls:
        by_key[d.key] = d
    discovery = sorted(decls, key=lambda d: d.order)
    count = 0
    for d in discovery:
        if d.kind == "record" and d.anonymous and emitted(d):
            if d.parent != "" and d.parent in by_key and by_key[d.parent].name != "":
                base = by_key[d.parent].name + "_" + d.parent_field
            else:
                base = f"anon{count}"
                count += 1
            d.name, _why = names.claim(base)
    for d in decls:
        if d.kind == "record" and emitted(d):
            local_names(d.fields)
    # Macros last: a macro naming the same thing as a declaration yields.
    for d in decls:
        if d.kind == "macro" and d.status == "ok":
            claim_into(names, d, d.c_name, "")


def claim_into(names: Names, d: W.Decl, c_name: str, tag: str) -> None:
    n, why = names.claim(c_name)
    d.name = n
    if why != "":
        shown = c_name if tag == "" else tag + " " + c_name
        d.note = f"// renamed: C `{shown}` is `{n}` ({why})\n"


class Emitter:
    def __init__(self, decls: list[W.Decl], opts: W.Options, target: str):
        self.decls = decls
        self.by_key: dict[str, W.Decl] = {}
        for d in decls:
            self.by_key[d.key] = d
        self.opts = opts
        self.target = target
        self.vis = "pub" if opts.pub else "pub(package)"

    def type_name(self, key: str) -> str:
        d = self.by_key[key]
        if d.kind == "typedef" and d.status == "omitted" and d.alias_target != "":
            return self.by_key[d.alias_target].name
        return d.name

    def ty(self, t: TY.CType) -> str:
        if t.kind == "prim":
            return t.name
        if t.kind == "named":
            return self.type_name(t.key)
        if t.kind == "ptr":
            out = "?*" if t.nullable else "*"
            if t.mut:
                out += "mut "
            return out + self.ty(t.inner)
        if t.kind == "array":
            return "[" + str(t.length) + "]" + self.ty(t.inner)
        parts: list[str] = []
        for p in t.params:
            parts.append(self.ty(p))
        if t.variadic:
            parts.append("...")
        out = ('?' if t.nullable else '') + 'extern "c" fn(' + ", ".join(parts) + ")"
        if t.result is not None:
            out += " " + self.ty(t.result)
        return out

    def c_spelling(self, d: W.Decl) -> str:
        if d.kind == "record" or d.kind == "enum":
            what = "enum"
            if d.kind == "record":
                what = "union" if d.is_union else "struct"
            if d.anonymous:
                return f"an anonymous {what}"
            if "@EA@" in d.key or "@SA@" in d.key or "@UA@" in d.key:
                return f"typedef {d.c_name} (an anonymous {what})"
            return f"{what} {d.c_name}"
        if d.kind == "macro":
            return f"macro {d.c_name}"
        if d.kind == "func":
            return f"function {d.c_name}"
        if d.kind == "var":
            return f"variable {d.c_name}"
        return f"typedef {d.c_name}"

    def render(self) -> str:
        lines: list[str] = []
        base = os.path.basename(self.opts.header)
        lines.append(f"// generated by charmi0 bindgen from {base}; do not edit")
        lines.append(f"// target: {self.target} (each `comptime` block checks a layout against clang's)")
        lines.append("// raw bindings: every call is `unsafe`; write safe wrappers by hand")
        lines.append("")
        funcs: list[str] = []
        for d in self.emission_order():
            if d.status == "blocked" or d.status == "omitted":
                continue
            if d.kind == "func":
                funcs += self.func(d)
                continue
            if d.status == "skipped":
                lines.append(f"// skipped: {self.c_spelling(d)}: {d.problem}")
                lines.append("")
                continue
            if d.kind == "record":
                lines += self.record(d)
            elif d.kind == "enum":
                lines += self.enum(d)
            elif d.kind == "typedef":
                lines += self.note_lines(d.note)
                lines.append(f"/// C `typedef {d.c_name}`.")
                lines.append(f"{self.vis} const {d.name} = {self.ty(d.alias)}")
                lines.append("")
            elif d.kind == "macro":
                lines += self.macro(d)
        if self.opts.link != "":
            lines.append(f'@link("{self.opts.link}")')
        if len(funcs) > 0 or self.opts.link != "":
            lines.append(f'{self.vis} extern "c" {{')
            lines += funcs
            lines.append("}")
        return "\n".join(lines) + "\n"

    def emission_order(self) -> list[W.Decl]:
        """The declarations in source order, except that a typedef comes
        after every emitted record and typedef it names (also behind a
        pointer or in a callback type): `const node_t = node` written before
        `struct node { next: ?*mut node_t }` would be evaluated while
        `node` is still unknown, a T018 cycle, while after it `node` is a
        struct under construction (D-340).  Records never wait, so this
        terminates; the counts make it linear."""
        waiting: set[str] = set()
        for d in self.decls:
            if (d.kind == "record" or d.kind == "typedef") and emitted(d):
                waiting.add(d.key)
        missing: dict[str, int] = {}
        users: dict[str, list[W.Decl]] = {}
        for d in self.decls:
            if d.kind != "typedef" or not emitted(d):
                continue
            deps: set[str] = set()
            for u in d.uses:
                k = u.key
                dep = self.by_key.get(k)
                if dep is not None and dep.kind == "typedef" and dep.status == "omitted" and dep.alias_target != "":
                    k = dep.alias_target
                if k != d.key and k in waiting:
                    deps.add(k)
            missing[d.key] = len(deps)
            for k in sorted(deps):
                lst = users.get(k)
                if lst is None:
                    lst = []
                    users[k] = lst
                lst.append(d)
        out: list[W.Decl] = []
        placed: set[str] = set()
        deferred: set[str] = set()  # passed over in source order, placed once ready
        for d in self.decls:
            if d.key in placed:
                continue
            if d.key in missing and missing[d.key] > 0:
                deferred.add(d.key)  # placed once what it names is
                continue
            work = [d]
            i = 0
            while i < len(work):
                x = work[i]
                i += 1
                out.append(x)
                placed.add(x.key)
                for user in users.get(x.key, []):
                    missing[user.key] -= 1
                    if missing[user.key] == 0 and user.key in deferred and user.key not in placed:
                        work.append(user)
        for d in self.decls:
            if d.key not in placed:
                out.append(d)  # not reached for C input (typedefs do not form cycles alone)
        return out

    def note_lines(self, note: str) -> list[str]:
        out: list[str] = []
        for ln in note.split("\n"):
            if ln != "":
                out.append(ln)
        return out

    def record(self, d: W.Decl) -> list[str]:
        out = self.note_lines(d.note)
        if d.status == "opaque":
            if d.incomplete:
                out.append(f"/// C `{self.c_spelling(d)}`: incomplete in C, so opaque here -- use it only behind "
                           "pointers (its size means nothing).")
            else:
                out.append(f"// skipped: {self.c_spelling(d)}: {d.problem}; emitted opaque -- use it only behind "
                           "pointers.")
                out.append(self.doc(d) + " Opaque here.")
            out.append(f"{self.vis} const {d.name} = @repr(c) struct {{}}")
            out.append("")
            return out
        out.append(self.doc(d))
        head = "@repr(c, packed)" if d.packed else "@repr(c)"
        kw = "union" if d.is_union else "struct"
        out.append(f"{self.vis} const {d.name} = {head} {kw} {{")
        for f in d.fields:
            if f.note != "":
                out.append("    // " + f.note)
            out.append(f"    {self.vis} {f.name}: {self.ty(f.ty)},")
        out.append("}")
        out.append("")
        out += self.layout(d)
        return out

    def doc(self, d: W.Decl) -> str:
        if d.anonymous and d.parent != "" and d.parent in self.by_key:
            what = "union" if d.is_union else "struct"
            p = self.by_key[d.parent]
            return f"/// C: the anonymous {what} of `{p.name}.{d.parent_field}`."
        return f"/// C `{self.c_spelling(d)}`."

    def layout(self, d: W.Decl) -> list[str]:
        """The `comptime` assertions of ``d``'s C layout (clang's numbers
        for the target): C011 naming the type or field when Charmi's layout
        differs (a 6a layout bug, a `--target` other than the build's)."""
        n = d.name
        out = ["comptime {"]
        out.append(f'    comptime if {n}.size != {d.size} {{ @compile_error("bindgen layout: `{n}` has size {d.size} '
                   'in C") }')
        out.append(f'    comptime if {n}.align != {d.align} {{ @compile_error("bindgen layout: `{n}` has alignment '
                   f'{d.align} in C") }}')
        if not d.is_union:
            for j in range(len(d.fields)):
                f = d.fields[j]
                out.append(f'    comptime if {n}.fields[{j}].offset != {f.offset} {{ @compile_error("bindgen layout: '
                           f'`{n}.{f.name}` has offset {f.offset} in C") }}')
        out.append("}")
        out.append("")
        return out

    def enum(self, d: W.Decl) -> list[str]:
        out = self.note_lines(d.note)
        if d.status == "opaque":
            out.append(f"/// C `{self.c_spelling(d)}`: {d.problem} in C, so opaque here -- use it only behind "
                       "pointers (its size means nothing).")
            out.append(f"{self.vis} const {d.name} = @repr(c) struct {{}}")
            out.append("")
            return out
        ty = d.enum_int
        if not d.anonymous:
            out.append(f"/// C `{self.c_spelling(d)}`: an integer type and its enumerators (never a Charmi `enum`: "
                       "C may hold any value).")
            out.append(f"{self.vis} const {d.name} = {d.enum_int}")
            ty = d.name
        for j in range(len(d.consts)):
            out.append(f"{self.vis} const {d.const_names[j]}: {ty} = {d.consts[j][1]}")
        out.append("")
        return out

    def macro(self, d: W.Decl) -> list[str]:
        out = self.note_lines(d.note)
        out.append(f"/// C `#define {d.c_name}`.")
        if d.value_kind == 1:
            out.append(f"{self.vis} const {d.name} = {d.value}")
        elif d.value_kind == 2:
            out.append(f"{self.vis} const {d.name} = {float_literal(d.value)}")
        else:
            out.append(f"{self.vis} const {d.name}: []u8 = {W.string_literal(d.value)}")
        out.append("")
        return out

    def func(self, d: W.Decl) -> list[str]:
        if d.status != "ok":
            return [f"    // skipped: {self.c_spelling(d)}: {d.problem}"]
        out: list[str] = []
        params: list[str] = []
        for p in d.params:
            if p.note != "":
                out.append("    // " + p.note)
            params.append(f"{p.name}: {self.ty(p.ty)}")
        if d.variadic:
            params.append("...")
        sig = f"    fn {d.name}(" + ", ".join(params) + ")"
        if d.result is not None:
            sig += " " + self.ty(d.result)
        out.append(sig)
        return out


def float_literal(v: object) -> str:
    text = repr(v)
    text = text.replace("e+", "e")
    if "." not in text and "e" not in text:
        text += ".0"
    return text
