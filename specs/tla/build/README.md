# Build cache

`BuildCache.tla`: concurrent writers of one entry and its readers (charmc/src/build/buildcache.charmi).

| Spec | Code |
|---|---|
| `Create`, `Write`, `Rename` | `write_atomic`: `File.create(path.tmp-<pid>)`, `write_all(a)`, `write_all(b)`, `rename` |
| `TmpOf`, `SharedTmp` | the temporary name: one per process; threads of one process share it |
| `Read` | `load_in` / `open_entry`: the header's sha256 of the body must match, else a miss |

Checked: `HitsWhole` (a hit is always one writer's whole entry) with processes (`_procs`, also `EntryWhole`) and
with threads (`_threads`).  A toolchain change is a new `compiler_id`, part of every key: a stale entry is a
different key, not a stale read (the memo is keyed on the executable's path, inode, size, mtime and ctime).  The
remote (`remotecache.put_file`) names its temporary by writer and 64 random bits and `adopt` re-checks
`open_entry`, so the same holds there.

`BuildCache.threads-torn.cfg` (fails by design): two threads of one charmc storing the same key share
`path.tmp-<pid>` and can rename a torn file into place; the digest turns it into a miss.  No caller stores one key
from two threads today (codegen partitions have distinct keys), so this is spec-only.
