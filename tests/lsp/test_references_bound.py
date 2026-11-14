"""Bounded ``textDocument/references`` across a package (lane lsprefs, D-2580..D-2582): only the package files
whose text mentions the symbol's name are analyzed, an open document's analysis is reused, and at most
``maxReferenceFiles`` files are analyzed per request, the rest reported as a partial result.  Each analyzed file's
reference index is kept across requests until the package changes (LR1, D-2960).  The assertions count analyses
through the server's ``references: ...`` trace line, never elapsed time.

    uv run python -m unittest tests.lsp.test_references_bound
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import textwrap
import unittest
import urllib.parse

from tests.lsp.lsp_client import LspClient, find

# Files that never spell `helper` as a whole identifier: the prefilter skips them unanalyzed.
FILLERS = 20

FILES = {
    "charmi.toml": '[package]\nname = "refbound"\n',
    "src/main.charmi": """\
        import util
        import other

        pub fn main() i32 {
            util.helper(1) +% other.twice()
        }
        """,
    "src/util.charmi": """\
        pub fn helper(n: i32) i32 { n *% 2 }
        """,
    "src/other.charmi": """\
        import util

        pub fn twice() i32 { util.helper(3) }
        """,
    # Uses `helper` under an alias: the import spells the name, so it stays a candidate.
    "src/aliased.charmi": """\
        import util.helper as h

        pub fn thrice() i32 { h(5) }
        """,
    # A longer identifier that contains the name: not a mention.
    "src/helpers_mod.charmi": """\
        pub fn helpers() i32 { 0 }
        """,
}
for k in range(FILLERS):
    FILES[f"src/filler{k:02}.charmi"] = f"pub fn f{k:02}() i32 {{ {k} }}\n"

# The package's other files: every file but main.
OTHER_FILES = len(FILES) - 2
# The other files that spell `helper`: util, other, aliased.
CANDIDATES = 3
STATS = re.compile(r"references: `(\w*)`: (\d+) other package files, (\d+) mention it, (\d+) analyzed, "
                   r"(\d+) reused, (\d+) skipped, (\d+) cached")


def uri_of(path: str) -> str:
    return "file://" + urllib.parse.quote(os.path.abspath(path))


class ReferencesBoundTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmi-lsp-refbound-")
        self.texts: dict[str, str] = {}
        for rel, text in FILES.items():
            path = os.path.join(self.tmp, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            body = textwrap.dedent(text)
            self.texts[rel] = body
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
        self.c: LspClient | None = None

    def tearDown(self):
        if self.c is not None:
            code = self.c.shutdown_and_exit()
            self.assertEqual(code, 0)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, options: dict) -> LspClient:
        self.c = LspClient()
        self.c.initialize({"diagnosticsDelayMs": 0, **options})
        self.c.notify("$/setTrace", {"value": "verbose"})
        self.open("src/main.charmi")
        return self.c

    def uri(self, rel: str) -> str:
        return uri_of(os.path.join(self.tmp, rel))

    def open(self, rel: str) -> None:
        assert self.c is not None
        self.c.open(self.uri(rel), self.texts[rel])

    def references(self, rel: str = "src/main.charmi", use: str = "helper(1") -> tuple[list, tuple, list]:
        """References of `helper` at its use `use` in `rel`: (locations, the counts of the trace line, warnings)."""
        assert self.c is not None
        line, ch = find(self.texts[rel], use)
        self.c.notifications.clear()
        refs = self.c.request("textDocument/references", {**self.c.pos(self.uri(rel), line, ch),
                                                          "context": {"includeDeclaration": True}})
        logs = [n["params"] for n in self.c.notifications if n.get("method") == "window/logMessage"]
        self.c.notifications.clear()
        stats = [m.groups() for p in logs if (m := STATS.search(p["message"]))]
        self.assertEqual(len(stats), 1, logs)
        name, *counts = stats[0]
        self.assertEqual(name, "helper")
        warnings = [p["message"] for p in logs if p["type"] == 2 and "partial result" in p["message"]]
        return refs, tuple(int(n) for n in counts), warnings

    def files_of(self, refs: list) -> list:
        return sorted(r["uri"] for r in refs)

    def test_only_files_that_mention_the_name_are_analyzed(self):
        self.start({})
        refs, counts, warnings = self.references()
        # util, other and aliased mention `helper` (not helpers_mod, not the fillers): three analyses.
        self.assertEqual(counts, (OTHER_FILES, CANDIDATES, CANDIDATES, 0, 0, 0))
        files = ("src/main.charmi", "src/util.charmi", "src/other.charmi", "src/aliased.charmi")
        self.assertEqual(sorted(set(self.files_of(refs))), sorted(self.uri(r) for r in files))
        # The alias's use `h(5)` is a reference too: its file spells the name in the import.
        line, ch = find(self.texts["src/aliased.charmi"], "h(5")
        self.assertIn({"line": line, "character": ch},
                      [r["range"]["start"] for r in refs if r["uri"] == self.uri("src/aliased.charmi")])
        self.assertEqual(warnings, [])

    def test_an_open_documents_analysis_is_reused(self):
        self.start({})
        self.open("src/other.charmi")
        refs, counts, _ = self.references()
        self.assertEqual(counts, (OTHER_FILES, CANDIDATES, CANDIDATES - 1, 1, 0, 0))
        line, ch = find(self.texts["src/other.charmi"], "helper(3")
        got = [r["range"]["start"] for r in refs if r["uri"] == self.uri("src/other.charmi")]
        self.assertEqual(got, [{"line": line, "character": ch}])

    def test_an_edited_open_document_answers_from_its_current_text(self):
        # A long debounce: the edit is not re-analyzed by itself, so a reused analysis would be the old text's.
        self.start({"diagnosticsDelayMs": 60000})
        self.open("src/other.charmi")
        assert self.c is not None
        edited = "\n\n" + self.texts["src/other.charmi"]
        self.c.change(self.uri("src/other.charmi"), 2, [{"text": edited}])
        refs, counts, _ = self.references()
        _, _, analyzed, reused, _, _ = counts
        # util, and other: analyzed now, or reused once current, never stale.
        self.assertEqual(analyzed + reused, CANDIDATES)
        line, ch = find(edited, "helper(3")
        got = [r["range"]["start"] for r in refs if r["uri"] == self.uri("src/other.charmi")]
        self.assertEqual(got, [{"line": line, "character": ch}])

    def test_the_bound_gives_a_partial_result_with_a_warning(self):
        self.start({"maxReferenceFiles": 1})
        refs, counts, warnings = self.references()
        self.assertEqual(counts, (OTHER_FILES, CANDIDATES, 1, 0, CANDIDATES - 1, 0))
        # main's use and the references of exactly one other file.
        others = {r["uri"] for r in refs} - {self.uri("src/main.charmi")}
        self.assertEqual(len(others), 1)
        self.assertEqual(len(warnings), 1)
        self.assertIn("maxReferenceFiles = 1", warnings[0])
        # The kept index answers for that file next time: the bound goes to one more file.
        refs, counts, warnings = self.references()
        self.assertEqual(counts, (OTHER_FILES, CANDIDATES, 1, 0, CANDIDATES - 2, 1))
        self.assertEqual(len({r["uri"] for r in refs} - {self.uri("src/main.charmi")}), 2)

    def test_a_second_request_reuses_the_kept_indexes(self):
        self.start({})
        first, counts, _ = self.references()
        self.assertEqual(counts, (OTHER_FILES, CANDIDATES, CANDIDATES, 0, 0, 0))
        # The package did not change: no analysis, the same answer from the kept indexes.
        second, counts, _ = self.references()
        self.assertEqual(counts, (OTHER_FILES, CANDIDATES, 0, 0, 0, CANDIDATES))
        key = lambda r: (r["uri"], r["range"]["start"]["line"], r["range"]["start"]["character"])
        self.assertEqual(sorted(second, key=key), sorted(first, key=key))

    def test_a_package_change_drops_the_kept_indexes(self):
        self.start({})
        self.references()
        # Opening a document is a change to the package as the server sees it.
        self.open("src/helpers_mod.charmi")
        _, counts, _ = self.references()
        self.assertEqual(counts, (OTHER_FILES, CANDIDATES, CANDIDATES, 0, 0, 0))

    def test_requests_from_different_files_share_the_kept_indexes(self):
        self.start({})
        self.open("src/other.charmi")
        self.references()
        # The requesting file is part of the fingerprint like any other: alternating files do not drop the cache.
        for rel, use in (("src/other.charmi", "helper(3"), ("src/main.charmi", "helper(1")):
            _, counts, _ = self.references(rel, use)
            self.assertEqual(counts[2], 0, (rel, counts))

    def test_a_manifest_changed_on_disk_without_a_notice_drops_the_kept_indexes(self):
        self.start({})
        self.references()
        with open(os.path.join(self.tmp, "charmi.toml"), "a", encoding="utf-8") as f:
            f.write("# edited\n")
        _, counts, _ = self.references()
        self.assertEqual(counts, (OTHER_FILES, CANDIDATES, CANDIDATES, 0, 0, 0))

    def test_cached_candidates_do_not_count_against_the_bound(self):
        self.start({"maxReferenceFiles": 1})
        for cached in range(CANDIDATES):
            _, counts, _ = self.references()
            self.assertEqual(counts[5], cached)
            self.assertEqual(counts[2], min(1, CANDIDATES - cached))

    def test_a_file_changed_on_disk_without_a_notice_drops_the_kept_indexes(self):
        self.start({})
        self.references()
        edited = "\n\n" + self.texts["src/other.charmi"]
        with open(os.path.join(self.tmp, "src/other.charmi"), "w", encoding="utf-8") as f:
            f.write(edited)
        refs, counts, _ = self.references()
        # Any package file changed: every index is dropped, not only the changed file's (D-2961).
        self.assertEqual(counts, (OTHER_FILES, CANDIDATES, CANDIDATES, 0, 0, 0))
        line, ch = find(edited, "helper(3")
        got = [r["range"]["start"] for r in refs if r["uri"] == self.uri("src/other.charmi")]
        self.assertEqual(got, [{"line": line, "character": ch}])


if __name__ == "__main__":
    unittest.main()
