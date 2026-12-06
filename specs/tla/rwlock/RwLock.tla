-------------------------------- MODULE RwLock --------------------------------
(***************************************************************************)
(* std.sync RwLock(T) (std/sync.charmi read, write, ReadGuard.unlock,     *)
(* WriteGuard.unlock): one futex state word holding a reader count, the   *)
(* WRITER bit and the WAITING bit (writer-preferring).  Each thread is a  *)
(* reader or a writer and takes and releases the lock `Rounds` times.     *)
(* A load and the compare-and-swap or futex_wait after it are separate    *)
(* steps, so other threads interleave between them.                       *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS Readers, Writers, Rounds

Threads == Readers \cup Writers

VARIABLES rd, wr, wt,       \* the state word: READERS, WRITER, WAITING
          pc, snap, sleeping, done

vars == <<rd, wr, wt, pc, snap, sleeping, done>>

Word == [r : 0..Cardinality(Readers), w : BOOLEAN, q : BOOLEAN]
Now  == [r |-> rd, w |-> wr, q |-> wt]

Init == /\ rd = 0 /\ wr = FALSE /\ wt = FALSE
        /\ pc = [t \in Threads |-> "load"]
        /\ snap = [t \in Threads |-> [r |-> 0, w |-> FALSE, q |-> FALSE]]
        /\ sleeping = {} /\ done = [t \in Threads |-> 0]

Go(t, l) == pc' = [pc EXCEPT ![t] = l]

\* `let s = atomic_load(w)` at the top of both loops.
Load(t) == /\ pc[t] = "load"
           /\ snap' = [snap EXCEPT ![t] = Now]
           /\ Go(t, IF t \in Readers THEN "rcas" ELSE "wcas")
           /\ UNCHANGED <<rd, wr, wt, sleeping, done>>

\* futex_wait(w, s): blocks only while the word still equals s.
FutexWait(t) == IF Now = snap[t]
                THEN sleeping' = sleeping \cup {t} /\ Go(t, "sleep")
                ELSE UNCHANGED sleeping /\ Go(t, "load")

\* read(): no WRITER|WAITING -> cmpxchg(s, s+1); else futex_wait(w, s).
ReadStep(t) ==
    /\ pc[t] = "rcas"
    /\ IF ~snap[t].w /\ ~snap[t].q
       THEN /\ IF Now = snap[t] THEN rd' = rd + 1 /\ Go(t, "held") ELSE UNCHANGED rd /\ Go(t, "load")
            /\ UNCHANGED sleeping
       ELSE UNCHANGED rd /\ FutexWait(t)
    /\ UNCHANGED <<wr, wt, snap, done>>

\* write(): no READERS|WRITER -> cmpxchg(s, s|WRITER); no WAITING -> cmpxchg(s, s|WAITING), look
\* again; else futex_wait(w, s).
WriteStep(t) ==
    /\ pc[t] = "wcas"
    /\ IF snap[t].r = 0 /\ ~snap[t].w
       THEN /\ IF Now = snap[t] THEN wr' = TRUE /\ Go(t, "held") ELSE UNCHANGED wr /\ Go(t, "load")
            /\ UNCHANGED <<wt, sleeping>>
       ELSE IF ~snap[t].q
       THEN /\ IF Now = snap[t] THEN wt' = TRUE ELSE UNCHANGED wt
            /\ Go(t, "load") /\ UNCHANGED <<wr, sleeping>>
       ELSE UNCHANGED <<wr, wt>> /\ FutexWait(t)
    /\ UNCHANGED <<rd, snap, done>>

\* Woken by futex_wake only (no spurious wake-ups: a lost one deadlocks).
Woke(t) == /\ pc[t] = "sleep" /\ t \notin sleeping
           /\ Go(t, "load") /\ UNCHANGED <<rd, wr, wt, snap, sleeping, done>>

Next_(t) == pc' = [pc EXCEPT ![t] = IF done[t] + 1 = Rounds THEN "end" ELSE "load"]

\* ReadGuard.unlock: s = atomic_sub(w, 1); last reader with WAITING -> futex_wake(all).
ReadUnlock(t) ==
    /\ pc[t] = "held" /\ t \in Readers
    /\ rd' = rd - 1
    /\ sleeping' = IF rd - 1 = 0 /\ wt THEN {} ELSE sleeping
    /\ done' = [done EXCEPT ![t] = @ + 1] /\ Next_(t)
    /\ UNCHANGED <<wr, wt, snap>>

\* WriteGuard.unlock: atomic_swap(w, 0); futex_wake(all).
WriteUnlock(t) ==
    /\ pc[t] = "held" /\ t \in Writers
    /\ rd' = 0 /\ wr' = FALSE /\ wt' = FALSE /\ sleeping' = {}
    /\ done' = [done EXCEPT ![t] = @ + 1] /\ Next_(t)
    /\ UNCHANGED snap

Finished == /\ \A t \in Threads : pc[t] = "end"
            /\ UNCHANGED vars

Step(t) == Load(t) \/ ReadStep(t) \/ WriteStep(t) \/ Woke(t) \/ ReadUnlock(t) \/ WriteUnlock(t)

Next == (\E t \in Threads : Step(t)) \/ Finished

Spec == Init /\ [][Next]_vars /\ \A t \in Threads : WF_vars(Step(t))

TypeOK == Now \in Word /\ sleeping \subseteq Threads

Holders(S) == {t \in S : pc[t] = "held"}
\* A writer excludes everyone; the word counts the readers that hold it.
Exclusion == /\ Cardinality(Holders(Writers)) <= 1
             /\ Holders(Writers) # {} => Holders(Readers) = {}
             /\ rd = Cardinality(Holders(Readers))
             /\ wr = (Holders(Writers) # {})

\* Every thread finishes its rounds (fair scheduling, no lost wake-up, no starvation).
AllFinish == <>(\A t \in Threads : pc[t] = "end")
\* Each waiting writer eventually gets the lock.
WriterProgress == \A t \in Writers : (pc[t] = "wcas") ~> (pc[t] \in {"held", "end"})
=============================================================================
