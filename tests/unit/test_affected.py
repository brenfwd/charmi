"""tools/affected.py: the path -> stage map of `./ci.sh --affected`."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import affected  # noqa: E402


class MapTests(unittest.TestCase):
    def stages(self, *paths: str) -> list[str]:
        return affected.affected(list(paths))

    def test_rules_name_known_stages(self) -> None:
        for globs, stages, why in affected.RULES:
            self.assertTrue(globs and why)
            for s in stages:
                self.assertIn(s, affected.ALL, f"{globs}: unknown stage {s}")

    def test_stages_are_ci_sh_stages(self) -> None:
        # every stage ci.sh's full tier starts (`start NAME LABEL ...`) is in the map, and no other
        with open(os.path.join(ROOT, "ci.sh"), encoding="utf-8") as f:
            text = f.read()
        started = set(re.findall(r"^\s*(?:start|maybe_start) ([a-z_]+) \"", text, re.MULTILINE))
        started -= set(affected.EXTRA_STAGES)  # charmc's build; the charmc-only tier's unit tests; GATE_TESTS
        for q in ("corpus", "std", "llvm"):  # the quick tier's names are the full tier's
            self.assertIn(q, started)
        self.assertEqual(started, set(affected.CI_STAGES))

    def test_every_label_maps_to_one_stage(self) -> None:
        # tools/master_ci.sh maps each failing row of ci.sh's table back to its stage (--stage-of) for the bisect's
        # `./ci.sh --only=`: every label names exactly one known stage
        with open(os.path.join(ROOT, "ci.sh"), encoding="utf-8") as f:
            text = f.read()
        pairs = affected.STAGE_LINE.findall(text)
        self.assertGreater(len(pairs), 15)
        seen: dict[str, str] = {}
        for name, label in pairs:
            self.assertIn(name, affected.CI_STAGES + affected.EXTRA_STAGES, label)
            self.assertEqual(seen.setdefault(label, name), name, f"the label {label!r} names two stages")
        self.assertEqual(affected.stage_labels(text)["build cache (--cache-twice)"], "cache_twice")
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "affected.py"), "--stage-of",
                            "game server load"], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "game_server_load")

    def test_unknown_paths_run_everything(self) -> None:
        self.assertEqual(self.stages("somewhere/new.txt"), list(affected.ALL))
        self.assertEqual(self.stages("tests/data/x.bin"), list(affected.ALL))

    def test_machinery_runs_everything(self) -> None:
        for p in ("ci.sh", "bootstrap/verify.sh", "bootstrap/wasm.c", "tests/charmc/wasm_build.py",
                  "bootstrap/charmc.wasm.txt", "third_party/deps.toml", "tools/llvm_static_build.py",
                  "tools/vendored.py", "tools/wasm_seed.py"):
            self.assertEqual(self.stages(p), list(affected.ALL), p)
        for p in ("tools/affected.py", "tools/ci_static.sh", "tools/master_ci.sh", "tests/run_tests.py",
                  "tests/corpus_runner/cli.py", "tests/jobserver.py", "uv.lock", "x"):
            self.assertEqual(self.stages(p), list(affected.CI_STAGES), p)

    def test_bootstrap_only_when_the_compiler_changed(self) -> None:
        # the train's gate (ci.sh --bootstrap --affected) skips the bootstrap for tooling, std, tests and docs
        for p in ("tools/coord/gate.sh", "tools/lint.py", "std/fs.charmi", "tests/run/x.charmi", "docs/spec/03-type-system.md",
                  "tests/unit/test_x.py", "editors/vscode/package.json"):
            self.assertNotIn("bootstrap", self.stages(p), p)
        for p in ("charmc/src/sema/expr.charmi", "bootstrap/charmc.wasm.txt", "third_party/deps.toml"):
            self.assertIn("bootstrap", self.stages(p), p)

    def test_xcli_package_runs_the_unit_stage_only(self) -> None:
        for p in ("tools/xcli/__main__.py", "tools/xcli/nav.py", "tools/xcli/build.py"):
            self.assertEqual(self.stages(p), ["corpus"], p)
        self.assertEqual(self.stages("x"), list(affected.CI_STAGES))
        self.assertEqual(self.stages("tools/coord/gate.sh"), list(affected.CI_STAGES))
        self.assertEqual(self.stages(".agents/skills/charmi-nav/SKILL.md"), [])

    def test_compiler_and_std_run_everything(self) -> None:
        for p in ("charmc/src/sema/expr.charmi", "charmc/src/build/driver.charmi", "charmc/charmi.toml"):
            self.assertEqual(self.stages(p), list(affected.CI_STAGES) + ["bootstrap"], p)
        for p in ("std/collections.charmi", "std/llvm/ir.charmi"):
            self.assertEqual(self.stages(p), list(affected.CI_STAGES), p)

    def test_docs(self) -> None:
        self.assertEqual(
            self.stages(
                "docs/decisions.md",
                "docs/checklists/x.md",
                "CLAUDE.md",
                "AGENTS.md",
                "README.md",
                ".agents/skills/charmi-coordinator/SKILL.md",
            ),
            [],
        )
        self.assertEqual(self.stages("docs/spec/03-type-system.md"), ["corpus", "vscode", "performance"])
        self.assertEqual(self.stages("docs/bootstrap.md"), ["corpus"])
        self.assertIn("game_server", self.stages("docs/minecraft-protocol.md"))

    def test_tooling(self) -> None:
        self.assertEqual(self.stages("editors/vscode/src/extension.ts"), ["vscode"])
        self.assertEqual(self.stages("tests/lsp/test_hover.py"), ["lsp"])
        got = self.stages("charmc/src/lsp/server.charmi")
        self.assertEqual(got, ["fmt", "lsp", "vscode", "charmc", "bootstrap"])
        self.assertNotIn("corpus", got)

    def test_examples(self) -> None:
        got = self.stages("examples/minecraft/src/main.charmi")
        for s in ("examples", "game_server", "game_server_load", "static", "lsp"):
            self.assertIn(s, got)
        self.assertNotIn("cross", got)
        self.assertNotIn("bootstrap", got)
        self.assertIn("corpus", self.stages("examples/12_closures.charmi"))

    def test_corpus_files(self) -> None:
        got = self.stages("tests/run/new_feature.charmi")
        for s in ("corpus", "cross", "static", "charmc", "lsp", "fmt"):
            self.assertIn(s, got)
        self.assertNotIn("bootstrap", got)
        self.assertNotIn("examples", got)

    def test_bootstrap_full_only_by_its_inputs(self) -> None:
        self.assertNotIn("bootstrap_full", self.stages("charmc/src/sema/expr.charmi", "std/fs.charmi"))
        self.assertIn("bootstrap_full", self.stages("tests/known_failures.txt"))

    def test_first_match_wins(self) -> None:
        # the specific tests/unit rules come before the general ones
        self.assertIn("cross", self.stages("tests/unit/test_cross.py"))
        self.assertNotIn("cross", self.stages("tests/unit/test_std.py"))
        self.assertIn("cross", self.stages("tests/unit/charmc_diag.py"))

    def test_gate_choice(self) -> None:
        self.assertEqual(affected.needs_full(["charmc/src/sema/expr.charmi", "std/fs.charmi", "tests/run/x.charmi",
                                              "docs/a.md", "examples/minecraft/src/main.charmi"]), [])
        for p in ("ci.sh", "tools/affected.py", "bootstrap/verify.sh", "bootstrap/charmc.wasm.txt", "tests/run_tests.py",
                  "tests/corpus_runner/cli.py",
                  "charmc/src/build/driver.charmi", "charmc/src/backend/llvm.charmi", "charmc/src/sema/ct/eval.charmi"):
            self.assertEqual(affected.needs_full([p]), [p])
        # developer tooling with its own unit tests does not force the full gate; the gate's own scripts do
        self.assertEqual(affected.needs_full(["tools/xcli/nav.py", "tools/coord/queue_runner.py", "tools/lint.py",
                                              "tools/coord/merge_queue.py"]), [])
        self.assertEqual(affected.needs_full(["tools/coord/gate.sh", "tools/preflight.py"]),
                         ["tools/coord/gate.sh", "tools/preflight.py"])
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "affected.py"), "--gate", "std/a.charmi",
                            "charmc/src/backend/staticlink.charmi"], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "full")
        self.assertIn("charmc/src/backend/staticlink.charmi", r.stderr)
        # --cache-mode selects smoke unless build-cache / driver / harness files changed
        r_smoke = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "affected.py"), "--cache-mode",
                                  "charmc/src/sema/expr.charmi", "std/fs.charmi"],
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(r_smoke.stdout.strip(), "smoke")
        r_full = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "affected.py"), "--cache-mode",
                                 "charmc/src/build/buildcache.charmi"], capture_output=True, text=True, timeout=60)
        self.assertEqual(r_full.stdout.strip(), "full")

    def loop(self, *args: str) -> str:
        # ci.sh's option loop, cut out and run alone (as tests/unit/test_bootstrap.py's CiOptionLoopTests)
        with open(os.path.join(ROOT, "ci.sh"), encoding="utf-8") as f:
            text = f.read()
        start = text.index('quick=""; charmc_only=""')
        end = text.index("\ndone\n", start) + len("\ndone\n")
        script = text[start:end] + 'echo "a=$affected base=$affected_base rest=$*"\n'
        p = subprocess.run(["sh", "-c", script, "ci.sh", *args], capture_output=True, text=True, timeout=30, cwd=ROOT)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def test_ci_sh_affected_option(self) -> None:
        self.assertEqual(self.loop("--affected", "-k", "run/"), "a=1 base= rest=-k run/")
        self.assertEqual(self.loop("-v", "--affected", "HEAD", "-k", "x"), "a=1 base=HEAD rest=-v -k x")
        self.assertEqual(self.loop("--affected=abc123", "--bootstrap"), "a=1 base=abc123 rest=")
        self.assertEqual(self.loop("--affected", "not-a-commit-xyz"), "a=1 base= rest=not-a-commit-xyz")
        self.assertEqual(self.loop("-k", "x"), "a= base= rest=-k x")
        self.assertEqual(self.loop("--smoke", "--affected"), "a=1 base= rest=")
        self.assertEqual(self.loop("--sample=abc", "-k", "x"), "a= base= rest=-k x")

    def test_cli_paths(self) -> None:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "affected.py"), "docs/x.md", "editors/a"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "vscode")


class CorpusTestsTest(unittest.TestCase):
    """`--corpus-tests`: corpus tests selected by the import closure of the changed std modules."""

    def setUp(self) -> None:
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = self.dir.name
        self.write("std/base.charmi", "pub fn f() {}\n")
        self.write("std/mid.charmi", "pub import std.base\n")
        self.write("std/other.charmi", "pub fn g() {}\n")
        self.write("tests/run/direct.charmi", "import std.base.f\n")
        self.write("tests/run/via_mid.charmi", "import std.mid\n")
        self.write("tests/reject/unrelated.charmi", "import std.other as o\n")
        self.write("tests/run/pkg/charmi.toml", "")
        self.write("tests/run/pkg/main.charmi", "import std.mid\n")

    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def select(self, *paths: str, cap: int = 40) -> list[str]:
        return affected.corpus_tests_affected(list(paths), root=self.root, cap=cap)

    def test_closure_nearest_importers_first(self) -> None:
        got = self.select("std/base.charmi")
        self.assertEqual(got[0], "run/direct.charmi")
        self.assertEqual(sorted(got[1:]), ["run/pkg/", "run/via_mid.charmi"])

    def test_a_leaf_module_selects_only_its_importers(self) -> None:
        self.assertEqual(sorted(self.select("std/mid.charmi")), ["run/pkg/", "run/via_mid.charmi"])
        self.assertEqual(self.select("std/other.charmi"), ["reject/unrelated.charmi"])

    def test_non_std_changes_select_nothing(self) -> None:
        self.assertEqual(self.select("charmc/src/x.charmi", "docs/a.md"), [])

    def test_cap_and_determinism(self) -> None:
        full = self.select("std/base.charmi")
        self.assertEqual(self.select("std/base.charmi", cap=2), full[:2])
        self.assertEqual(self.select("std/base.charmi"), full)

    def test_a_first_party_package_module_selects_the_tests_that_import_it(self) -> None:
        self.write("pkg/web/src/web.charmi", "pub import std.other\n")
        self.write("pkg/web/src/live.charmi", "pub fn l() {}\n")
        self.write("tests/run/uses_web/src/main.charmi", "import web\n")
        self.write("tests/run/uses_web/charmi.toml", "")
        self.write("tests/run/uses_live.charmi", "import web.live\n")
        self.assertEqual(self.select("pkg/web/src/live.charmi"), ["run/uses_live.charmi"])
        self.assertEqual(self.select("pkg/web/src/web.charmi"), ["run/uses_web/"])

    def test_real_tree_is_capped(self) -> None:
        got = affected.corpus_tests_affected(["std/str.charmi"], cap=7)
        self.assertEqual(len(got), 7)


if __name__ == "__main__":
    unittest.main()
