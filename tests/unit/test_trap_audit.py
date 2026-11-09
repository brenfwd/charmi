"""The trap audit (spec 5, 8.3; Phase 3 item 8; decisions D-125).

Safe Charmi code cannot panic or trap, so the LLVM IR charmi0 emits must not
either: no call to (or declaration of) ``llvm.trap``, ``llvm.debugtrap`` or
``llvm.ubsantrap``, and every ``unreachable`` instruction is either directly
after a call to a never-returning function (a ``noreturn`` callee or call
site: what codegen emits after a call returning ``never``, D-029) or in a
block no branch reaches (provably dead).  Anything else would let LLVM turn
a reachable path into undefined behaviour.

``test_every_program`` compiles every program of ``tests/run`` (single
files with an ``// expect-`` directive, and package directories) and every
example (``examples/*.charmi``, ``examples/packages/*``), then audits the
IR codegen produced and the module after LLVM's ``-O0`` and ``-O2``
pipelines (codegen's IR does not depend on the level; only ``-Os`` and
``-g`` change it).  Phase 5a (decisions D-217) adds the test executables:
every ``tests/test`` program that compiles (single files and packages) and
the ``charmi0 test std`` program, built in test mode (the generated runner
``charmi:test_main`` and its start-up included).  ``AuditRuleTests``
checks the audit itself on hand-written IR.

./ci.sh's full tier audits the single-file run programs during its corpus
stage's own compiles (tests/run_tests.py ``--trap-audit``,
tests/trap_audit_hook.py) and sets ``CHARMI_TRAP_AUDIT=corpus`` for its unit
stage: ``test_every_program`` then audits only the other programs.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import compiler

import llvmlite.binding as llvm

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tests.procs import corpus_wide, each_result  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TRAP_NAMES = ("llvm.trap", "llvm.debugtrap", "llvm.ubsantrap")
TERMINATORS = ("br", "switch", "indirectbr", "invoke", "callbr", "catchswitch", "cleanupret", "catchret")
ATTR_GROUP = re.compile(r"^attributes #(\d+) = \{(.*)\}\s*$", re.MULTILINE)
CALL_GROUPS = re.compile(r"#(\d+)")


def noreturn_groups(text: str) -> set[str]:
    """The attribute group numbers (``attributes #N = { ... }``) that hold
    ``noreturn``."""
    out: set[str] = set()
    for m in ATTR_GROUP.finditer(text):
        if re.search(r"\bnoreturn\b", m.group(2)):
            out.add(m.group(1))
    return out


def is_noreturn_call(ins, groups: set[str], noreturn_fns: set[str]) -> bool:
    """``ins`` is a call that never returns: its callee is a function
    declared ``noreturn``, or the call site has ``noreturn``."""
    if ins.opcode != "call":
        return False
    ops = list(ins.operands)
    if len(ops) > 0:
        callee = ops[len(ops) - 1]
        if callee.value_kind == llvm.ValueKind.function and callee.name in noreturn_fns:
            return True
    text = str(ins)
    if re.search(r"\bnoreturn\b", text):
        return True
    # Call-site attribute groups follow the argument list: `call void @f() #3`.
    tail = text[text.rfind(")"):]
    for g in CALL_GROUPS.findall(tail):
        if g in groups:
            return True
    return False


SWITCH = re.compile(r"\s*switch i\d+ \S+, label (%\S+) \[(.*)\]\s*$", re.S)
CASE = re.compile(r"i\d+ (-?\d+), label (%\S+)")
MASKED = re.compile(r"= and i\d+ \S+, (\d+)\s*$")
UMIN = re.compile(r"= (?:tail )?call i\d+ @llvm\.umin\.i\d+\(i\d+ (?:noundef )?\S+, i\d+ (?:noundef )?(\d+)\)")
PHI = re.compile(r"^\s*(%\S+) = phi i\d+ (.*)$")
INCOMING = re.compile(r"\[ (%[^,\s]+|-?\d+), ")
DEF = re.compile(r"^\s*(%\S+) = ")


def value_bound(text: str, defs: dict[str, str], seen: set[str]) -> int | None:
    """The largest value an unsigned switch condition can have, when its
    definition (``text``) shows one: ``and X, M`` and ``llvm.umin(X, M)``
    give M; a ``phi`` gives the largest bound of its incoming values (each
    a constant or a value with a bound; phase 6f, D-374)."""
    m = MASKED.search(text)
    if m is not None:
        return int(m.group(1))
    m = UMIN.search(text)
    if m is not None:
        return int(m.group(1))
    m = PHI.match(text)
    if m is None or m.group(1) in seen:
        return None
    seen.add(m.group(1))
    best = -1
    for v in INCOMING.findall(m.group(2)):
        if not v.startswith("%"):
            k = int(v)
            if k < 0:
                return None
            best = max(best, k)
            continue
        d = defs.get(v)
        if d is None:
            return None
        sub = value_bound(d, defs, seen)
        if sub is None:
            return None
        best = max(best, sub)
    return best if best >= 0 else None


def covered_switch_default(blocks, b) -> bool:
    """True when block ``b`` is only ``unreachable`` and every branch to it
    is the default of a ``switch`` on ``and X, M`` whose cases are exactly
    0..M: LLVM's covered switch (SimplifyCFG's ``default.unreachable``),
    provably dead, since the masked value has no other value (phase 6e,
    decisions D-366).  Phase 6f (D-374): also a condition bounded by
    ``llvm.umin(X, M)``, or a ``phi`` of such values (an enum tag LLVM
    clamped to its last variant)."""
    if len(list(b.instructions)) != 1:
        return False
    defs: dict[str, str] = {}
    for blk in blocks:
        for ins in blk.instructions:
            t = str(ins)
            dm = DEF.match(t)
            if dm is not None:
                defs[dm.group(1)] = t
    names = ("%" + b.name, '%"' + b.name + '"')
    found = False
    for blk in blocks:
        for ins in blk.instructions:
            if ins.opcode not in TERMINATORS:
                continue
            text = str(ins)
            if not any(re.search(re.escape(n) + r"(?![\w.\-\"])", text) for n in names):
                continue
            m = SWITCH.match(text) if ins.opcode == "switch" else None
            if m is None or m.group(1) not in names:
                return False
            values = set()
            for v, dest in CASE.findall(m.group(2)):
                if dest in names:
                    return False
                values.add(int(v))
            ops = list(ins.operands)
            bound = value_bound(str(ops[0]), defs, set()) if len(ops) > 0 else None
            if bound is None:
                return False
            if values != set(range(bound + 1)):
                return False
            found = True
    return found


def audit_module(mod, text: str, where: str) -> list[str]:
    """The trap-audit problems of the parsed module ``mod`` (``text`` is
    its IR text, for attribute groups)."""
    problems: list[str] = []
    groups = noreturn_groups(text)
    noreturn_fns: set[str] = set()
    for fn in mod.functions:
        if fn.name in TRAP_NAMES:
            problems.append(f"{where}: declares or calls `@{fn.name}`")
        attrs = b" ".join(fn.attributes).decode("utf-8", "replace")
        if re.search(r"\bnoreturn\b", attrs):
            noreturn_fns.add(fn.name)
    for fn in mod.functions:
        if fn.is_declaration:
            continue
        blocks = list(fn.blocks)
        targets = []
        for b in blocks:
            for ins in b.instructions:
                if ins.opcode in TERMINATORS:
                    for o in ins.operands:
                        if o.value_kind == llvm.ValueKind.basic_block:
                            targets.append(o)
        bi = 0
        while bi < len(blocks):
            b = blocks[bi]
            prev = None
            for ins in b.instructions:
                if ins.opcode == "call":
                    ops = list(ins.operands)
                    if len(ops) > 0 and ops[len(ops) - 1].name in TRAP_NAMES:
                        problems.append(f"{where}: `@{fn.name}` calls `@{ops[len(ops) - 1].name}`")
                if ins.opcode == "unreachable" and HINT_TAG in str(ins):
                    pass  # `std.hint.unreachable()`: what `unsafe` code promised (phase 5.3, D-326)
                elif ins.opcode == "unreachable":
                    dead = bi > 0 and not any(t == b for t in targets)
                    if not dead and prev is None and covered_switch_default(blocks, b):
                        dead = True
                    if not dead and (prev is None or not is_noreturn_call(prev, groups, noreturn_fns)):
                        after = "at the start of its block" if prev is None else f"after `{str(prev).strip()}`"
                        problems.append(f"{where}: `@{fn.name}` has a reachable `unreachable` {after}")
                prev = ins
            bi += 1
    return problems


# The metadata codegen tags `std.hint.unreachable()`'s `unreachable` with
# (phase 5.3, decisions D-326).
HINT_TAG = "!charmi.hint"


def uses_unsafe_hints(directory: str, entry: str | None) -> bool:
    """The program calls `std.hint.assume` / `std.hint.unreachable`, whose
    promises LLVM may turn into `unreachable` anywhere: the optimized audit
    skips it (spec 8.3; std and the corpus use neither)."""
    paths: list[str] = []
    if entry is not None:
        paths.append(entry)
    else:
        for dirpath, _dirs, files in os.walk(directory):
            for name in files:
                if name.endswith(".charmi"):
                    paths.append(os.path.join(dirpath, name))
    for p in paths:
        with open(p, encoding="utf-8") as f:
            text = f.read()
        if "hint.assume" in text or "hint.unreachable" in text:
            return True
    return False


def audit_ir_text(text: str, where: str) -> list[str]:
    mod = llvm.parse_assembly(text)
    return audit_module(mod, str(mod), where)  # LLVM renumbers attribute groups


def has_directive(path: str) -> bool:
    with open(path, encoding="utf-8") as f:
        return "// expect-" in f.read()


def run_programs() -> list[tuple[str, str, str | None]]:
    """(label, directory to build in, entry file or None for a package) of
    every program the run tests and the examples build."""
    out: list[tuple[str, str, str | None]] = []
    run_dir = os.path.join(ROOT, "tests", "run")
    for dirpath, dirnames, filenames in os.walk(run_dir):
        dirnames.sort()
        if "charmi.toml" in filenames:
            out.append((os.path.relpath(dirpath, ROOT), dirpath, None))
            dirnames[:] = []
            continue
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            if name.endswith(".charmi") and has_directive(path):
                out.append((os.path.relpath(path, ROOT), dirpath, path))
    ex = os.path.join(ROOT, "examples")
    for name in sorted(os.listdir(ex)):
        if name.endswith(".charmi"):
            out.append((os.path.join("examples", name), ex, os.path.join(ex, name)))
    pk = os.path.join(ex, "packages")
    for name in sorted(os.listdir(pk)):
        d = os.path.join(pk, name)
        if os.path.isfile(os.path.join(d, "charmi.toml")):
            out.append((os.path.join("examples", "packages", name), d, None))
    return out


BINDGEN_DIRECTIVE = re.compile(r"^\s*//\s*c-bindgen\s*:(.*)$", re.MULTILINE)


def bindgen_root(entry: str | None, tmp: str) -> tuple[list[str], str]:
    """Phase 6b (D-341): the bindings of a file's `// c-bindgen:` lines,
    generated below ``tmp`` as tests/run_tests.py does -- the search paths
    to add, and bindgen's output if it failed."""
    if entry is None:
        return [], ""
    with open(entry, encoding="utf-8") as f:
        text = f.read()
    found = BINDGEN_DIRECTIVE.findall(text)
    if len(found) == 0:
        return [], ""
    base = os.path.dirname(entry)
    for rest in found:
        args = rest.split()
        if not os.path.isabs(args[0]):
            args[0] = os.path.join(base, args[0])
        for k in range(len(args) - 1):
            if args[k] == "-o":
                args[k + 1] = os.path.join(tmp, args[k + 1])
                os.makedirs(os.path.dirname(args[k + 1]), exist_ok=True)
        p = subprocess.run([*compiler.command(), "bindgen"] + args, cwd=ROOT, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, timeout=120)
        if p.returncode != 0:
            return [], p.stdout
    return [tmp], ""


