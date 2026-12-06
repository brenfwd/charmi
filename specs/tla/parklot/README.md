# The parking lot (std/sys.charmi)

`ParkLot.tla`: `park_ready` (first user makes the buckets), `park_wait` (lock bucket, re-read the word, sleep on
the condition only if unchanged) and `park_wake` (waker stores the word first, then lock, broadcast, unlock), with
every word in ONE bucket (worst collision) and optional timed waiters that leave the condition alone.
Checked: `AllDone` (every waiter sees its word set under weak fairness): `MCParkLot_three` 109,868 states (15 s),
`MCParkLot_timed` 3,346.  A mutant that sleeps without the re-check violates it.  No bug found.
There is no `Once` type in std (grep finds none), and Mutex is the futex `lock_word` (specs/tla/lock); the pool's
epoch word is specs/tla/sync/PoolScope.tla.  Run: `./x tla check specs/tla/parklot/MCParkLot.tla --workers 2 --heap 2g`.
