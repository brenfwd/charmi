---- MODULE MCScheduler ----
EXTENDS Scheduler
\* r1, r2 interactive (`code hover`), r3 batch (`build`).
MCClass == [r \in Requests |-> IF r = "r3" THEN "b" ELSE "i"]
====
