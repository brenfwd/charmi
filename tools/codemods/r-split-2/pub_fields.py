"""Make every field of the named structs `pub` (`NAME+mut`: `pub mut`), since code moved to a new module reads
(and assigns) them.  Usage: pub_fields.py NAME[+mut]..."""
import glob, re, sys

want = {a.split("+")[0]: a.endswith("+mut") for a in sys.argv[1:]}
for f in glob.glob("charmc/src/sema/*.charmi"):
    lines = open(f).read().split("\n")
    out, cur, hit = [], None, False
    for l in lines:
        m = re.match(r"^(?:pub )?const (\w+) = (?:linear )?struct \{", l)
        if m and m.group(1) in want:
            cur = m.group(1)
        elif cur and l == "}":
            cur = None
        elif cur:
            m = re.match(r"^    (pub )?(mut )?([a-z_]\w*: .*)$", l)
            if m and not (m.group(1) and (m.group(2) or not want[cur])):
                l, hit = "    pub " + ("mut " if want[cur] else "") + m.group(3), True
        out.append(l)
    if hit:
        open(f, "w").write("\n".join(out))
        print(f)
