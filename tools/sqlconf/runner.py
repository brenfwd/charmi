"""One corpus file end to end: oracle, program, compile (dropping records the checker refuses), run, compare."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass

from . import build, gen, oracle
from .cases import Case, parse_test
from .compare import rows_match
from .schema import Table, View, parse_create_table, parse_create_view
from .sqltext import add_aliases, result_names
from .status import FAIL, PASS, REJECTED, UNSUPPORTED, Result

MAX_ROUNDS = 6


def prepare(cases: list[Case]) -> list[Case]:
    """Name every computed column of a query (std.db.orm needs the names; both engines run the named text)."""
    for case in cases:
        if case.kind == "query":
            case.sql = add_aliases(case.sql)
    return cases


@dataclass
class FileRun:
    cases: list[Case]
    answers: dict[str, oracle.Answer]
    tables: list[Table]
    views: list[View]
    modes: dict[str, str]
    results: dict[str, Result]

    def settle(self, case: Case, message: str) -> None:
        """The checker refused `case`: right when SQLite refuses it too, otherwise a gap."""
        invalid = not self.answers[case.id].ok
        self.results[case.id] = Result(case.id, REJECTED if invalid else UNSUPPORTED, message)
        keep = case.kind == "statement" and not case.returns_rows and not invalid
        self.modes[case.id] = gen.FALLBACK if keep else gen.SKIPPED


def start(text: str, name: str) -> FileRun:
    cases = prepare(parse_test(text, name))
    run = FileRun(cases, oracle.run_file(cases), [], [], {}, {})
    for case in cases:
        answer = run.answers[case.id]
        answer.columns = result_names(case.sql, answer.columns)
        table = parse_create_table(case.sql) if case.is_create_table else None
        view = parse_create_view(case.sql, answer.view_columns) if case.is_create_view and answer.ok else None
        if table:
            run.tables.append(table)
            run.modes[case.id] = gen.SKIPPED
        elif view:
            run.views.append(view)
            run.modes[case.id] = gen.SKIPPED
        elif answer.ok and (case.is_create_table or case.is_create_view or (case.kind == "statement" and not case.returns_rows and not case.is_dml)):
            run.modes[case.id] = gen.FALLBACK
    return run


def compile_and_run(run: FileRun, charmi: list[str]) -> build.Outcome:
    """Build until the checker refuses nothing more, settling each refused record."""
    outcome = None
    for _ in range(MAX_ROUNDS):
        program = gen.generate(run.cases, run.answers, run.tables, run.modes, run.views)
        with tempfile.TemporaryDirectory(prefix="sqlconf-") as work:
            outcome = build.build_and_run(charmi, work, program.source)
        if not outcome.errors:
            return outcome
        by_id = {c.id: c for c in run.cases}
        for line, message in outcome.errors:
            cid = program.case_at(line)
            if cid is None:
                raise BuildBroken(message)
            run.settle(by_id[cid], message)
    raise BuildBroken("the checker still refuses records after %d rounds" % MAX_ROUNDS)


class BuildBroken(Exception):
    """A compile error outside any record (the schema or the harness): every unsettled record is a gap."""


def judge(run: FileRun, outcome: build.Outcome) -> None:
    for n, case in enumerate(run.cases, 1):
        if case.id in run.results or run.modes.get(case.id) in (gen.SKIPPED, gen.FALLBACK):
            continue  # settled already, or setup run through exec_sql
        answer = run.answers[case.id]
        if not answer.ok:
            run.results[case.id] = Result(case.id, FAIL, f"accepted, SQLite refuses it: {answer.error}")
        elif not case.returns_rows:
            run.results[case.id] = Result(case.id, PASS)
        elif n not in outcome.rows:
            tail = outcome.stderr.strip().split("\n")[-1] if outcome.stderr.strip() else "no rows printed"
            run.results[case.id] = Result(case.id, FAIL, tail)
        else:
            diff = rows_match(answer.columns, answer.rows, outcome.rows[n], case.sort)
            run.results[case.id] = Result(case.id, FAIL if diff else PASS, diff)


def run_file(text: str, name: str, charmi: list[str]) -> list[Result]:
    run = start(text, name)
    try:
        judge_after = compile_and_run(run, charmi)
        judge(run, judge_after)
    except BuildBroken as e:
        for case in run.cases:
            run.results.setdefault(case.id, Result(case.id, UNSUPPORTED, f"build: {e}"))
    return [run.results[c.id] for c in run.cases if c.id in run.results]
