"""G3a unit 1 (8zb item 4a, split-checker): the body state on the `Checker` moves out of its item-level parts.

* What a body lends to type evaluation (which takes no `BodyChecker`) is one owner, `ck.lent` (`sema.body.LentBody`):
  `ck.mac.type_topics` -> `ck.lent.topics`, `ck.v.type_closure_topic_on` -> `ck.lent.closure_topic_on`,
  `ck.v.type_closure_topic` -> `ck.lent.closure_topic`, `ck.v.type_of_body` -> `ck.lent.next_id`.
* N0009's records are the body's own: `ck.alias_shadows` / `ck.alias_uses` -> `bc.alias_shadows` / `bc.alias_uses`.

Only the uses are rewritten; the declarations, signatures (a `bc` parameter where one is needed) and the lend /
return code are edited by hand.  Re-runnable (a second run changes nothing), so it can be run again after a merge
brings in new uses:  uv run python tools/codemods/g3a_lent_body.py [FILE...]  (default: every charmc/src file);
prints one line per changed file."""
import pathlib
import re
import sys

RENAMES = [
    (r"\bck\.mac\.type_topics\b", "ck.lent.topics"),
    (r"\bck\.v\.type_closure_topic_on\b", "ck.lent.closure_topic_on"),
    (r"\bck\.v\.type_closure_topic\b", "ck.lent.closure_topic"),
    (r"\bck\.v\.type_of_body\b", "ck.lent.next_id"),
    (r"\bck\.alias_shadows\b", "bc.alias_shadows"),
    (r"\bck\.alias_uses\b", "bc.alias_uses"),
]


def rewrite(text: str) -> tuple[str, int]:
    total = 0
    for pattern, new in RENAMES:
        text, n = re.subn(pattern, new, text)
        total += n
    return text, total


def main(paths: list[str]) -> None:
    files = [pathlib.Path(p) for p in paths] or sorted(pathlib.Path("charmc/src").rglob("*.charmi"))
    for path in files:
        text = path.read_text()
        new, n = rewrite(text)
        if n:
            path.write_text(new)
            print(f"{path}: {n}")


if __name__ == "__main__":
    main(sys.argv[1:])
