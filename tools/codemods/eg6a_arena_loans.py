"""EG6a, first batch: the borrow checker's loan table `Fc.loans` is a `List(Loan)` indexed by `lid.raw() as usize`
and sized by `LoanId.try_from(k.loans.len())`; it becomes `Arena(Loan, LoanId)` (`get(lid)`, `next_id()`).
Run: ./x py tools/codemods/eg6a_arena_loans.py   (one transaction; re-runnable only on a clean checkout, a miss
fails loudly and writes nothing; after a merge conflict in these files take theirs and re-run)."""
BF = "charmc/src/borrow_fn.charmi"
ES = "charmc/src/borrow_fn/escape.charmi"

sub(BF, "import std.collections.List\n", "import std.collections.Arena\nimport std.collections.List\n")
sub(BF, "pub mut loans: List(Loan),", "pub mut loans: Arena(Loan, LoanId),")
sub(BF, "loans: List(Loan).init(alloc),", "loans: Arena(Loan, LoanId).init(alloc),")
sub(BF, "Ok(*k.loans.get(lid.raw() as usize)?)", "Ok(*k.loans.get(lid)?)")
sub(BF, "match k.loans.get(lid.raw() as usize) {", "match k.loans.get(lid) {")
sub(BF, "let lid = LoanId.try_from(k.loans.len())?", "let lid = k.loans.next_id()?", n=2)
sub(ES, "let fl = LoanId.try_from(k.loans.len())?", "let fl = k.loans.next_id()?")
