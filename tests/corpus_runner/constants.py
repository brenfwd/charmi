"""Paths, timeouts, status names and the directive grammar."""

from __future__ import annotations

import os
import re



TESTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(TESTS_DIR)

# CHARMI_TIMEOUT_SCALE (default 1) multiplies both: the timeouts catch hangs, not slowness, and a gate on a busy
# host (several CI runs side by side) sets it so load is not reported as a hang (D-1478).
TIMEOUT_SCALE = max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1"))
DEFAULT_COMPILE_TIMEOUT = 120.0 * TIMEOUT_SCALE
DEFAULT_RUN_TIMEOUT = 10.0 * TIMEOUT_SCALE
# The largest `// run-timeout:` a test may ask for (before scaling): a hang guard, not a budget (D-2779).
MAX_RUN_TIMEOUT = 60.0

# How much compiler/program output to show for a failing test.
MAX_DETAIL_LINES = 60

PASS = "PASS"
FAIL = "FAIL"
TEST_BUG = "TEST BUG"
# A case that is not run (counted apart, never as a pass).
SKIP = "SKIP"
# A case tests/known_failures.txt lists that fails under charmc (D-1374):
# counted apart, never as a pass; one that passes fails until it is removed.
XFAIL = "XFAIL"
KNOWN_FAILURES = os.path.join(TESTS_DIR, "known_failures.txt")
# The default compiler: HEAD's charmc from the bootstrap chain.

# Error codes reported only after code generation (`charmc check` stops
# before it): a reject test expecting one is built instead (D-131).
BACKEND_CODES = ("P0202", "F0201")



# A directive is a whole-line comment `// expect-<name>: <rest>` or (phase
# 5f, D-263) `// run-<name>: <rest>`: how the run test's program is run.
DIRECTIVE_RE = re.compile(r"^\s*//\s*((?:expect|run|c)-[a-z]+)\s*:(.*)$")
# `at line N`, or for a std file (D-1482) `at fn NAME`: group 2 is the line, group 3 the NAME.
LOCATION = r"at\s+(?:line\s+([0-9]+)|fn\s+([A-Za-z_][\w.]*))"
EXPECT_ERROR_RE = re.compile(r"^\s*([A-Z][0-9]{4})\s+" + LOCATION + r"(?:\s+in\s+(\S+))?\s*$")
EXPECT_EXIT_RE = re.compile(r"^\s*(-?[0-9]+)\s*$")
# `// expect-message: CODE at line N [in FILE]: TEXT` (phase 11a, D-1601).
EXPECT_MESSAGE_RE = re.compile(r"^\s*([A-Z][0-9]{4})\s+" + LOCATION + r"(?:\s+in\s+([^\s:]+))?\s*:\s?(.*?)\s*$")
# `// <- L0001` or `// <- L0001, L0002`, optionally followed by free text.
MARKER_RE = re.compile(r"//\s*<-\s*([A-Z][0-9]{4}(?:\s*,\s*[A-Z][0-9]{4})*)?")
CODE_RE = re.compile(r"[A-Z][0-9]{4}")
# `# <- K0001` in charmi.toml (a package test's manifest).
TOML_MARKER_RE = re.compile(r"#\s*<-\s*([A-Z][0-9]{4}(?:\s*,\s*[A-Z][0-9]{4})*)")
KNOWN_DIRECTIVES = ("output", "exit", "error", "warning", "stderr", "run-args", "run-stdin", "run-env", "run-hosts",
                    "run-timeout",
                    "c-source", "c-bindgen", "compiler")
# `// expect-compiler: charmc` (phase 8za, D-1366): a case only the
# self-hosted charmc passes (language the bootstrap chain's last link does not accept); `charmc` is the only value.
COMPILER_VALUES = ("charmc",)

# Package tests (decisions D-088, D-108).
MANIFEST_NAME = "charmi.toml"
ENTRY_NAME = "src/main.charmi"  # the default entry module of a package test
STDLIB_NAME = "std"
FLAGS_SIDECAR = "charmc.flags"  # extra compiler words of a package test (D-2156)
# `// expect-error: CODE at line N in <std>/meta.charmi` expects an error in a
# file of the repository's standard library (an instance of a std generic
# reporting `@compile_error`, phase 4e, decisions D-178): std files carry no
# `// <-` markers.
STD_PREFIX = "<std>/"
STD_DIR = os.path.join(ROOT, STDLIB_NAME)

# Std anchors (D-1482): `// expect-error: CODE at fn NAME in <std>/FILE` names the std function whose
# body reports the error instead of its line, so an edit above it in the std file does not move the
# expectation.  A std diagnostic's line is mapped to the chain of functions enclosing it (`Box.new`: `fn
# new` inside the struct that `fn Box` returns); NAME is that chain or a dotted suffix of it that names one
# function of the file.  Only lines outside every function keep `at line N`.  An expectation's location
# is therefore an int (a line) or a str (a std function chain).

STD_FN_RE = re.compile(r"^\s*(?:pub\s+)?(?:(?:unsafe|inline|extern|export|comptime|noinline)\s+)*fn\s+(\w+)")
# A named block that encloses functions (`pub const Str = struct {`): part of the chain (`Str.lit`).
STD_CONST_RE = re.compile(r"^\s*(?:pub\s+)?const\s+(\w+)\s*(?::[^=]*)?=")
CLOSERS = ")]}"


HOST_NAMES = ("x86_64", "aarch64", "linux", "macos", "wasm32", "wasi")
