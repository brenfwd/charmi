"""./x test routing (tools/xcli/build.py): bare module names, dotted modules with -k, corpus filters, the dry-run line;
and the argument forms of `./x try`."""

import contextlib
import io
import os
import sys
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import build  # noqa: E402
from xcli import run as xrun  # noqa: E402


def route(*argv: str) -> str:
    """The dry-run lines of `./x test ARGV`, one per runner."""
    return "\n".join(build.test_group_plan(kind, args)[0] for kind, args in build.split_test_targets(list(argv)).items())

NO_CORPUS = "no_corpus_xyzzy"  # a -k pattern no corpus test name contains


class StaleDevCompilerTests(unittest.TestCase):
    """./x test rebuilds a build/dev/charmc older than charmc/src instead of testing the old compiler."""

    def ensure(self, stale, build_exit=0):
        env = {k: v for k, v in os.environ.items() if k not in ("CHARMC", "CHARMI_USE_WASM_HEAD")}
        done = unittest.mock.Mock(returncode=build_exit)
        with unittest.mock.patch.dict(os.environ, env, clear=True), \
                unittest.mock.patch.object(build, "is_executable", side_effect=bool), \
                unittest.mock.patch.object(build, "stale_source", return_value=stale), \
                unittest.mock.patch.object(build.subprocess, "run", return_value=done) as run, \
                contextlib.redirect_stderr(io.StringIO()):
            build.ensure_test_charmc()
            return run, os.environ["CHARMC"]

    def test_a_current_compiler_is_used_as_is(self):
        run, charmc = self.ensure(stale=None)
        run.assert_not_called()
        self.assertTrue(charmc.endswith(os.path.join("build", "dev", "charmc")))

    def test_a_stale_compiler_is_rebuilt_first(self):
        run, _ = self.ensure(stale=os.path.join(ROOT, "charmc", "src", "main.charmi"))
        self.assertTrue(run.call_args.args[0][-1].endswith("devbuild.sh"))

    def test_a_failed_rebuild_stops_the_run(self):
        with self.assertRaises(SystemExit):
            self.ensure(stale=os.path.join(ROOT, "charmc", "src", "main.charmi"), build_exit=1)


class RunnerExitBlockTests(unittest.TestCase):
    def test_a_script_exit_line_prints_the_failing_output_before_it(self):
        rows = ["$ bun test/crosscheck.ts", "✓ a.charmi run successfully.", "a.charmi:7:15: invalid scope on \"µ\"",
                "crosscheck: 2 with problems", 'error: script "test:crosscheck" exited with code 1']
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            covered = xrun.print_block_at(rows, 4, 100, "first failure")
        text = out.getvalue()
        self.assertIn("invalid scope on", text)
        self.assertIn("line 104", text)
        self.assertNotIn("run successfully", text)
        self.assertEqual(covered, range(2, 5))


