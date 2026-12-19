---- MODULE Lifecycle ----
\* The machine-wide build daemon's start/connect/stop protocol (docs/design/agent-lsp-cli.md "Build daemon";
\* compiler/ has no daemon yet: the protocol its client and server must keep).  Clients connect; on refusal they take the start lock,
\* re-check, remove a stale socket file and spawn a daemon, then wait for its ready line.  A stopper asks the
\* daemon to stop; it drains, then unlinks its socket under the same lock.  A daemon may crash at any time.
EXTENDS Naturals, FiniteSets

CONSTANTS Clients, Retries, MaxSpawns

VARIABLES
    procs,      \* daemon processes alive: a set of ids
    nextId,     \* next daemon id (spawn counter)
    bound,      \* the id whose listening socket is at the path, or 0
    file,       \* a socket file exists at the path
    accepting,  \* the bound daemon accepts requests (not stopping)
    lock,       \* holder of <sock>.lock: a client, "d" + id for a daemon, or "none"
    pc,         \* client state
    tries,      \* client retries left
    inflight,   \* clients whose request the daemon holds: [client -> daemon id]
    unlinkedLive \* history: a client removed the socket file of a live daemon

vars == <<procs, nextId, bound, file, accepting, lock, pc, tries, inflight, unlinkedLive>>

Init ==
    /\ procs = {} /\ nextId = 1 /\ bound = 0 /\ file = FALSE /\ accepting = FALSE
    /\ lock = "none" /\ pc = [c \in Clients |-> "idle"] /\ tries = [c \in Clients |-> Retries]
    /\ inflight = [c \in Clients |-> 0] /\ unlinkedLive = FALSE

Live(d) == d \in procs

\* connect(): a live, accepting daemon takes the request; anything else is a refusal.
Connect(c) ==
    /\ pc[c] = "idle"
    /\ IF bound # 0 /\ Live(bound) /\ accepting
       THEN /\ pc' = [pc EXCEPT ![c] = "sent"] /\ inflight' = [inflight EXCEPT ![c] = bound]
            /\ UNCHANGED tries
       ELSE IF tries[c] = 0
            THEN /\ pc' = [pc EXCEPT ![c] = "oneshot"] /\ UNCHANGED <<inflight, tries>>
            ELSE /\ pc' = [pc EXCEPT ![c] = "wantlock"] /\ tries' = [tries EXCEPT ![c] = @ - 1]
                 /\ UNCHANGED inflight
    /\ UNCHANGED <<procs, nextId, bound, file, accepting, lock, unlinkedLive>>

TakeLock(c) ==
    /\ pc[c] = "wantlock" /\ lock = "none"
    /\ lock' = c /\ pc' = [pc EXCEPT ![c] = "locked"]
    /\ UNCHANGED <<procs, nextId, bound, file, accepting, tries, inflight, unlinkedLive>>

\* Under the lock: connect again; a live daemon (accepting or stopping) wins, release and retry.  Otherwise the
\* file (if any) is stale: remove it and spawn.
Recheck(c) ==
    /\ pc[c] = "locked"
    /\ IF bound # 0 /\ Live(bound)
       THEN /\ lock' = "none" /\ pc' = [pc EXCEPT ![c] = "idle"]
            /\ UNCHANGED <<procs, nextId, file, unlinkedLive>>
       ELSE IF nextId > MaxSpawns
            THEN /\ lock' = "none" /\ pc' = [pc EXCEPT ![c] = "oneshot"]
                 /\ UNCHANGED <<procs, nextId, file, unlinkedLive>>
            ELSE /\ unlinkedLive' = (unlinkedLive \/ (file /\ bound # 0 /\ Live(bound)))
                 /\ file' = FALSE
                 /\ procs' = procs \cup {nextId} /\ nextId' = nextId + 1
                 /\ pc' = [pc EXCEPT ![c] = "waitready"] /\ UNCHANGED lock
    /\ UNCHANGED <<bound, accepting, tries, inflight>>

\* The spawned daemon binds (the path is free: the spawner holds the lock) and writes its ready line; the
\* spawner reads it, releases the lock and connects.  A bind failure is an exit.
Ready(c) ==
    /\ pc[c] = "waitready" /\ lock = c
    /\ LET d == nextId - 1 IN
       IF Live(d) /\ ~file
       THEN /\ bound' = d /\ file' = TRUE /\ accepting' = TRUE /\ UNCHANGED procs
       ELSE /\ procs' = procs \ {d} /\ UNCHANGED <<bound, file, accepting>>
    /\ lock' = "none" /\ pc' = [pc EXCEPT ![c] = "idle"]
    /\ UNCHANGED <<nextId, tries, inflight, unlinkedLive>>

\* The daemon answers a request; a dead daemon's clients see EOF and retry.
Serve(c) ==
    /\ pc[c] = "sent"
    /\ IF Live(inflight[c])
       THEN pc' = [pc EXCEPT ![c] = "done"]
       ELSE pc' = [pc EXCEPT ![c] = "idle"]
    /\ inflight' = [inflight EXCEPT ![c] = 0]
    /\ UNCHANGED <<procs, nextId, bound, file, accepting, lock, tries, unlinkedLive>>

\* `charmi daemon stop`: the daemon stops accepting.
Stop ==
    /\ bound # 0 /\ Live(bound) /\ accepting
    /\ accepting' = FALSE
    /\ UNCHANGED <<procs, nextId, bound, file, lock, pc, tries, inflight, unlinkedLive>>

\* Drained, the stopping daemon takes the lock, unlinks its socket and exits.
Shutdown ==
    /\ bound # 0 /\ Live(bound) /\ ~accepting /\ lock = "none"
    /\ \A c \in Clients : inflight[c] # bound
    /\ procs' = procs \ {bound} /\ bound' = 0 /\ file' = FALSE
    /\ UNCHANGED <<nextId, accepting, lock, pc, tries, inflight, unlinkedLive>>

\* A crash (OOM kill, SIGKILL): the socket file stays behind, stale.
Crash(d) ==
    /\ Live(d)
    /\ procs' = procs \ {d}
    /\ bound' = IF bound = d THEN 0 ELSE bound
    /\ accepting' = IF bound = d THEN FALSE ELSE accepting
    /\ UNCHANGED <<nextId, file, lock, pc, tries, inflight, unlinkedLive>>

Done == /\ \A c \in Clients : pc[c] \in {"done", "oneshot"} /\ UNCHANGED vars

Next ==
    \/ \E c \in Clients : Connect(c) \/ TakeLock(c) \/ Recheck(c) \/ Ready(c) \/ Serve(c)
    \/ Stop \/ Shutdown \/ \E d \in procs : Crash(d)
    \/ Done

Spec == Init /\ [][Next]_vars

\* At most one daemon is bound or about to bind: a second process never serves beside the first.
OneServing == Cardinality({d \in procs : d = bound} \cup {d \in procs : \E c \in Clients : pc[c] = "waitready" /\ d = nextId - 1}) <= 1
NoUnlinkLive == ~unlinkedLive
TypeOK == lock \in Clients \cup {"none"}
====
