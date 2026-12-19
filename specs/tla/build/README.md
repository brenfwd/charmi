# Build cache

`BuildCache.tla`: concurrent writers of one entry and its readers (compiler/src/driver/cache/store.charmi).

| Spec | Code |
|---|---|
| `Create`, `Write`, `Rename` | `Store.write_entry`: `<entry>.<nonce>.tmp`, the header and payload, `rename` |
| `TmpOf`, `SharedTmp` | the temporary name: the nonce comes from the driver's clock, so two writers on one clock tick share it |
| `Read` | `Store.get` / `payload_of`: magic, kind, key, length and the `base.hash` checksum must match, else a miss |

Checked: `HitsWhole` (a hit is always one writer's whole entry) with processes (`_procs`, also `EntryWhole`) and
with threads (`_threads`).  A toolchain change is a new compiler identity (the hash of the executable, `driver.build.caching`),
part of every key: a stale entry is a different key, not a stale read.

`BuildCache.threads-torn.cfg` (fails by design): two writers storing the same key on one clock tick share
`<entry>.<nonce>.tmp` and can rename a torn file into place; the checksum turns it into a miss.  No caller stores one key
from two threads today (codegen partitions have distinct keys), so this is spec-only.