class FmtRoutingTests(unittest.TestCase):
    def test_charmi_files_and_directories_pass_and_flags_split_off(self):
        self.assertEqual(build.fmt_arguments(["--check", "std", "charmc/src/main.charmi"]),
                         (["--check"], ["std", "charmc/src/main.charmi"]))

    def test_no_paths_means_the_default_trees(self):
        self.assertEqual(build.fmt_arguments(["--check"]), (["--check"], build.FMT_DEFAULT_PATHS))

    def test_any_other_file_is_refused_with_the_path(self):
        with self.assertRaisesRegex(build.FmtPathError, r"^x fmt: not a Charmi file or directory: tools/x\.py \(Python is checked by ruff"):
            build.fmt_arguments(["std", "tools/x.py"])

    def test_fmt_rebuilds_a_stale_dev_compiler_first(self):
        dev = os.path.join(ROOT, "build", "dev", "charmc")
        env = {k: v for k, v in os.environ.items() if k != "CHARMC"}
        with unittest.mock.patch.dict(os.environ, env, clear=True), \
                unittest.mock.patch.object(build, "find_fast_charmc", return_value=dev), \
                unittest.mock.patch.object(build, "stale_source", return_value=os.path.join(ROOT, "charmc", "src", "main.charmi")), \
                unittest.mock.patch.object(build, "rebuild_stale_dev") as rebuild, \
                unittest.mock.patch.object(build, "exec_or_report", return_value=0) as run:
            build.cmd_fmt(["tests/fmt"])
        rebuild.assert_called_once()
        self.assertEqual(run.call_args[0][0][:2], [dev, "fmt"])

    def test_cmd_fmt_exits_2_without_running_the_compiler(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(build.cmd_fmt(["--check", "README.md"]), 2)
        self.assertIn("not a Charmi file or directory: README.md", err.getvalue())


class TestRoutingTests(unittest.TestCase):
    def test_bare_names_resolve_to_their_package(self):
        self.assertEqual(route("test_xcli_nav", "test_remote_cache"),
                         "unittest tests.unit.test_xcli_nav tests.charmc.test_remote_cache")
        self.assertEqual(route("test_remote_cache.py", "-v"), "unittest tests.charmc.test_remote_cache -v")

    def test_dotted_module_with_k_stays_with_unittest_and_quotes_the_value(self):
        self.assertEqual(route("tests.unit.test_x", "-k", "it's"), "unittest tests.unit.test_x -k 'it'\\''s'")
        self.assertEqual(route("tests/unit/test_x.py", "-v", "-k", "a b"), "unittest tests.unit.test_x -v -k 'a b'")

    def test_corpus_filters_go_to_run_tests(self):
        self.assertEqual(route("-k", "foo"), "run_tests -k foo")
        self.assertEqual(route("tests.unit.test_x", "tests/run/hello.charmi"),
                         "unittest tests.unit.test_x\nrun_tests -k run/hello.charmi")
        self.assertEqual(route("-j", "4", "abi_spilled"), "run_tests -j 4 -k abi_spilled")

    def test_a_dotted_test_name_that_is_no_module_is_an_error(self):
        with self.assertRaisesRegex(build.TestModuleError, "not a unittest module: test_a.b"):
            route("test_a.b")

    def test_several_values_after_one_k_are_all_filters(self):
        self.assertEqual(route("-k", "reject/a", "reject/b"), "run_tests -k reject/a -k reject/b")

    def test_k_values_stop_at_flags_and_test_modules(self):
        self.assertEqual(route("-k", "abi_spilled", "-v", "tests.unit.test_x"),
                         "unittest -v tests.unit.test_x\nrun_tests -k abi_spilled")

    def test_a_k_value_that_looks_like_a_module_is_still_a_filter(self):
        self.assertEqual(route("-k", "tests.foo"), "run_tests -k tests.foo")

    def test_a_k_pattern_goes_to_each_runner_it_selects_tests_of(self):
        # a test method of the named module: unittest; a corpus test's name: the corpus; neither: unittest, as a
        # module is named (it may generate its tests at load time)
        self.assertEqual(route("tests.unit.test_xcli_build", "-k", "dotted_test_name", "-k", "abi_spilled",
                               "-k", NO_CORPUS, "-k", "*Routing*dotted*"),
                         f"unittest tests.unit.test_xcli_build -k 'dotted_test_name' -k '{NO_CORPUS}' -k '*Routing*dotted*'\n"
                         "run_tests -k abi_spilled")
        self.assertEqual(route("tests.unit.test_xcli_build", "-k", "corpus_filters"),
                         "unittest tests.unit.test_xcli_build -k 'corpus_filters'")

    def test_bare_corpus_names_become_repeatable_k_filters(self):
        self.assertEqual(route("abi_spilled_aggregate_args"), "run_tests -k abi_spilled_aggregate_args")
        self.assertEqual(route("--variants", "-O0", "abi_spilled", "alias_before_struct"),
                         "run_tests --variants -O0 -k abi_spilled -k alias_before_struct")

    def test_modules_and_corpus_names_split_into_groups(self):
        self.assertEqual(build.split_test_targets(["test_xcli_nav", "abi_spilled"]),
                         {"unittest": ["test_xcli_nav"], "corpus": ["-k", "abi_spilled"]})

    def test_corpus_targets_that_match_no_test_are_named(self):
        groups = build.split_test_targets([NO_CORPUS, "-k", "abi_spilled", "-k", "-k"])
        self.assertEqual(build.unmatched_targets(groups), [f"-k {NO_CORPUS}", "-k -k"])

    def test_an_unknown_std_module_is_unmatched_not_a_probe_crash(self):
        # train 14: a lane's --tests named std.diagnostics (no such module); the probe raised, so every target ran
        # and `x test` refused the whole spot-check command.
        groups = build.split_test_targets(["std.diagnostics", "std.sync"])
        self.assertEqual(build.unmatched_targets(groups), ["std.diagnostics"])

    def test_a_missing_or_ambiguous_bare_name_exits_2(self):
        with self.assertRaisesRegex(build.TestModuleError, "no module tests/.*/test_no_such_module_anywhere.py"):
            build.unittest_arguments(["test_no_such_module_anywhere"])

    def test_resolve_names_none_or_several(self):
        with self.assertRaises(build.TestModuleError):
            build.resolve_test_module("test_no_such_module_anywhere")
        self.assertEqual(build.resolve_test_module("test_xcli_build"), "tests.unit.test_xcli_build")


class DottedTargetResolutionTests(unittest.TestCase):
    """Names CLAUDE.md tells agents to pass resolve to the tests they select (queue spot checks logged them as unmatched)."""

    def resolve(self, *argv):
        groups = build.split_test_targets(list(argv))
        return groups, build.unmatched_targets(groups)

    def test_charmc_dotted_modules_are_charmc_files_with_or_without_k(self):
        for argv in (["tools.debpkg"], ["-k", "tools.debpkg"]):
            groups, unmatched = self.resolve(*argv)
            self.assertEqual(groups, {"charmc": ["charmc/src/tools/debpkg.charmi"]})
            self.assertEqual(unmatched, [])
        groups, unmatched = self.resolve("-k", "tools.mancmd", "tools.minisign", "tools.packagecmd")
        self.assertEqual(groups["charmc"], [f"charmc/src/tools/{n}.charmi" for n in ("mancmd", "minisign", "packagecmd")])
        self.assertEqual(unmatched, [])

    def test_a_std_facade_runs_the_tests_of_its_directory(self):
        for name in ("std.db.sqlite", "std.db.migrate"):
            groups, unmatched = self.resolve(name)
            self.assertEqual(unmatched, [], name)
            files = build.std_module_files([name])
            self.assertTrue(all(f.startswith(name.replace(".", "/") + "/") for f in files), files)
            self.assertTrue(files and all(build.has_in_file_tests(f) for f in files))

    def test_a_std_module_without_tests_or_directory_stays_unmatched(self):
        _, unmatched = self.resolve("std.time.civil", "std.time.error")
        self.assertEqual(unmatched, ["std.time.civil", "std.time.error"])

    def test_unknown_dotted_names_are_still_unmatched(self):
        _, unmatched = self.resolve("tools.nope_not_here")
        self.assertEqual(unmatched, ["-k tools.nope_not_here"])


class CharmcModuleTestsTests(unittest.TestCase):
    def test_charmc_source_files_run_their_in_file_tests_with_the_llvm_words(self):
        self.assertTrue(build.is_charmc_module_tests(["charmc/src/frontend/lexer.charmi", "charmc/src/frontend/parser.charmi"]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), unittest.mock.patch.dict(os.environ, {"CHARMI_X_DRY_RUN": "1"}):
            self.assertEqual(build.cmd_test(["charmc/src/frontend/lexer.charmi"]), 0)
        self.assertEqual(out.getvalue().strip(), "charmc test charmc/src/frontend/lexer.charmi <llvm link words>")

    def test_other_arguments_keep_their_routing(self):
        for argv in ([], ["std/list.charmi"], ["charmc/src/frontend/lexer.charmi", "-k"], ["test_xcli_build"]):
            self.assertFalse(build.is_charmc_module_tests(argv))


class StdModuleTestsTests(unittest.TestCase):
    def dry_run(self, *argv: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), unittest.mock.patch.dict(os.environ, {"CHARMI_X_DRY_RUN": "1"}):
            self.assertEqual(build.cmd_test(list(argv)), 0)
        return out.getvalue().strip()

    def test_dotted_and_file_forms_run_the_modules_test_blocks_nested_ones_too(self):
        self.assertEqual(self.dry_run("std.os.sigcap", "std/str.charmi"), "charmc test std/os/sigcap.charmi std/str.charmi")

    def test_an_unknown_module_is_one_error_line_with_the_closest_names(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(build.cmd_test(["std.os.sigcapp"]), 2)
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("no std module std.os.sigcapp; closest: std.os.sigcap", lines[0])

    def test_the_compiler_runs_without_a_real_build(self):
        with unittest.mock.patch.object(build, "ensure_test_charmc"), \
                unittest.mock.patch.dict(os.environ, {"CHARMC": "/fake/charmc"}), \
                unittest.mock.patch.object(build, "exec_or_report", return_value=0) as run:
            self.assertEqual(build.cmd_test(["std.str"]), 0)
        run.assert_called_once_with(["/fake/charmc", "test", "std/str.charmi"])

    def test_other_arguments_are_not_std_modules(self):
        for argv in ([], ["std"], ["test_xcli_build"], ["std.str", "-k"], ["charmc/src/frontend/lexer.charmi"]):
            self.assertFalse(build.is_std_module_tests(argv))

    def test_pkg_targets_name_package_test_blocks_by_path_or_module(self):
        self.assertEqual(self.dry_run("pkg/web/src/tailscale.charmi", "pkg.web.tailscale", "pkg/web/", "pkg.web"),
                         "charmc test pkg/web/src/tailscale.charmi pkg/web/src/tailscale.charmi pkg/web pkg/web")
        self.assertEqual(build.target_kind("pkg.web.tailscale"), build.KIND_PKG)
        self.assertEqual(build.target_kind("pkg/web"), build.KIND_PKG)

    def test_unknown_pkg_module_selects_no_test(self):
        groups = build.split_test_targets(["pkg.web.nope", "pkg/web/src/tailscale.charmi"])
        self.assertEqual(build.unmatched_targets(groups), ["pkg.web.nope"])


class MixedTargetsTests(unittest.TestCase):
    """Any mix of target kinds in one `./x test`: grouped by kind, one runner each, one summary."""
    MIX = ["std.crypto.aes_core", "tests.unit.test_xcli_build", "charmc/src/frontend/lexer.charmi", "-k", "abi_spilled"]

    def test_arguments_are_grouped_by_kind_in_order(self):
        self.assertEqual(build.split_test_targets(["std.str", "tests.unit.test_a", "charmc/src/x.charmi",
                                                   "tests.lsp.test_b", "-v", "alias_before_struct", "std/list.charmi"]),
                         {"std": ["std.str", "std/list.charmi"], "unittest": ["tests.unit.test_a", "tests.lsp.test_b", "-v"],
                          "charmc": ["charmc/src/x.charmi"], "corpus": ["-k", "alias_before_struct"]})

    def test_k_goes_to_unittest_with_modules_and_to_the_corpus_without(self):
        # `foo` would match `web_redteam_http_footguns`: the unittest-side pattern must match no corpus name
        self.assertEqual(build.split_test_targets(["tests.unit.test_a", "-k", "unit_only_xyzzy", NO_CORPUS]),
                         {"unittest": ["tests.unit.test_a", "-k", "unit_only_xyzzy", "-k", NO_CORPUS]})
        self.assertEqual(build.split_test_targets(["std.str", "-k", "foo"]), {"std": ["std.str"], "corpus": ["-k", "foo"]})

    def test_dotted_unittest_names_route_to_unittest(self):
        mod = "tests.unit.test_xcli_build"
        for argv in (["tests.unit.test_queue_runner", "tests.unit.test_affected"], [mod], [f"{mod}.MixedTargetsTests.test_x"],
                     ["tests.charmc.test_x"], ["-k", mod]):
            self.assertEqual(list(build.split_test_targets(argv)), ["unittest"], argv)
        self.assertEqual(build.split_test_targets(["-k", mod]), {"unittest": [mod]})
        self.assertEqual(build.split_test_targets([mod, "-k", "route"]), {"unittest": [mod], "corpus": ["-k", "route"]})

    def test_charmc_and_std_dotted_names_keep_their_runners(self):
        self.assertEqual(build.split_test_targets(["tools.debpkg"]), {"charmc": ["charmc/src/tools/debpkg.charmi"]})
        self.assertEqual(build.split_test_targets(["-k", "tools.debpkg"]), {"charmc": ["charmc/src/tools/debpkg.charmi"]})
        self.assertEqual(build.split_test_targets(["std.db.sqlite"]), {"std": ["std.db.sqlite"]})

    def test_a_corpus_filter_does_not_narrow_a_named_module(self):
        # charmi-units-2c's GATE_TESTS: `units_convert` matches a corpus test AND a test of test_distinct; the module
        # must still run whole (it ran 1 of its 29 tests while the filter went to unittest too)
        corpus = ("run/units_convert.charmi", "run/units_scale_generic.charmi")
        ids = ["tests.lsp.test_distinct.DistinctTest.test_units_convert_hover",
               "tests.lsp.test_distinct.DistinctTest.test_other"]
        with unittest.mock.patch.object(build, "corpus_test_names", return_value=corpus), \
                unittest.mock.patch.object(build, "unittest_test_ids", return_value=ids):
            groups = build.split_test_targets(["-k", "units_convert", "-k", "units_scale_generic",
                                               "tests.lsp.test_distinct"])
        self.assertEqual(groups, {"unittest": ["tests.lsp.test_distinct"],
                                  "corpus": ["-k", "units_convert", "-k", "units_scale_generic"]})

    def test_a_lanes_gate_tests_split_per_runner(self):
        # charmi-method-macros-b's GATE_TESTS: the corpus has iface_method_macro and method_macro tests, so both
        # patterns are corpus filters, not unittest name filters that select nothing (unittest's "NO TESTS RAN")
        corpus = ("run/iface_method_macro.charmi", "reject/method_macro_arity.charmi", "run/pipe_chain.charmi",
                  "test/doc_examples.charmi")
        with unittest.mock.patch.object(build, "corpus_test_names", return_value=corpus):
            groups = build.split_test_targets(["-k", "iface_method_macro", "-k", "method_macro",
                                               "tests.unit.test_by_example", "std.compress", "charmc/src/backend/shards.charmi",
                                               "pipe_", "examples"])
            self.assertEqual(build.unmatched_targets(groups), [])
        self.assertEqual(groups, {"unittest": ["tests.unit.test_by_example"], "std": ["std.compress"],
                                  "charmc": ["charmc/src/backend/shards.charmi"],
                                  "corpus": ["-k", "pipe_", "-k", "examples", "-k", "iface_method_macro",
                                             "-k", "method_macro"]})

    def test_a_target_that_selects_no_test_fails_before_anything_runs(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), unittest.mock.patch.object(build.subprocess, "run") as run, \
                unittest.mock.patch.object(build, "exec_or_report") as exec_:
            self.assertEqual(build.cmd_test(["std.str", "std.llvm", "abi_spilled", NO_CORPUS]), 1)
        self.assertEqual(err.getvalue().splitlines(), [f"x test: FAILED: no test matched -k {NO_CORPUS}, std.llvm"])
        run.assert_not_called()
        exec_.assert_not_called()

    def test_a_unittest_group_that_ran_nothing_names_its_targets(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), unittest.mock.patch.object(build, "ensure_test_charmc"), \
                unittest.mock.patch.dict(os.environ, {"CHARMC": "/fake/charmc"}), \
                unittest.mock.patch.object(build.subprocess, "run", return_value=unittest.mock.Mock(returncode=5)):
            self.assertEqual(build.cmd_test(["tests.unit.test_xcli_build", "-k", NO_CORPUS]), 5)
        self.assertEqual(out.getvalue().splitlines(),
                         [f"x test: no unittest test matched: tests.unit.test_xcli_build -k {NO_CORPUS}",
                          "x test: unittest FAILED (no test matched)"])

    def test_dry_run_prints_one_line_per_group(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), unittest.mock.patch.dict(os.environ, {"CHARMI_X_DRY_RUN": "1"}):
            self.assertEqual(build.cmd_test(["std.str", "tests.unit.test_xcli_build", "charmc/src/frontend/lexer.charmi"]), 0)
        self.assertEqual(out.getvalue().splitlines(),
                         ["charmc test std/str.charmi", "unittest tests.unit.test_xcli_build",
                          "charmc test charmc/src/frontend/lexer.charmi <llvm link words>"])

    def run_mixed(self, codes: list[int]):
        out = io.StringIO()
        results = [unittest.mock.Mock(returncode=c) for c in codes]
        with contextlib.redirect_stdout(out), \
                unittest.mock.patch.object(build, "ensure_test_charmc"), \
                unittest.mock.patch.object(build, "llvm_link_words", return_value=["--link-arg=x"]), \
                unittest.mock.patch.dict(os.environ, {"CHARMC": "/fake/charmc"}), \
                unittest.mock.patch.object(build.subprocess, "run", side_effect=results) as run:
            code = build.cmd_test(["std.str", "tests.unit.test_xcli_build", "charmc/src/frontend/lexer.charmi"])
        return code, out.getvalue().strip(), run

    def test_every_group_runs_and_the_summary_says_how_each_went(self):
        code, summary, run = self.run_mixed([0, 0, 0])
        self.assertEqual(code, 0)
        self.assertEqual(summary, "x test: std passed, unittest passed, charmc passed")
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands[0], ["/fake/charmc", "test", "std/str.charmi"])
        self.assertEqual(commands[2], ["/fake/charmc", "test", "charmc/src/frontend/lexer.charmi", "--link-arg=x"])

    def test_one_failed_group_fails_the_run_without_stopping_the_others(self):
        code, summary, run = self.run_mixed([0, 1, 0])
        self.assertEqual(code, 1)
        self.assertEqual(summary, "x test: std passed, unittest FAILED (exit 1), charmc passed")
        self.assertEqual(run.call_count, 3)


class CheckRoutingTests(unittest.TestCase):
    """`./x check` with .charmi files goes to the language server; without, to the whole-compiler check (no compiler
    is needed to decide)."""

    def test_files_select_the_language_server(self):
        self.assertEqual(build.check_files(["a.charmi", "std/b.charmi"]), ["a.charmi", "std/b.charmi"])

    def test_no_files_keep_the_whole_compiler_check_and_its_flags(self):
        self.assertEqual(build.check_files([]), [])
        self.assertEqual(build.check_files(["--stdlib", "std"]), [])

    def test_the_word_charmc_is_the_whole_compiler_check(self):
        self.assertEqual(build.without_target_word(["charmc", "--stdlib", "std"]), ["--stdlib", "std"])
        self.assertEqual(build.without_target_word(["a.charmi"]), ["a.charmi"])

    def test_files_mixed_with_other_arguments_are_a_usage_error(self):
        with self.assertRaises(SystemExit):
            build.check_files(["a.charmi", "--verbose"])


class TryFormTests(unittest.TestCase):
    def parse(self, *argv: str):
        import argparse
        p = argparse.ArgumentParser(prog="./x")
        sub = p.add_subparsers(dest="cmd", required=True)
        xrun.add_try(sub)
        args = p.parse_args(["try", *argv])
        xrun.validate(p, args)
        return args.mode, args.file

    def test_forms(self):
        self.assertEqual(self.parse("a.charmi"), ("run", "a.charmi"))
        self.assertEqual(self.parse("check", "a.charmi"), ("check", "a.charmi"))
        self.assertEqual(self.parse(), ("run", None))
        self.assertEqual(self.parse("check"), ("check", None))
        self.assertEqual(self.parse("-"), ("run", "-"))

    def test_two_positionals_need_a_mode(self):
        with self.assertRaises(SystemExit) as raised:
            self.parse("a.charmi", "b.charmi")
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
