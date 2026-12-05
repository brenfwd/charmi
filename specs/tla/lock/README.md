# The futex lock word

`LockWord.tla` models `lock_word` / `unlock_word` (std/sys.charmi; 0 free, 1 held, 2 held with waiters), the lock
under every channel, `WaitList` and `Select.delist_all`.

| Spec | Code |
|---|---|
| `Cas`, `Spin` | the first `atomic_cmpxchg(w, 0, 1)`; the spin loop (`Spins` stands for its 100 rounds) |
| `Swap`, `Loop`, `Reswap` | `if c != 2 { c = atomic_swap(w, 2) }`; `while c != 0 { futex_wait(w, 2); c = atomic_swap(w, 2) }` |
| `sleeping`, `Woke` | threads blocked in `futex_wait` (no spurious wake-ups: a lost one deadlocks) |
| `Unlock` | `unlock_word`: `atomic_swap(w, 0) == 2` -> `futex_wake(w, 1)` |

Checked: `MutualExclusion`, deadlock.  A mutant whose unlock wakes nobody deadlocks: the check has teeth.
Result (2026-12-05): `MCLockWord_three` (3 threads, 2 rounds) passes, 14k distinct states, 19 s.
