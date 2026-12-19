"""Makes misformatted.jsonl: repository files with seeded layout edits, and what the previous
formatter made of each.

Run from the repository root with the previous compiler (any build whose `charmi fmt` is the
reference):

    ./x run -- python3 compiler/src/fmt/fixtures/misformat.py PATH/TO/charmc

Each case is one file of the repository changed by a few deterministic edits that move only
whitespace: a line re-indented, two lines joined, a line broken after a comma, spaces doubled or
dropped next to a comma, an empty line added, spaces left at a line's end.  A join can make a
file that no longer parses; the previous formatter then left it alone, and its status says so.
The header lines (`//`) list the previous formatter's rules that look accidental: they are
reproduced, and are candidates to revisit once it is gone.
"""
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

TREES = ["std", "pkg", "examples", "tests/run", "compiler/src"]
CASES = 200
HEADER = """\
// Rules of the previous formatter that look accidental, reproduced on purpose:
// - a trailing comment keeps its source column when that is at least two past the code;
// - `x.. .Name`: a space between `..` (or `..=`) and a following `.`;
// - the comma after a raw string element stands alone on the next line;
// - an interface with one member stays on one line;
// - a struct literal broken over lines keeps the trailing comma the source has, or lacks;
// - a block argument list `ensure({ .. }, { .. })` breaks its blocks one level deeper.
"""


def candidates():
    files = []
    for tree in TREES:
        for root, _, names in os.walk(tree):
            for name in names:
                if not name.endswith(".charmi"):
                    continue
                path = os.path.join(root, name)
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                lines = text.count("\n")
                if 20 <= lines <= 120 and "fmt: ignore-file" not in text and "\r" not in text:
                    files.append((path, text))
    files.sort()
    step = max(1, len(files) // CASES)
    return files[::step][:CASES]


PLAIN = re.compile(r'^[^"\'\\/`]*$')  # a line with no string, char, raw string or comment


def edit(text, rng):
    lines = text.split("\n")
    for _ in range(rng.randint(5, 20)):
        i = rng.randrange(len(lines))
        line = lines[i]
        kind = rng.randrange(6)
        if kind == 0 and line.strip():
            lines[i] = " " * rng.randint(0, 12) + line.lstrip(" ")
        elif kind == 1 and i + 1 < len(lines) and PLAIN.match(line) and PLAIN.match(lines[i + 1]):
            if line.strip() and lines[i + 1].strip():
                lines[i] = line.rstrip(" ") + " " + lines[i + 1].lstrip(" ")
                del lines[i + 1]
        elif kind == 2 and PLAIN.match(line) and ", " in line:
            at = line.index(", ")
            lines[i:i + 1] = [line[:at + 1], " " * rng.randint(0, 8) + line[at + 2:]]
        elif kind == 3 and PLAIN.match(line) and ", " in line:
            lines[i] = line.replace(", ", rng.choice([",", ",   "]), 1)
        elif kind == 4:
            lines.insert(i, "")
        elif kind == 5 and PLAIN.match(line) and line.strip():
            lines[i] = line + " " * rng.randint(1, 3)
    return "\n".join(lines)


def main():
    charmc = sys.argv[1]
    picked = candidates()
    work = tempfile.mkdtemp()
    inputs = []
    for n, (path, text) in enumerate(picked):
        changed = edit(text, random.Random(f"{n}:{path}"))
        inputs.append(changed)
        with open(os.path.join(work, f"c{n:04}.charmi"), "w", encoding="utf-8") as f:
            f.write(changed)
    run = subprocess.run([charmc, "fmt", work], capture_output=True, text=True)
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "misformatted.jsonl")
    with open(out_path, "w", encoding="utf-8") as out:
        out.write(HEADER)
        for n, (path, _) in enumerate(picked):
            name = f"c{n:04}.charmi"
            with open(os.path.join(work, name), encoding="utf-8") as f:
                got = f.read()
            refused = got == inputs[n] and name in run.stderr
            status = "syntax" if refused else "ok"
            case = {"from": path, "in": inputs[n], "status": status, "out": got}
            out.write(json.dumps(case, ensure_ascii=False) + "\n")
    shutil.rmtree(work)


if __name__ == "__main__":
    main()
