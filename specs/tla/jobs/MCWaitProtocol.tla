---------------------------- MODULE MCWaitProtocol ----------------------------
(* Small job graphs for WaitProtocol.tla; each MCWaitProtocol_*.cfg picks one. *)
EXTENDS WaitProtocol

S(k, x) == <<k, x>>
C(k, c, q) == <<k, c, q>>

\* r spawns a and b; a waits for b; b spawns c and waits for it; r waits for a and b (a scope's end).
ChainBody == [j \in {"r", "a", "b", "c"} |->
    CASE j = "r" -> <<S("spawn", "a"), S("spawn", "b"), S("wait", "a"), S("wait", "b")>>
      [] j = "a" -> <<S("wait", "b")>>
      [] j = "b" -> <<S("spawn", "c"), S("wait", "c")>>
      [] j = "c" -> <<>>]
ChainParent == [j \in {"r", "a", "b", "c"} |->
    CASE j = "r" -> None [] j = "a" -> "r" [] j = "b" -> "r" [] j = "c" -> "b"]

\* Two jobs want one query: a and b both wait for q, which spawns and waits for its own part p.
SharedBody == [j \in {"r", "a", "b", "q", "p"} |->
    CASE j = "r" -> <<S("spawn", "q"), S("spawn", "a"), S("spawn", "b"),
                      S("wait", "a"), S("wait", "b"), S("wait", "q")>>
      [] j = "a" -> <<S("wait", "q")>>
      [] j = "b" -> <<S("wait", "q")>>
      [] j = "q" -> <<S("spawn", "p"), S("wait", "p")>>
      [] j = "p" -> <<>>]
SharedParent == [j \in {"r", "a", "b", "q", "p"} |->
    CASE j = "r" -> None [] j = "p" -> "q" [] OTHER -> "r"]

\* A real cycle: x waits for y and y for x.
CycleBody == [j \in {"r", "x", "y"} |->
    CASE j = "r" -> <<S("spawn", "x"), S("spawn", "y"), S("wait", "x"), S("wait", "y")>>
      [] j = "x" -> <<S("wait", "y")>>
      [] j = "y" -> <<S("wait", "x")>>]
CycleParent == [j \in {"r", "x", "y"} |-> IF j = "r" THEN None ELSE "r"]

\* The first asker q computes a query inline (spawning and waiting for its part c); a asks too: it
\* makes a cell F for q lazily, installs it, re-checks, and waits.  q marks the query done and
\* completes what was installed.  Every interleaving of the two sides, q ending before F exists
\* included.
LazyBody == [j \in {"r", "q", "a", "c"} |->
    CASE j = "r" -> <<S("spawn", "q"), S("spawn", "a"), S("wait", "q"), S("wait", "a")>>
      [] j = "q" -> <<S("spawn", "c"), S("wait", "c"), S("setdone", "q"), S("completeall", "q")>>
      [] j = "a" -> <<C("lazy", "F", "q"), C("install", "F", "q"), C("recheck", "F", "q"), S("wait", "F")>>
      [] j = "c" -> <<>>]
LazyParent == [j \in {"r", "q", "a", "c"} |->
    CASE j = "r" -> None [] j = "c" -> "q" [] OTHER -> "r"]

\* A cycle through a cell: q waits for x, which asks for q's query.
LazyCycleBody == [j \in {"r", "q", "x"} |->
    CASE j = "r" -> <<S("spawn", "q"), S("wait", "q")>>
      [] j = "q" -> <<S("spawn", "x"), S("wait", "x"), S("setdone", "q"), S("completeall", "q")>>
      [] j = "x" -> <<C("lazy", "F", "q"), C("install", "F", "q"), C("recheck", "F", "q"), S("wait", "F")>>]
LazyCycleParent == [j \in {"r", "q", "x"} |->
    CASE j = "r" -> None [] j = "q" -> "r" [] OTHER -> "q"]

CycleReported == Ended => cycles # {}
==========================================================================
