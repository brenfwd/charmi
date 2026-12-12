"""The compiler core imports nothing from the outer layers.

Core: charmc/src/{frontend,sema,checkers,middle,backend,support,diagnostics*,codes.charmi}.
Outer: build, lsp, fmt, tools, code, daemon, cli.  A core module that imports an outer one inverts the layering (it
puts the whole compiler in one import cycle).  EXCEPTIONS lists today's violations by imported module (its first two
path segments), each with the reason it needs a redesign and the core files that import it; the test fails on any
import not listed, and on a listed one that is gone (delete the entry).
"""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORE = ["charmc/src/frontend", "charmc/src/sema", "charmc/src/checkers", "charmc/src/middle", "charmc/src/backend",
        "charmc/src/support", "charmc/src/diagnostics", "charmc/src/diagnostics.charmi", "charmc/src/codes.charmi"]
OUTER = "build|lsp|fmt|tools|code|daemon|cli"
IMPORT = re.compile(r"^\s*(?:pub\s+)?import\s+((?:%s)\b(?:\.\w+)*)" % OUTER)

# imported module -> (why it needs a redesign, core files under charmc/src that import it)
EXCEPTIONS = {
    "build.artifacts": (
        "the artifacts record the comptime reflection reads; belongs in support",
        [
            "sema/ct/eval/allocator.charmi",
            "sema/reflect_body.charmi",
            "sema/reflect_build.charmi",
        ],
    ),
    "build.build_options": (
        "the build options reflected to comptime; belongs in support",
        [
            "sema/reflect_build.charmi",
        ],
    ),
    "build.cheaders": (
        "static linking reads the C header tables of build; they belong in backend or support",
        [
            "backend/staticlink.charmi",
            "backend/staticlink/dirs.charmi",
            "backend/staticlink/elf.charmi",
        ],
    ),
    "build.checkcache": (
        "the checkers' cache lives in build; the cache types belong in checkers",
        [
            "checkers/linearity.charmi",
            "checkers/linearity/threads.charmi",
            "checkers/ranges_fn.charmi",
        ],
    ),
    "build.checkkey": (
        "the checkers' cache key lives in build; it belongs in checkers",
        [
            "checkers/linearity.charmi",
            "checkers/linearity/threads.charmi",
            "checkers/ranges_fn.charmi",
        ],
    ),
    "build.driver": (
        "driver helpers (path_ops, the driver's state) reached from sema and frontend; split the pure helpers into support",
        [
            "backend/debuginfo.charmi",
            "checkers/csyms.charmi",
            "frontend/resolve.charmi",
            "frontend/resolve/import_help.charmi",
            "frontend/resolve/load.charmi",
            "sema/ct/eval.charmi",
            "sema/embed_check.charmi",
            "sema/interfaces.charmi",
            "sema/state.charmi",
            "sema/state_values.charmi",
        ],
    ),
    "build.embed": (
        "embed resolution called from sema (embed_file, embed_dir); redesign as a service passed in",
        [
            "sema/ct_cache.charmi",
            "sema/embed_check.charmi",
            "sema/embed_dir_check.charmi",
            "sema/state.charmi",
        ],
    ),
    "build.embed_dir": (
        "embed_dir expansion called from sema; redesign as a service passed in",
        [
            "sema/embed_dir_check.charmi",
        ],
    ),
    "build.features": (
        "the feature-flag tables sema consults; they belong in support",
        [
            "sema/annotations.charmi",
            "sema/calls.charmi",
            "sema/calls_info.charmi",
            "sema/calls_names.charmi",
            "sema/ct/eval/allocator.charmi",
            "sema/methods.charmi",
            "sema/methods_special.charmi",
            "sema/reflect_body.charmi",
            "sema/reflect_build.charmi",
            "sema/structlit.charmi",
            "sema/unit_symbols.charmi",
            "sema/variants.charmi",
            "sema/variants_dot.charmi",
            "sema/visibility.charmi",
        ],
    ),
    "build.inputs": (
        "the build-inputs record (files a compile read) is filled by frontend/sema; move the record to support",
        [
            "checkers/csyms.charmi",
            "frontend/resolve.charmi",
            "frontend/resolve/import_help.charmi",
            "frontend/resolve/imports.charmi",
            "frontend/resolve/lint.charmi",
            "frontend/resolve/load.charmi",
            "frontend/resolve/module_dump.charmi",
            "sema/ct_cache.charmi",
            "sema/embed_check.charmi",
            "sema/embed_dir_check.charmi",
        ],
    ),
    "build.mvs": (
        "diagnostics render names a version-selection type; move the type to support",
        [
            "diagnostics/render.charmi",
        ],
    ),
    "build.project": (
        "the project model and search path are read by the resolver and sema; the model belongs in support",
        [
            "frontend/resolve.charmi",
            "frontend/resolve/import_help.charmi",
            "frontend/resolve/imports.charmi",
            "frontend/resolve/lint.charmi",
            "frontend/resolve/load.charmi",
            "frontend/resolve/module_dump.charmi",
            "frontend/resolve/prelude.charmi",
            "sema/embed_check.charmi",
            "sema/items.charmi",
            "sema/reflect_body.charmi",
            "sema/reflect_build.charmi",
            "sema/reflect_runtime.charmi",
            "sema/run.charmi",
            "sema/state.charmi",
            "sema/state_say.charmi",
            "sema/std_index.charmi",
            "sema/std_types.charmi",
            "sema/tests.charmi",
        ],
    ),
    "build.stdvfs": (
        "the embedded std file system sema indexes; belongs in support",
        [
            "sema/std_index.charmi",
        ],
    ),
    "build.targets": (
        "the target triple tables (arch, os, ABI facts) belong in support; sema and codegen read them",
        [
            "backend/codegen.charmi",
            "backend/codegen/decls.charmi",
            "backend/codegen/fibers.charmi",
            "backend/codegen/rstart.charmi",
            "backend/codegen/startup.charmi",
            "backend/codegen/valgrind.charmi",
            "backend/llvm.charmi",
            "checkers/seal.charmi",
            "sema/calls.charmi",
            "sema/calls_info.charmi",
            "sema/ct_for.charmi",
            "sema/ct_for_features.charmi",
            "sema/declare_fns.charmi",
            "sema/reflect_body.charmi",
            "sema/reflect_build.charmi",
            "sema/reflect_runtime.charmi",
            "sema/run.charmi",
            "sema/state.charmi",
            "sema/templates.charmi",
        ],
    ),
    "build.vendored_embed": (
        "static linking reads the embedded vendored archives; the embed table belongs in support",
        [
            "backend/staticlink.charmi",
            "backend/staticlink/dirs.charmi",
            "backend/staticlink/elf.charmi",
        ],
    ),
    "lsp.fix_web_moves": (
        "a rename table the resolver and sema consult for their help text; move it to support",
        [
            "frontend/resolve/import_help.charmi",
            "frontend/resolve/imports.charmi",
            "sema/untaken.charmi",
            "sema/visibility.charmi",
        ],
    ),
    "tools.doctest": (
        "the resolver loads doctest blocks; the doctest extractor belongs in frontend",
        [
            "frontend/resolve/load.charmi",
        ],
    ),
}


def core_files():
    out = subprocess.run(["git", "ls-files", "--", *CORE], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [f for f in out.split() if f.endswith(".charmi")]


def violations():
    found = set()
    for f in core_files():
        for line in (ROOT / f).read_text(encoding="utf-8").split("\n"):
            m = IMPORT.match(line)
            if m:
                found.add((f[len("charmc/src/"):], ".".join(m.group(1).split(".")[:2])))
    return found


class Layering(unittest.TestCase):
    def test_core_imports_no_outer_layer(self):
        allowed = {(f, mod) for mod, (_, files) in EXCEPTIONS.items() for f in files}
        new = sorted(violations() - allowed)
        self.assertEqual(new, [], "the compiler core must not import build, lsp, fmt, tools, code, daemon or cli; "
                         "move the shared piece into support, or add an EXCEPTIONS entry with the reason")

    def test_exceptions_are_current(self):
        allowed = {(f, mod) for mod, (_, files) in EXCEPTIONS.items() for f in files}
        self.assertEqual(sorted(allowed - violations()), [], "these EXCEPTIONS entries no longer apply: delete them")


if __name__ == "__main__":
    unittest.main()
