"""Re-apply the r-split-4 lane's hand-made visibility: the fields and methods the new modules touch.

For each charmc/src file the lane changed, the file here and on the lane's branch (REF, default
origin/r-split-4) are aligned line by line with their visibility stripped (difflib); a line the lane spells
`pub` / `pub mut` that is less visible here is raised to the lane's visibility.  Only raises."""
import difflib, os, re, subprocess, sys

os.chdir(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, "tools")
from trunk import ORIGIN_TRUNK  # noqa: E402

REF = sys.argv[1] if len(sys.argv) > 1 else "origin/r-split-4"
VIS = re.compile(r"^( *)(pub mut |pub |)(.*)$")
RANK = {"": 0, "pub ": 1, "pub mut ": 2}


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def split(lines):
    """(indent, text without visibility, visibility) per line."""
    return [VIS.match(line).group(1, 3, 2) for line in lines]


base = git("merge-base", ORIGIN_TRUNK, REF).strip()
for path in git("diff", "--name-only", base, REF, "--", "charmc/src").split():
    if not os.path.exists(path):
        continue
    theirs = split(git("show", f"{REF}:{path}").split("\n"))
    lines = open(path).read().split("\n")
    ours = split(lines)
    sm = difflib.SequenceMatcher(None, [o[:2] for o in ours], [t[:2] for t in theirs], autojunk=False)
    changed = 0
    for i, j, n in sm.get_matching_blocks():
        for k in range(n):
            indent, text, vis = ours[i + k]
            want = theirs[j + k][2]
            if RANK[want] > RANK[vis]:
                lines[i + k] = indent + want + text
                changed += 1
    if changed:
        open(path, "w").write("\n".join(lines))
        print("visibility", path, changed)
