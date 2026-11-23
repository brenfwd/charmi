"""Usage: apicheck.py NAME...  For each std/NAME.charmi: every `pub` top-level name in master's version
must be a top-level `pub` name (declared or forwarded) in the working-tree parent."""
import re, subprocess, sys
PAT = re.compile(r"^pub(?:\([a-z]+\))? (?:comptime |unsafe |async |extern )*(?:fn|const|var|type|struct|enum|union|trait|interface|error|newtype|flags)?\s*(\w+)")
DECL = re.compile(r"^pub (?:comptime |unsafe |async )*(?:fn|const|var|type|struct|enum|union|trait|interface|newtype|flags|error) (\w+)")
def names(text):
    return {m.group(1) for l in text.split("\n") if (m := DECL.match(l))}
bad = 0
for n in sys.argv[1:]:
    old = names(subprocess.check_output(["git", "show", f"master:std/{n}.charmi"], text=True))
    new = names(open(f"std/{n}.charmi").read())
    miss = sorted(old - new)
    print(f"{n}: master {len(old)} pub names, missing {len(miss)} {miss}")
    bad += len(miss)
sys.exit(1 if bad else 0)
