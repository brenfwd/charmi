# web.Rooms slot reuse and wake-ups (security)

`Rooms.tla` models `pkg/web/src/sockets.charmi` `Rooms` / `Seat`: member slots are reused by the
next user who joins, each slot has a frame queue and a capacity-1 bell, broadcasts queue frames
under the table lock, a full queue drops its member, and `shut` drops everyone.  The question:
can a frame queued for one user reach the next user of the same slot, and can a queued frame be
stranded by a lost wake-up?

| Spec action | Code |
|---|---|
| `TakeSlot(m)` | `sockets.charmi:759-774` `take_slot` (`free_slot` 981-987, queue cleared, `dropped` reset) |
| `Drain(m)` | `sockets.charmi:705-711` `join`: `drain(&sig.bell)` after the lock is released |
| `WriteQueued(m)` | `sockets.charmi:1151-1155` `write_queued` -> `take_queue` 841-847 |
| `Rung(m)` | `sockets.charmi:1090-1104` `Seat.recv` waiting in `sock.next(Some(bell))` |
| `ClientGone(m)` | the client closes (`.Closed`) or the handler stops reading |
| `Leave(m)` | `sockets.charmi:1134-1139` `Seat.leave` -> `Table.leave` 959-967 (queue cleared) |
| `Broadcast` | `sockets.charmi:778-817` `queue_message` (overflow -> `dropped`, queue cleared; `ring`) |
| `Shut` | `sockets.charmi:733-743` `shut` |

| Model | Checks | Result |
|---|---|---|
| `MCRooms_reuse.cfg` (1 slot, 2 users, 3 joins) | `NoCrossDelivery` | OK, 10,840 states, depth 21 |
| `MCRooms_wake.cfg` (2 slots, fair members) | `NoCrossDelivery`, `NoStrandedFrame` (liveness) | OK, 77,700 states, depth 23 |

`NoCrossDelivery` holds because both `take_slot` and `Table.leave` clear the queue under the lock.
`NoStrandedFrame` holds although `join` drains the bell after `take_slot` (a broadcast in between
loses its ring): `Seat.recv` writes the queue before it waits.  Teeth: drop the queue clear from
both `TakeSlot` and `Leave` and `NoCrossDelivery` fails; make `Rung` fire before `WriteQueued`
(wait first) and `NoStrandedFrame` fails.

`NoStrandedFrame` is stated on `owed` (frames queued for a member's *current* seat): a frame
queued for an earlier seat that was dropped on overflow or left is not owed to the next seat.
