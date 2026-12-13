---------------------------- MODULE MCWaitProtocol ----------------------------
(* Small job graphs for WaitProtocol.tla; each MCWaitProtocol_*.cfg picks one. *)
EXTENDS WaitProtocol

\* r spawns a and b; a waits for b; b spawns c and waits for it; r waits for a and b (a scope's end).
ChainBody == [j \in {"r", "a", "b", "c"} |->
    CASE j = "r" -> <<<<"spawn", "a">>, <<"spawn", "b">>, <<"wait", "a">>, <<"wait", "b">>>>
      [] j = "a" -> <<<<"wait", "b">>>>
      [] j = "b" -> <<<<"spawn", "c">>, <<"wait", "c">>>>
      [] j = "c" -> <<>>]
ChainParent == [j \in {"r", "a", "b", "c"} |->
    CASE j = "r" -> None [] j = "a" -> "r" [] j = "b" -> "r" [] j = "c" -> "b"]

\* Two jobs want one query: a and b both wait for q, which spawns and waits for its own part p.
SharedBody == [j \in {"r", "a", "b", "q", "p"} |->
    CASE j = "r" -> <<<<"spawn", "q">>, <<"spawn", "a">>, <<"spawn", "b">>,
                      <<"wait", "a">>, <<"wait", "b">>, <<"wait", "q">>>>
      [] j = "a" -> <<<<"wait", "q">>>>
      [] j = "b" -> <<<<"wait", "q">>>>
      [] j = "q" -> <<<<"spawn", "p">>, <<"wait", "p">>>>
      [] j = "p" -> <<>>]
SharedParent == [j \in {"r", "a", "b", "q", "p"} |->
    CASE j = "r" -> None [] j = "p" -> "q" [] OTHER -> "r"]

\* A real cycle: x waits for y and y for x.
CycleBody == [j \in {"r", "x", "y"} |->
    CASE j = "r" -> <<<<"spawn", "x">>, <<"spawn", "y">>, <<"wait", "x">>, <<"wait", "y">>>>
      [] j = "x" -> <<<<"wait", "y">>>>
      [] j = "y" -> <<<<"wait", "x">>>>]
CycleParent == [j \in {"r", "x", "y"} |-> IF j = "r" THEN None ELSE "r"]
CycleReported == Ended => cycles # {}
==========================================================================
