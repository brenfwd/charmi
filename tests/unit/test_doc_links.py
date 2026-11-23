"""Links into the split docs (docs/spec/, docs/internals/, docs/std/) resolve: Markdown links in tracked .md files to
an existing file (and an existing anchor), and `docs/NAME/FILE.md "Heading"` mentions anywhere in tracked text to an
existing file that has the heading.  Links out of the split chapters resolve too."""
import os
import re
import subprocess
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SPLIT = ("spec", "internals", "std")
LINK = re.compile(r"\]\(([^)\s]+)\)")
MENTION = re.compile(r"(?<![\w.-])docs/(?:spec|internals|std)/[\w.-]+\.md(?:[ \t]+\\?\"([^\"\n]+?)\\?\")?")
FENCE = re.compile(r"^\s*(```+|~~~+)")
HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*#*\s*$")
IGNORED = ("docs/decisions.md", "docs/checklists/archive/", "tests/unit/test_xcli_nav.py", "tests/unit/test_split_docs.py",
           "tests/unit/test_doc_links.py", "tools/codemods/split_docs.py")


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\n") if f and os.path.exists(os.path.join(REPO, f))]


def read(rel: str) -> str | None:
    try:
        with open(os.path.join(REPO, rel), encoding="utf-8") as f:
            return f.read()
    except (UnicodeDecodeError, IsADirectoryError):
        return None


def headings(text: str) -> list[str]:
    out, fence = [], False
    for line in text.split("\n"):
        if FENCE.match(line):
            fence = not fence
        elif not fence and (m := HEADING.match(line)):
            out.append(m.group(1))
    return out


def anchor(title: str) -> str:
    return re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")


def normalize(title: str) -> str:
    return re.sub(r"\s+", " ", title.replace("`", "")).strip().lower()


class DocLinks(unittest.TestCase):
    def test_markdown_links_into_and_out_of_the_split_docs(self):
        bad = []
        for rel in tracked():
            if not rel.endswith(".md") or rel.startswith(IGNORED):
                continue
            text = read(rel)
            for target in LINK.findall(re.sub(r"```.*?```", "", text or "", flags=re.S)):
                path, _, frag = target.partition("#")
                if re.match(r"[a-z]+:", path) or not path:
                    continue
                dest = os.path.normpath(os.path.join(os.path.dirname(rel), path))
                into_split = dest.startswith(tuple(f"docs/{n}/" for n in SPLIT))
                if not into_split and not rel.startswith(tuple(f"docs/{n}/" for n in SPLIT)):
                    continue
                if not os.path.exists(os.path.join(REPO, dest)):
                    bad.append(f"{rel}: {target} (no such file)")
                elif frag and dest.endswith(".md") and frag not in map(anchor, headings(read(dest) or "")):
                    bad.append(f"{rel}: {target} (no such heading)")
        self.assertEqual(bad, [])

    def test_mentions_of_chapter_files_and_their_headings(self):
        bad = []
        for rel in tracked():
            if rel.startswith(IGNORED) or (text := read(rel)) is None:
                continue
            for m in MENTION.finditer(text):
                path = m.group(0).split()[0].rstrip(",.;:)")
                body = read(path)
                if body is None:
                    bad.append(f"{rel}: {path} (no such file)")
                elif m.group(1) and not path.endswith("/index.md") and not set(re.findall(r"\w+", normalize(m.group(1)))) <= set(
                        re.findall(r"\w+", normalize(" ".join(headings(body))))):
                    bad.append(f"{rel}: {path} \"{m.group(1)}\" (heading not in the file)")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
