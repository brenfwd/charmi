"""The trap audit (tests/unit/test_trap_audit.py, decisions D-125) of the
run programs, done during the corpus's own compiles.

``TrapAuditTests.test_every_program`` compiles every program of
``tests/run`` and every example at -O0 and audits codegen's IR and the
module after LLVM's -O0 and -O2 pipelines.  For a single-file ``tests/run``
case of the corpus, tests/run_tests.py already runs that very front end and
codegen: its default (-O0) flag set builds the file with no other flags
(``charmi0 build FILE --variants ...``), whose ``Result.ir_text`` is the IR
``unoptimized_ir`` computes (``corpus_audits`` says which programs; their
`// c-source:` objects only join the link).  ``tests/run_tests.py
--trap-audit`` (./ci.sh's full tier, whose unit stage then sets
``CHARMI_TRAP_AUDIT=corpus``: ``test_every_program`` audits only the other
programs) has ``install`` wrap ``driver.compile_variant`` in the compile
process (tests/corpus_hooks.py): after the -O0 set's back end it audits that IR exactly as
``audit_program`` does (the same functions, loaded from
tests/unit/test_trap_audit.py) and writes::

    {"label": LABEL, "problems": [...]}

``judge`` reads it back.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RUN_DIR = os.path.join(ROOT, "tests", "run")
BINDGEN_DIRECTIVE = re.compile(r"^\s*//\s*c-bindgen\s*:", re.MULTILINE)


def corpus_audits(entry: str | None) -> bool:
    """Whether the corpus's compile of the run program ``entry`` (None: a
    package) is audited (``--trap-audit``): a single file directly in
    tests/run without a `// c-bindgen:` directive (the bindings' search
    path is the only other input ``unoptimized_ir`` and the corpus give
    differently).  The caller also wants it to be a run case of
    ``tests/run_tests.discover``."""
    if entry is None or os.path.dirname(os.path.abspath(entry)) != RUN_DIR:
        return False
    with open(entry, encoding="utf-8") as f:
        return BINDGEN_DIRECTIVE.search(f.read()) is None


_AUDIT = None


def audit_module():
    """tests/unit/test_trap_audit.py, loaded by path (importing the
    ``tests.unit`` package would give the compile process a fresh cache
    directory of its own)."""
    global _AUDIT
    if _AUDIT is None:
        spec = importlib.util.spec_from_file_location("charmi_trap_audit",
                                                      os.path.join(HERE, "unit", "test_trap_audit.py"))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _AUDIT = mod
    return _AUDIT


def audit_ir(ir: str, label: str, directory: str, entry: str) -> list[str]:
    """``audit_program``'s problems, given the IR ``unoptimized_ir`` returns."""
    ta = audit_module()
    problems = ta.audit_ir_text(ir, f"{label} (codegen)")
    if ta.uses_unsafe_hints(directory, entry):
        return problems  # only codegen's own IR is audited (spec 8.3)
    for level in (0, 2):
        mod, text = ta.optimized_ir(ir, level)
        problems.extend(ta.audit_module(mod, text, f"{label} -O{level}"))
    return problems


def install(path: str, entry: str) -> None:
    """In the compile process of the run program ``entry``: audit the IR
    of the first back end at -O0 without -g, and write the record to
    ``path``."""
    from charmi0 import driver
    original = driver.compile_variant
    done: list[bool] = []

    def compile_variant(front, v):
        res, diags = original(front, v)
        if len(done) == 0 and v.opt_level == 0 and not v.debug and res.ir_text is not None \
                and not diags.has_errors:
            done.append(True)
            label = os.path.relpath(entry, ROOT)
            problems = audit_ir(res.ir_text, label, os.path.dirname(entry), entry)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"label": label, "problems": problems}, f)
            os.replace(tmp, path)
        return res, diags

    driver.compile_variant = compile_variant  # type: ignore[assignment]


def judge(path: str) -> tuple[bool, list[str]]:
    """(audited, problems) of the record at ``path``; not audited when the
    -O0 build produced no IR (the case fails to build, which its own
    result reports)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return False, []
    except (OSError, ValueError) as e:
        return True, [f"cannot read the trap audit's record: {e}"]
    return True, list(data.get("problems", []))


if __name__ == "__main__":
    sys.exit("tests/trap_audit_hook.py is a library (tests/corpus_hooks.py)")
