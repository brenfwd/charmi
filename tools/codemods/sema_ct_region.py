"""8zb item 4a.2 (split-checker, D-1376): a body's comptime-region state moves out of `BodyVars` into its own owner,
`bc.ct` (`sema.body.CtRegion`), which `expr.enter_ct_region` saves and `leave_ct_region` restores whole.

`bc.v.ct_all` -> `bc.ct.all`, `bc.v.ct_floor` -> `bc.ct.floor`, ... (the eleven fields in FIELDS).  Only the uses are
rewritten; the declarations and the save / restore code are edited by hand.  Re-runnable (a second run changes
nothing):  uv run python tools/codemods/sema_ct_region.py [FILE...]  (default: every charmc/src file); prints one
line per changed file."""
import pathlib
import re
import sys

FIELDS = ["all", "floor", "return_ok", "loop_base", "topic_base", "param_span", "param_label", "param_in_ct",
          "param_why", "select", "select_outer"]
USE = re.compile(r"\bbc\.v\.ct_(" + "|".join(FIELDS) + r")\b")


def main(paths: list[str]) -> None:
    files = [pathlib.Path(p) for p in paths] or sorted(pathlib.Path("charmc/src").rglob("*.charmi"))
    for path in files:
        text = path.read_text()
        new, n = USE.subn(r"bc.ct.\1", text)
        if n:
            path.write_text(new)
            print(f"{path}: {n}")


if __name__ == "__main__":
    main(sys.argv[1:])
