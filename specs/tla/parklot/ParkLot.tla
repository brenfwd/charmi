---- MODULE ParkLot ----
\* The parking lot behind futex_wait / futex_wake (std/sys.charmi park_ready, park_wait, park_wake): one bucket
\* (mutex + condition) shared by several words (the worst hash collision), a waiter per word that sleeps while
\* its word is 0, a waker per word that sets it to 1 and broadcasts.  The first user makes the buckets (park_ready).
EXTENDS Naturals, FiniteSets

CONSTANTS Words, Timed   \* Timed: waiters whose futex_wait has a timeout (may leave the condition at any time)
VARIABLES ready, maker,        \* park_ready: 0 not made, 1 being made, 2 ready; the thread making it
          word, mtx,           \* word values; the bucket mutex holder (Nobody or a thread)
          pcw, pcK,            \* waiter pc per word; waker pc per word
          inCond, signaled     \* waiters sleeping on the condition; those a broadcast released

Nobody == <<"-", "-">>
Waiters == {<<"w", x>> : x \in Words}
Wakers == {<<"k", x>> : x \in Words}
vars == <<ready, maker, word, mtx, pcw, pcK, inCond, signaled>>

Init == /\ ready = 0 /\ maker = Nobody /\ word = [x \in Words |-> 0] /\ mtx = Nobody
        /\ pcw = [x \in Words |-> "ready?"] /\ pcK = [x \in Words |-> "set"]
        /\ inCond = {} /\ signaled = {}

\* park_ready (waiter and waker call it first): cmpxchg 0->1 makes the buckets, the others spin until 2.
WaiterReady(x) == /\ pcw[x] = "ready?"
    /\ \/ /\ ready = 2 /\ pcw' = [pcw EXCEPT ![x] = "lock"] /\ UNCHANGED <<ready, maker>>
       \/ /\ ready = 0 /\ ready' = 1 /\ maker' = <<"w", x>> /\ UNCHANGED pcw
       \/ /\ ready = 1 /\ maker = <<"w", x>> /\ ready' = 2 /\ pcw' = [pcw EXCEPT ![x] = "lock"] /\ UNCHANGED maker
    /\ UNCHANGED <<word, mtx, pcK, inCond, signaled>>

WakerReady(x) == /\ pcK[x] = "ready?"
    /\ \/ /\ ready = 2 /\ pcK' = [pcK EXCEPT ![x] = "lock"] /\ UNCHANGED <<ready, maker>>
       \/ /\ ready = 0 /\ ready' = 1 /\ maker' = <<"k", x>> /\ UNCHANGED pcK
       \/ /\ ready = 1 /\ maker = <<"k", x>> /\ ready' = 2 /\ pcK' = [pcK EXCEPT ![x] = "lock"] /\ UNCHANGED maker
    /\ UNCHANGED <<word, mtx, pcw, inCond, signaled>>

\* The waker first stores the word (no lock), then calls park_wake.
WakerSet(x) == /\ pcK[x] = "set" /\ word' = [word EXCEPT ![x] = 1] /\ pcK' = [pcK EXCEPT ![x] = "ready?"]
               /\ UNCHANGED <<ready, maker, mtx, pcw, inCond, signaled>>
WakerLock(x) == /\ pcK[x] = "lock" /\ mtx = Nobody /\ mtx' = <<"k", x>> /\ pcK' = [pcK EXCEPT ![x] = "bcast"]
                /\ UNCHANGED <<ready, maker, word, pcw, inCond, signaled>>
WakerBcast(x) == /\ pcK[x] = "bcast" /\ signaled' = signaled \cup inCond /\ inCond' = {}
                 /\ pcK' = [pcK EXCEPT ![x] = "unlock"] /\ UNCHANGED <<ready, maker, word, mtx, pcw>>
WakerUnlock(x) == /\ pcK[x] = "unlock" /\ mtx' = Nobody /\ pcK' = [pcK EXCEPT ![x] = "done"]
                  /\ UNCHANGED <<ready, maker, word, pcw, inCond, signaled>>

WaiterLock(x) == /\ pcw[x] = "lock" /\ mtx = Nobody /\ mtx' = <<"w", x>> /\ pcw' = [pcw EXCEPT ![x] = "check"]
                 /\ UNCHANGED <<ready, maker, word, pcK, inCond, signaled>>
\* Under the mutex: re-read the word; sleep on the condition (releasing the mutex) only if unchanged.
WaiterCheck(x) == /\ pcw[x] = "check"
    /\ \/ /\ word[x] = 0
          /\ inCond' = inCond \cup {x} /\ mtx' = Nobody /\ pcw' = [pcw EXCEPT ![x] = "sleep"]
       \/ /\ word[x] = 1
          /\ pcw' = [pcw EXCEPT ![x] = "unlock"] /\ UNCHANGED <<inCond, mtx>>
    /\ UNCHANGED <<ready, maker, word, pcK, signaled>>
\* A timed wait may also leave the condition by itself (timeout or spurious wake-up).
WaiterTimeout(x) == /\ x \in Timed /\ pcw[x] = "sleep" /\ x \in inCond
                    /\ inCond' = inCond \ {x} /\ signaled' = signaled \cup {x} /\ UNCHANGED <<ready, maker, word, mtx, pcw, pcK>>
\* Released by a broadcast: reacquire the mutex, then unlock and return (the caller re-checks the word).
WaiterReacquire(x) == /\ pcw[x] = "sleep" /\ x \in signaled /\ mtx = Nobody
    /\ mtx' = <<"w", x>> /\ signaled' = signaled \ {x} /\ pcw' = [pcw EXCEPT ![x] = "unlock"]
    /\ UNCHANGED <<ready, maker, word, pcK, inCond>>
WaiterUnlock(x) == /\ pcw[x] = "unlock" /\ mtx' = Nobody /\ pcw' = [pcw EXCEPT ![x] = "recheck"]
                   /\ UNCHANGED <<ready, maker, word, pcK, inCond, signaled>>
\* The caller's loop: the word is set -> done, else wait again.
WaiterRecheck(x) == /\ pcw[x] = "recheck"
    /\ pcw' = [pcw EXCEPT ![x] = IF word[x] = 1 THEN "done" ELSE "lock"]
    /\ UNCHANGED <<ready, maker, word, mtx, pcK, inCond, signaled>>

Next == \E x \in Words : WaiterReady(x) \/ WakerReady(x) \/ WakerSet(x) \/ WakerLock(x) \/ WakerBcast(x)
          \/ WakerUnlock(x) \/ WaiterLock(x) \/ WaiterCheck(x) \/ WaiterTimeout(x) \/ WaiterReacquire(x)
          \/ WaiterUnlock(x) \/ WaiterRecheck(x)
Fair == \A x \in Words : WF_vars(WaiterReady(x)) /\ WF_vars(WakerReady(x)) /\ WF_vars(WakerSet(x))
          /\ WF_vars(WakerLock(x)) /\ WF_vars(WakerBcast(x)) /\ WF_vars(WakerUnlock(x)) /\ WF_vars(WaiterLock(x))
          /\ WF_vars(WaiterCheck(x)) /\ WF_vars(WaiterReacquire(x)) /\ WF_vars(WaiterUnlock(x))
          /\ WF_vars(WaiterRecheck(x))
Spec == Init /\ [][Next]_vars /\ Fair

MutexOwner == mtx \in {Nobody} \cup Waiters \cup Wakers
\* Every waiter sees its word set (no lost wake-up, whatever the sharing of the bucket).
AllDone == \A x \in Words : <>(pcw[x] = "done")
====
