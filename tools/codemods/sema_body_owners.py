"""8zb items 4a.3..4a.5 (split-checker, D-1376): `BodyChecker`'s state moves out of `BodyVars` (`bc.v.x`) and off
`BodyChecker` itself (`bc.x`) into owners, one per concern: `bc.exits` (4a.3), `bc.places` / `bc.results` (4a.4),
`bc.pats` / `bc.closure` / `bc.scopes` (4a.5).

Only the uses are rewritten (`bc.v.defer_depth` -> `bc.exits.defer_depth`, `bc.pat_entries` -> `bc.pats.entries`);
the declarations in sema/body.charmi are edited by hand.  Re-runnable (a second run changes nothing):

    uv run python tools/codemods/sema_body_owners.py STAGE [FILE...]

STAGE is one of the keys of STAGES; FILE defaults to every charmc/src file.  Prints one line per changed file."""
import pathlib
import re
import sys

# A field: (old name, whether it was in `BodyVars` (`bc.v.old`) rather than on `BodyChecker` (`bc.old`), new name).
Field = tuple[str, bool, str]
# The names a `BodyChecker` goes by in charmc/src.
RECEIVERS = r"\b(bc|cb|closure|stand_in_bc)\."
IN_VARS = True
ON_CHECKER = False

STAGES: dict[str, dict[str, list[Field]]] = {
    "4a.3": {
        "exits": [
            ("defer_depth", IN_VARS, "defer_depth"),
            ("defer_loop_base", IN_VARS, "defer_loop_base"),
            ("errdefer_kw", IN_VARS, "errdefer_kw"),
            ("errdefer_is_defer", IN_VARS, "errdefer_is_defer"),
            ("errdefer_loop_base", IN_VARS, "errdefer_loop_base"),
            ("while_cond_base", IN_VARS, "while_cond_base"),
            ("loops", ON_CHECKER, "loops"),
            ("defer_kws", ON_CHECKER, "defer_kws"),
            ("block_defers", ON_CHECKER, "block_defers"),
        ],
    },
    "4a.4": {
        "places": [
            ("union_write_target", IN_VARS, "union_write_target"),
            ("mut_index_target", IN_VARS, "mut_index_target"),
            ("mut_place_target", IN_VARS, "mut_place_target"),
            ("index_log_mode", IN_VARS, "index_log_mode"),
            ("element_method", IN_VARS, "element_method"),
            ("element_write", IN_VARS, "element_write"),
            ("index_log", ON_CHECKER, "index_log"),
        ],
        "results": [
            ("result_body", IN_VARS, "body"),
            ("result_check", IN_VARS, "check"),
            ("saw_err_exit", IN_VARS, "saw_err_exit"),
            ("err_exit_span", IN_VARS, "err_exit_span"),
            ("failed_result_span", IN_VARS, "failed_span"),
            ("coalesce_rhs", IN_VARS, "coalesce_rhs"),
        ],
    },
}


def rewrites(stage: str) -> list[tuple[re.Pattern[str], str]]:
    out = []
    for owner, fields in STAGES[stage].items():
        for old, in_vars, new in fields:
            path = RECEIVERS + (r"v\." if in_vars else "") + old + r"\b(?!\()"
            out.append((re.compile(path), rf"\1.{owner}.{new}"))
    return out


def main(stage: str, paths: list[str]) -> None:
    subs = rewrites(stage)
    files = [pathlib.Path(p) for p in paths] or sorted(pathlib.Path("charmc/src").rglob("*.charmi"))
    for path in files:
        text = path.read_text()
        total = 0
        for pattern, replacement in subs:
            text, n = pattern.subn(replacement, text)
            total += n
        if total:
            path.write_text(text)
            print(f"{path}: {total}")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in STAGES:
        sys.exit(f"usage: sema_body_owners.py {{{'|'.join(STAGES)}}} [FILE...]")
    main(sys.argv[1], sys.argv[2:])
