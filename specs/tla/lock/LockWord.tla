------------------------------- MODULE LockWord -------------------------------
(***************************************************************************)
(* The futex lock word behind every channel and Waiter list               *)
(* (std/sys.charmi lock_word, try_lock_word, unlock_word; 0 free, 1 held, *)
(* 2 held with waiters).  Each thread locks, holds, unlocks, `Rounds`     *)
(* times.  The spin loop is a bounded number of retried compare-and-swaps.*)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS Threads, Rounds, Spins

VARIABLES w, pc, c, spins, sleeping, done

vars == <<w, pc, c, spins, sleeping, done>>

Init == /\ w = 0 /\ pc = [t \in Threads |-> "cas"] /\ c = [t \in Threads |-> 0]
        /\ spins = [t \in Threads |-> 0] /\ sleeping = {} /\ done = [t \in Threads |-> 0]

Set(t, l) == pc' = [pc EXCEPT ![t] = l]

\* atomic_cmpxchg(w, 0, 1): held, or spin.
Cas(t) == /\ pc[t] = "cas"
          /\ c' = [c EXCEPT ![t] = w]
          /\ IF w = 0 THEN w' = 1 /\ Set(t, "held") ELSE UNCHANGED w /\ Set(t, "spin")
          /\ UNCHANGED <<spins, sleeping, done>>

\* while spins < 100: a load that sees 0 retries the compare-and-swap.
Spin(t) == /\ pc[t] = "spin"
           /\ IF spins[t] < Spins
              THEN /\ spins' = [spins EXCEPT ![t] = @ + 1]
                   /\ IF w = 0 THEN /\ w' = 1 /\ c' = [c EXCEPT ![t] = 0] /\ Set(t, "held")
                      ELSE UNCHANGED <<w, c>> /\ Set(t, "spin")
              ELSE UNCHANGED <<w, c, spins>> /\ Set(t, "swap")
           /\ UNCHANGED <<sleeping, done>>

\* if c != 2 { c = swap(w, 2) }
Swap(t) == /\ pc[t] = "swap"
           /\ IF c[t] # 2 THEN /\ c' = [c EXCEPT ![t] = w] /\ w' = 2
              ELSE UNCHANGED <<w, c>>
           /\ Set(t, "loop")
           /\ UNCHANGED <<spins, sleeping, done>>

\* while c != 0 { futex_wait(w, 2); c = swap(w, 2) }
Loop(t) == /\ pc[t] = "loop"
           /\ IF c[t] = 0 THEN Set(t, "held") /\ UNCHANGED sleeping
              ELSE IF w = 2 THEN sleeping' = sleeping \cup {t} /\ Set(t, "sleep")   \* futex_wait blocks
              ELSE Set(t, "reswap") /\ UNCHANGED sleeping                           \* EAGAIN
           /\ UNCHANGED <<w, c, spins, done>>

\* Woken (by futex_wake only: no spurious wake-ups, so a lost one deadlocks).
Woke(t) == /\ pc[t] = "sleep" /\ t \notin sleeping
           /\ Set(t, "reswap") /\ UNCHANGED <<w, c, spins, sleeping, done>>

Reswap(t) == /\ pc[t] = "reswap"
             /\ c' = [c EXCEPT ![t] = w] /\ w' = 2 /\ Set(t, "loop")
             /\ UNCHANGED <<spins, sleeping, done>>

\* unlock_word: if swap(w, 0) == 2 { futex_wake(w, 1) }
Unlock(t) == /\ pc[t] = "held"
             /\ w' = 0
             /\ IF w = 2 /\ sleeping # {}
                THEN \E s \in sleeping : sleeping' = sleeping \ {s}
                ELSE UNCHANGED sleeping
             /\ done' = [done EXCEPT ![t] = @ + 1]
             /\ pc' = [pc EXCEPT ![t] = IF done[t] + 1 = Rounds THEN "end" ELSE "cas"]
             /\ spins' = [spins EXCEPT ![t] = 0] /\ c' = [c EXCEPT ![t] = 0]

Finished == /\ \A t \in Threads : pc[t] = "end"
            /\ UNCHANGED vars

Next == \/ \E t \in Threads : Cas(t) \/ Spin(t) \/ Swap(t) \/ Loop(t) \/ Woke(t) \/ Reswap(t) \/ Unlock(t)
        \/ Finished
Spec == Init /\ [][Next]_vars

\* Liveness (the _deep model): each thread's steps are weakly fair, so a thread
\* asleep in futex_wait wakes only if an unlock woke it; a lost wake-up leaves it asleep.
Thread(t) == Cas(t) \/ Spin(t) \/ Swap(t) \/ Loop(t) \/ Woke(t) \/ Reswap(t) \/ Unlock(t)
LiveSpec == Spec /\ \A t \in Threads : WF_vars(Thread(t))
AllFinish == <>(\A t \in Threads : pc[t] = "end")
NoSleeperLeft == (\A t \in Threads : pc[t] = "end") => sleeping = {}

MutualExclusion == Cardinality({t \in Threads : pc[t] = "held"}) <= 1
=============================================================================
