"""8zb item 4a.6 (split-checker, D-1376): the comptime values and the report state leave sema.state's `Checker`
for two owners, `ck.ct` (`Comptime`, sema/ct_state.charmi) and `ck.reports` (`Reports`, sema/state.charmi).

Only the uses through `ck` are rewritten (`ck.cvals` -> `ck.ct.values`, `ck.buf` -> `ck.reports.buf`); a method
call of the same name (`ck.too_large_reported()`) is left alone, and the declarations and the `self.` uses in
sema/state.charmi are edited by hand.  Re-runnable (a second run changes nothing):

    uv run python tools/codemods/sema_checker_owners.py [FILE...]

FILE defaults to every charmc/src file.  Prints one line per changed file."""
import pathlib
import re
import sys

# owner field on `Checker` -> [(old field on `Checker`, new field on the owner)]
OWNERS: dict[str, list[tuple[str, str]]] = {
    "ct": [
        ("cvals", "values"),
        ("origins", "origins"),
        ("reflect", "reflect"),
        ("meta", "meta"),
        ("tkeys", "tkeys"),
        ("freeze_memo", "freeze_memo"),
        ("code", "code"),
        ("rb", "rb"),
        ("mb", "mb"),
    ],
    "reports": [
        ("buf", "buf"),
        ("reported_once", "once"),
        ("too_large_reported", "too_large"),
        ("cycle_reported", "cycles"),
        ("hidden_fields", "hidden_fields"),
    ],
}


def rewrite(text: str) -> str:
    for owner, fields in OWNERS.items():
        for old, new in fields:
            text = re.sub(rf"\bck\.{old}\b(?!\s*\()", f"ck.{owner}.{new}", text)
    return text


def main(argv: list[str]) -> None:
    files = [pathlib.Path(a) for a in argv] or sorted(pathlib.Path("charmc/src").rglob("*.charmi"))
    for path in files:
        before = path.read_text()
        after = rewrite(before)
        if after != before:
            path.write_text(after)
            print(path)


if __name__ == "__main__":
    main(sys.argv[1:])
