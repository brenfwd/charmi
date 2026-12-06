# RwLock (std.sync)

`RwLock.tla` models `RwLock(T)` in std/sync.charmi (`read`, `write`, `ReadGuard.unlock`, `WriteGuard.unlock`):
one futex word (reader count, WRITER, WAITING bit). Loads, CAS and futex_wait are separate steps.

| Action | Code |
|---|---|
| Load | `atomic_load` at the top of the read/write loops |
| ReadStep | `read`: cmpxchg(s, s+1) or futex_wait |
| WriteStep | `write`: cmpxchg(s, s\|WRITER), set WAITING, or futex_wait |
| ReadUnlock | `ReadGuard.unlock`: last reader with WAITING wakes all |
| WriteUnlock | `WriteGuard.unlock`: swap 0, wake all |

Not modelled: the READERS saturation yield, try_read/try_write.

Result (`MCRwLock_two_two.cfg`: 2 readers, 2 writers, 2 rounds): 565,893 distinct states, depth 29, no error.
Checked: TypeOK, Exclusion (writer excludes all, count matches holders), AllFinish and WriterProgress
(liveness under weak fairness, so no lost wake-up and no writer starvation). No bug found.
Run: `./x tla check specs/tla/rwlock/MCRwLock.tla --workers 2 --heap 2g`.
