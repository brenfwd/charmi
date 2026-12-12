"""tools/cbuild.py venv_tool: cmake and ninja are found in the repository's .venv/bin when the builder runs under
the system python (`./x deps build`), and a missing group says how to sync it."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import cbuild  # noqa: E402


class PathMapTests(unittest.TestCase):
    def test_a_source_tree_is_named_not_located(self) -> None:
        self.assertEqual(cbuild.path_map_flags("/home/someone/.cache/charmi/deps/zlib-0/tree", "zlib-1.3"),
                         ["-ffile-prefix-map=/home/someone/.cache/charmi/deps/zlib-0/tree=zlib-1.3"])


class VenvToolTests(unittest.TestCase):
    def test_repo_venv_bin_is_searched_when_the_path_lacks_the_tool(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tool = os.path.join(d, "cmake")
            with open(tool, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n")
            with mock.patch.object(cbuild, "REPO_VENV_BIN", d), mock.patch("shutil.which", return_value=None), \
                    mock.patch.object(sys, "executable", "/nonexistent/bin/python"):
                self.assertEqual(cbuild.venv_tool("cmake"), tool)

    def test_the_system_pythons_directory_does_not_shadow_the_repo_venv(self) -> None:
        # /usr/bin/python3 beside an old /usr/bin/cmake: the pinned wheel in .venv/bin still wins
        with tempfile.TemporaryDirectory() as system, tempfile.TemporaryDirectory() as venv:
            for d in (system, venv):
                with open(os.path.join(d, "cmake"), "w", encoding="utf-8") as f:
                    f.write("#!/bin/sh\n")
            with mock.patch.object(cbuild, "REPO_VENV_BIN", venv), \
                    mock.patch.object(sys, "executable", os.path.join(system, "python3")), \
                    mock.patch.object(sys, "prefix", "/usr"), mock.patch.object(sys, "base_prefix", "/usr"):
                self.assertEqual(cbuild.venv_tool("cmake"), os.path.join(venv, "cmake"))

    def test_a_venv_interpreters_own_tools_come_first(self) -> None:
        with tempfile.TemporaryDirectory() as env, tempfile.TemporaryDirectory() as venv:
            for d in (env, venv):
                with open(os.path.join(d, "cmake"), "w", encoding="utf-8") as f:
                    f.write("#!/bin/sh\n")
            with mock.patch.object(cbuild, "REPO_VENV_BIN", venv), \
                    mock.patch.object(sys, "executable", os.path.join(env, "python3")), \
                    mock.patch.object(sys, "prefix", "/env"), mock.patch.object(sys, "base_prefix", "/usr"):
                self.assertEqual(cbuild.venv_tool("cmake"), os.path.join(env, "cmake"))

    def test_missing_tool_names_the_sync_command(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(cbuild, "REPO_VENV_BIN", d), mock.patch("shutil.which", return_value=None), \
                    mock.patch.object(sys, "executable", "/nonexistent/bin/python"), \
                    mock.patch.object(cbuild, "die", side_effect=SystemExit("msg")) as die:
                with self.assertRaises(SystemExit):
                    cbuild.venv_tool("no-such-tool-xyz")
            self.assertIn("uv sync --group libcbuild", die.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
