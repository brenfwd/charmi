# A closure's inferred error set belongs to the check of its enclosing function

A closure literal written `!T` (or, once inferred, any closure whose body raises) has an inferred error set whose
sources are recorded by the check of the function the literal is written in, not by a query of its own: rustc
type-checks a closure inside its enclosing function's `typeck` for the same reason.  While that check runs,
the closure's members are read from its ledger (`ErrorLedger.closure_raised` / `closure_callees`), and any
question about a set that flows from the closure (the set of a generic function the closure is passed to, and
the sets of the closures that function wraps it in) is answered without asking for the running check again:
`facts.set_runs_check` follows a closure's callees as `error_set.own_sources` does, so such a set reads as
not known yet (empty) during the check, and as its full members after it.  Before, the walk read the
enclosing function's callees instead of the closure's, missed the cycle and asked for the set; its recovery
then asked for the running check (an internal error; `tests/run/closure_set_through_generic.charmi`).