def needs_skipped_bindgen(entry: str | None) -> bool:
    """A `// c-bindgen:` program under CHARMI_SKIP_BINDGEN=1 (D-341)."""
    if entry is None or os.environ.get("CHARMI_SKIP_BINDGEN", "") != "1":
        return False
    with open(entry, encoding="utf-8") as f:
        return BINDGEN_DIRECTIVE.search(f.read()) is not None


class AuditArgs:
    """The command-line fields ``testrun.package_target`` reads."""

    def __init__(self) -> None:
        self.search_paths: list[str] = []
        self.stdlib: str | None = None


class AuditRuleTests(unittest.TestCase):
    """The audit's rules on hand-written IR."""

    BASE = """
declare void @exit(i32) noreturn nounwind
declare void @puts(ptr) nounwind
"""

    def test_unreachable_after_a_noreturn_call_or_in_a_dead_block_is_allowed(self):
        ir = self.BASE + """
define i32 @f(i1 %c) nounwind {
entry:
  br i1 %c, label %a, label %b
a:
  call void @exit(i32 1)
  unreachable
b:
  ret i32 0
dead:
  unreachable
}
"""
        self.assertEqual(audit_ir_text(ir, "t"), [])

    def test_noreturn_call_site_attribute_counts(self):
        ir = self.BASE + """
define void @g(ptr %p) nounwind {
entry:
  call void %p() #0
  unreachable
}
attributes #0 = { noreturn }
"""
        self.assertEqual(audit_ir_text(ir, "t"), [])

    def test_reachable_unreachable_is_reported(self):
        ir = self.BASE + """
define i32 @f(i1 %c) nounwind {
entry:
  br i1 %c, label %a, label %b
a:
  call void @puts(ptr null)
  unreachable
b:
  unreachable
}
"""
        problems = audit_ir_text(ir, "t")
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("after `call void @puts(ptr null)`", problems[0])
        self.assertIn("at the start of its block", problems[1])

    def test_covered_switch_default_is_allowed(self):
        """Phase 6e (D-366): LLVM turns an exhaustive test of `x & 3` into a
        switch whose default is `unreachable`; that block is dead.  An
        uncovered switch (a case missing, or no mask) is still reported."""
        ir = self.BASE + """
define i32 @f(i64 %x) nounwind {
entry:
  %k = and i64 %x, 3
  switch i64 %k, label %default.unreachable [
    i64 0, label %a
    i64 1, label %a
    i64 2, label %b
    i64 3, label %b
  ]
a:
  ret i32 0
b:
  ret i32 1
default.unreachable:
  unreachable
}
"""
        self.assertEqual(audit_ir_text(ir, "t"), [])
        missing = ir.replace("    i64 3, label %b\n", "")
        self.assertEqual(len(audit_ir_text(missing, "t")), 1)
        unmasked = ir.replace("%k = and i64 %x, 3", "%k = add i64 %x, 3")
        self.assertEqual(len(audit_ir_text(unmasked, "t")), 1)

    def test_covered_switch_on_clamped_phi_is_allowed(self):
        """Phase 6f (D-374): an enum tag LLVM clamps with `llvm.umin(x, M)`
        on each incoming path, joined by a `phi`, then switches over 0..M.
        A path without the clamp, or a missing case, is still reported."""
        ir = self.BASE + """
declare i8 @llvm.umin.i8(i8, i8)
define i32 @f(i1 %c, i8 %x, i8 %y) nounwind {
entry:
  br i1 %c, label %p, label %q
p:
  %a = call i8 @llvm.umin.i8(i8 %x, i8 2)
  br label %j
q:
  %b = call i8 @llvm.umin.i8(i8 %y, i8 2)
  br label %j
j:
  %k = phi i8 [ %a, %p ], [ %b, %q ]
  switch i8 %k, label %default.unreachable [
    i8 0, label %r0
    i8 1, label %r1
    i8 2, label %r1
  ]
r0:
  ret i32 0
r1:
  ret i32 1
default.unreachable:
  unreachable
}
"""
        self.assertEqual(audit_ir_text(ir, "t"), [])
        missing = ir.replace("    i8 2, label %r1\n", "")
        self.assertEqual(len(audit_ir_text(missing, "t")), 1)
        unclamped = ir.replace("%b = call i8 @llvm.umin.i8(i8 %y, i8 2)", "%b = add i8 %y, 1")
        self.assertEqual(len(audit_ir_text(unclamped, "t")), 1)

    def test_traps_are_reported(self):
        for name in TRAP_NAMES:
            arg = "i8 0" if name == "llvm.ubsantrap" else ""
            decl_arg = "i8" if name == "llvm.ubsantrap" else ""
            ir = f"""
declare void @{name}({decl_arg}) cold noreturn nounwind
define void @f() nounwind {{
entry:
  call void @{name}({arg})
  unreachable
}}
"""
            problems = audit_ir_text(ir, "t")
            self.assertTrue(any(f"`@{name}`" in p for p in problems), (name, problems))


def corpus_audited() -> set[str]:
    """The entry files of the run programs tests/run_tests.py
    ``--trap-audit`` audits: its single-file run cases that
    ``trap_audit_hook.corpus_audits``."""
    from tests import run_tests as rt
    from tests import trap_audit_hook
    return {c.path for c in rt.discover(rt.TESTS_DIR)
            if c.kind == "run" and not c.multi and trap_audit_hook.corpus_audits(c.path)}


if __name__ == "__main__":
    unittest.main()
