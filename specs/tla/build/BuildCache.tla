----------------------------- MODULE BuildCache -----------------------------
(***************************************************************************)
(* The local build cache's entry write and read (charmc/src/build/        *)
(* buildcache.charmi `store_in`/`write_atomic`, `load_in`/`open_entry`),  *)
(* with the remote's `adopt`.  Writers of the same key run at once:       *)
(* processes (each its own `path.tmp-<pid>`) or threads of one process   *)
(* (`SharedTmp`: one pid, one temporary name).  A file is a sequence of   *)
(* the chunks written to it; an entry is whole when it is exactly one     *)
(* writer's header + payload.  The toolchain changing is a new compiler   *)
(* id, which is part of every key (`compiler_id`), so a stale entry is    *)
(* another key and needs no model: one key, one toolchain here.           *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Writers, SharedTmp

NoFile == <<[w |-> "-", part |-> "absent"]>>   \* no such file
Whole(f, w) == f = <<[w |-> w, part |-> "hdr"], [w |-> w, part |-> "body"]>>
IsWhole(f) == \E w \in Writers : Whole(f, w)

VARIABLES
    tmp,      \* temporary name -> its content (a sequence of chunks), or NoFile
    entry,    \* the entry's content, or NoFile
    pc,       \* writer -> "create" | "hdr" | "body" | "rename" | "done"
    hits      \* contents a reader accepted (open_entry: the header's digest matches the body)

TmpOf(w) == IF SharedTmp THEN "t" ELSE w
Tmps == {TmpOf(w) : w \in Writers}
vars == <<tmp, entry, pc, hits>>

Init == tmp = [t \in Tmps |-> NoFile] /\ entry = NoFile /\ pc = [w \in Writers |-> "create"] /\ hits = {}

Create(w) ==   \* File.create: creates or truncates
    /\ pc[w] = "create" /\ tmp' = [tmp EXCEPT ![TmpOf(w)] = <<>>] /\ pc' = [pc EXCEPT ![w] = "hdr"]
    /\ UNCHANGED <<entry, hits>>

Write(w, part, next) ==   \* g.write_all(a) / write_all(b); fails (false) when the file was renamed away
    /\ pc[w] = part
    /\ IF tmp[TmpOf(w)] = NoFile
       THEN pc' = [pc EXCEPT ![w] = "done"] /\ UNCHANGED tmp
       ELSE /\ tmp' = [tmp EXCEPT ![TmpOf(w)] = Append(@, [w |-> w, part |-> part])]
            /\ pc' = [pc EXCEPT ![w] = next]
    /\ UNCHANGED <<entry, hits>>

Rename(w) ==   \* rename over the entry; a failed rename removes the temporary file
    /\ pc[w] = "rename"
    /\ IF tmp[TmpOf(w)] = NoFile THEN UNCHANGED entry ELSE entry' = tmp[TmpOf(w)]
    /\ tmp' = [tmp EXCEPT ![TmpOf(w)] = NoFile]
    /\ pc' = [pc EXCEPT ![w] = "done"]
    /\ UNCHANGED hits

Read ==   \* load_in: open_entry checks the header's digest of the body; a mismatch is a miss
    /\ entry # NoFile /\ IsWhole(entry) /\ entry \notin hits
    /\ hits' = hits \cup {entry}
    /\ UNCHANGED <<tmp, entry, pc>>

Next == \E w \in Writers : Create(w) \/ Write(w, "hdr", "body") \/ Write(w, "body", "rename") \/ Rename(w)
        \/ Read

Spec == Init /\ [][Next]_vars

\* Liveness (the _deep model): every writer finishes; once all have, a whole entry is in place
\* (with one temporary name per process).
Writer(w) == Create(w) \/ Write(w, "hdr", "body") \/ Write(w, "body", "rename") \/ Rename(w)
LiveSpec == Spec /\ \A w \in Writers : WF_vars(Writer(w))
WritersFinish == <>(\A w \in Writers : pc[w] = "done")
EntryLands == <>[](entry # NoFile /\ IsWhole(entry))

HitsWhole == \A h \in hits : IsWhole(h)                 \* a hit is one writer's whole entry
(* With one temporary name per process, the entry is always whole or absent (the reader's digest is then *)
(* never needed); with threads sharing it, a torn entry can be renamed into place and only the digest    *)
(* (a miss, then a rewrite) keeps it out of the build.                                                     *)
EntryWhole == entry = NoFile \/ IsWhole(entry)
=============================================================================
