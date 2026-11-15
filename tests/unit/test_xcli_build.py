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
    routed = build.corpus_filter_arguments(list(argv))
    arguments = build.unittest_arguments(routed)
    unittest_mode = arguments is not None and build.names_a_module(arguments)
    return build.dry_run_line(arguments or [], routed, unittest_mode)


class FmtRoutingTests(unittest.TestCase):
    def test_charmi_files_and_directories_pass_and_flags_split_off(self):
        self.assertEqual(build.fmt_arguments(["--check", "std", "charmc/src/main.charmi"]),
                         (["--check"], ["std", "charmc/src/main.charmi"]))

    def test_no_paths_means_the_default_trees(self):
        self.assertEqual(build.fmt_arguments(["--check"]), (["--check"], build.FMT_DEFAULT_PATHS))

    def test_any_other_file_is_refused_with_the_path(self):
        with self.assertRaisesRegex(build.FmtPathError, r"^x fmt: not a Charmi file or directory: tools/x\.py \(Python is checked by ruff"):
            build.fmt_arguments(["std", "tools/x.py"])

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
        self.assertEqual(route("tests.unit.test_x", "run/hello.charmi"), "run_tests tests.unit.test_x run/hello.charmi")
        self.assertEqual(route("-v"), "run_tests -v")
        self.assertEqual(route("test_a.b"), "run_tests test_a.b")

    def test_several_values_after_one_k_are_all_filters(self):
        self.assertEqual(build.corpus_filter_arguments(["-k", "reject/n001_is_name", "reject/l001_", "reject/shared_not"]),
                         ["-k", "reject/n001_is_name", "-k", "reject/l001_", "-k", "reject/shared_not"])
        self.assertEqual(route("-k", "reject/a", "reject/b"), "run_tests -k reject/a -k reject/b")

    def test_k_values_stop_at_flags_and_test_modules(self):
        self.assertEqual(build.corpus_filter_arguments(["-k", "a", "-v", "+b"]), ["-k", "a", "-v", "+b"])
        self.assertEqual(build.corpus_filter_arguments(["-k", "a", "tests.unit.test_x"]), ["-k", "a", "tests.unit.test_x"])

    def test_a_k_value_that_looks_like_a_module_is_still_a_filter(self):
        self.assertEqual(route("-k", "tests.foo"), "run_tests -k tests.foo")

    def test_bare_corpus_names_become_repeatable_k_filters(self):
        self.assertEqual(route("abi_spilled_aggregate_args"), "run_tests -k abi_spilled_aggregate_args")
        self.assertEqual(route("-v", "abi_spilled", "alias_before_struct"),
                         "run_tests -v -k abi_spilled -k alias_before_struct")

    def test_modules_and_corpus_names_split_into_groups(self):
        self.assertEqual(build.split_test_targets(["test_xcli_nav", "abi_spilled"]),
                         {"unittest": ["test_xcli_nav"], "corpus": ["abi_spilled"]})

    def test_an_unknown_name_is_left_alone(self):
        self.assertEqual(build.corpus_filter_arguments(["no_such_test_anywhere", "-k", "abi_spilled"]),
                         ["no_such_test_anywhere", "-k", "abi_spilled"])

    def test_a_missing_or_ambiguous_bare_name_exits_2(self):
        with self.assertRaisesRegex(build.TestModuleError, "no module tests/.*/test_no_such_module_anywhere.py"):
            build.unittest_arguments(["test_no_such_module_anywhere"])

    def test_resolve_names_none_or_several(self):
        with self.assertRaises(build.TestModuleError):
            build.resolve_test_module("test_no_such_module_anywhere")
        self.assertEqual(build.resolve_test_module("test_xcli_build"), "tests.unit.test_xcli_build")


class CharmcModuleTestsTests(unittest.TestCase):
    def test_charmc_source_files_run_their_in_file_tests_with_the_llvm_words(self):
        self.assertTrue(build.is_charmc_module_tests(["charmc/src/lexer.charmi", "charmc/src/parser.charmi"]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), unittest.mock.patch.dict(os.environ, {"CHARMI_X_DRY_RUN": "1"}):
            self.assertEqual(build.cmd_test(["charmc/src/lexer.charmi"]), 0)
        self.assertEqual(out.getvalue().strip(), "charmc test charmc/src/lexer.charmi <llvm link words>")

    def test_other_arguments_keep_their_routing(self):
        for argv in ([], ["std/list.charmi"], ["charmc/src/lexer.charmi", "-k"], ["test_xcli_build"]):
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
        for argv in ([], ["std"], ["test_xcli_build"], ["std.str", "-k"], ["charmc/src/lexer.charmi"]):
            self.assertFalse(build.is_std_module_tests(argv))


class MixedTargetsTests(unittest.TestCase):
    """Any mix of target kinds in one `./x test`: grouped by kind, one runner each, one summary."""
    MIX = ["std.crypto.aes_core", "tests.unit.test_xcli_build", "charmc/src/lexer.charmi", "-k", "abi_spilled"]

    def test_arguments_are_grouped_by_kind_in_order(self):
        self.assertEqual(build.split_test_targets(["std.str", "tests.unit.test_a", "charmc/src/x.charmi",
                                                   "tests.lsp.test_b", "-v", "alias_before_struct", "std/list.charmi"]),
                         {"std": ["std.str", "std/list.charmi"], "unittest": ["tests.unit.test_a", "tests.lsp.test_b", "-v"],
                          "charmc": ["charmc/src/x.charmi"], "corpus": ["alias_before_struct"]})

    def test_k_goes_to_unittest_with_modules_and_to_the_corpus_without(self):
        self.assertEqual(build.split_test_targets(["tests.unit.test_a", "-k", "foo", "bar"]),
                         {"unittest": ["tests.unit.test_a", "-k", "foo", "-k", "bar"]})
        self.assertEqual(build.split_test_targets(["std.str", "-k", "foo"]), {"std": ["std.str"], "corpus": ["-k", "foo"]})

    def test_dry_run_prints_one_line_per_group(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), unittest.mock.patch.dict(os.environ, {"CHARMI_X_DRY_RUN": "1"}):
            self.assertEqual(build.cmd_test(["std.str", "tests.unit.test_xcli_build", "charmc/src/lexer.charmi"]), 0)
        self.assertEqual(out.getvalue().splitlines(),
                         ["charmc test std/str.charmi", "unittest tests.unit.test_xcli_build",
                          "charmc test charmc/src/lexer.charmi <llvm link words>"])

    def run_mixed(self, codes: list[int]):
        out = io.StringIO()
        results = [unittest.mock.Mock(returncode=c) for c in codes]
        with contextlib.redirect_stdout(out), \
                unittest.mock.patch.object(build, "ensure_test_charmc"), \
                unittest.mock.patch.object(build, "llvm_link_words", return_value=["--link-arg=x"]), \
                unittest.mock.patch.dict(os.environ, {"CHARMC": "/fake/charmc"}), \
                unittest.mock.patch.object(build.subprocess, "run", side_effect=results) as run:
            code = build.cmd_test(["std.str", "tests.unit.test_xcli_build", "charmc/src/lexer.charmi"])
        return code, out.getvalue().strip(), run

    def test_every_group_runs_and_the_summary_says_how_each_went(self):
        code, summary, run = self.run_mixed([0, 0, 0])
        self.assertEqual(code, 0)
        self.assertEqual(summary, "x test: std passed, unittest passed, charmc passed")
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands[0], ["/fake/charmc", "test", "std/str.charmi"])
        self.assertEqual(commands[2], ["/fake/charmc", "test", "charmc/src/lexer.charmi", "--link-arg=x"])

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
