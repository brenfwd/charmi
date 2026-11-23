# The Minecraft server: a write-up (spec 11, Phase 6.1)

Phase 6.1 wrote an application in Charmi to see whether linear types, the no-panic rules and errors as values are
pleasant at application scale before self-hosting freezes the design.  The application is a Minecraft Java Edition
1.21.1 server (`examples/minecraft/`, std only, no `extern` of its own) and its load bots (`examples/minecraft/bot/`).
Slice 6.1a did the protocol, status and login; 6.1b configuration, play, the world, several players and the tick
thread; 6.1c the Anvil world files, the bots, the load and soak tests and this write-up.  The decisions are
docs/decisions.md D-401 .. D-423; the protocol as implemented is docs/minecraft-protocol.md.

This document proposes changes; it applies none.  Each pain point below is a `docs/backlog.md` line (slice `6.1c`)
or a proposed spec change, quoted in [Proposals](#proposals).

## The numbers

Measured on 2026-11-03 at the end of slice 6.1c.

### Lines

`wc -l` per module.  "Without tests" stops at the module's `// -- tests` line, where the `test` blocks begin (a
module without that line has its tests elsewhere, or none).

| Module | Lines | Without tests |
| --- | ---: | ---: |
| `src/main.charmi` | 387 | 387 |
| `src/mc/auth/offline.charmi` | 47 | 47 |
| `src/mc/auth/online.charmi` | 209 | 209 |
| `src/mc/auth/session.charmi` | 358 | 358 |
| `src/mc/game/tick.charmi` | 1,861 | 1,546 |
| `src/mc/nbt.charmi` | 1,004 | 613 |
| `src/mc/net/conn.charmi` | 946 | 656 |
| `src/mc/net/msg.charmi` | 405 | 354 |
| `src/mc/net/server.charmi` | 1,672 | 1,404 |
| `src/mc/proto/codec.charmi` | 729 | 515 |
| `src/mc/proto/ids.charmi` | 133 | 133 |
| `src/mc/proto/packets/configuration.charmi` | 256 | 157 |
| `src/mc/proto/packets/handshake.charmi` | 30 | 30 |
| `src/mc/proto/packets/login.charmi` | 104 | 104 |
| `src/mc/proto/packets/play.charmi` | 729 | 548 |
| `src/mc/proto/packets/status.charmi` | 52 | 52 |
| `src/mc/proto/reader.charmi` | 267 | 267 |
| `src/mc/proto/types.charmi` | 352 | 352 |
| `src/mc/proto/writer.charmi` | 192 | 192 |
| `src/mc/version.charmi` | 415 | 394 |
| `src/mc/world.charmi` | 879 | 732 |
| `src/mc/world/anvil.charmi` | 1,072 | 836 |
| `bot/src/bot/client.charmi` | 521 | 490 |
| `bot/src/bot/conn.charmi` | 422 | 345 |
| `bot/src/bot/main.charmi` | 243 | 204 |
| **total** (25 modules) | **13,285** | **10,925** |

Besides: `src/mc/data/registries.json` (338 lines, embedded and parsed at compile time), the independent Python
client and tests (`tests/minecraft/*.py`, 2,895 lines with `test_persist.py` and `test_load.py`), the soak script
(`scripts/soak.sh`, 96 lines).

### Counts

* **`unsafe`: 3, all in `mc.proto.codec`, none at run time.**  The checklist expected 0.  Two write into
  compile-time memory (`cat`, the `|`-joined path of type names the codec walks to refuse recursive packet types:
  `@comptime_alloc` memory is written through a raw pointer), one sits after a `@compile_error` in the branch of
  `drop` that a linear field which is not disposable would take (`unsafe { mem.leak(T, x) }`: the branch never
  runs, the build has failed, but the linear `x` must still be consumed).  Both are language gaps (backlog:
  comptime string concatenation; a consumer for unreachable linear values).
* **`errdefer`: 143** (server 136 including tests, bots 7).  New in 6.1c: 16 in mc.world.anvil, 6 in mc.world, 7 in
  the bots.
* **Disconnect paths.**  Every server connection ends in exactly one `Connection.disconnect` (two call sites: the
  end of the handler, which every state returns to with a `Reason` or a `ConnError`, and the handler's first act
  for a connection whose fiber could not be spawned; D-401).  Each bot ends both of its connections through
  `BotConn.disconnect` on the normal path and through `errdefer c.disconnect()` on every error exit (4 sites).
  Counted at run time: `connections: opened N, disconnected N` is equal in every test, the load test and the soak.
* **Linear types: 16 declared** -- `Connection`, `ServerKey`, `Profile`, `Prop`, `Document`, the NBT `Parser`, `Out`,
  `OutQueue`, `SectionStore`, `Chunk`, `World`, `Player`, `Game`, `anvil.Fresh`, `BotConn`, `Inbound` -- plus those
  linear by content: `ToTick`, `ToNet`, `PlayIn` (they carry lists), and std's handles (`fiber.Conn`, `Listener`,
  `JoinHandle`, `ScopedHandle`, `Scheduler`, `Child`, `Aes128Cfb8`, `RsaPrivateKey`, `File`, `List`, `Map`, `Slab`,
  `Box`, ...).
* **Hand-written decoders** (6.1a item 2: where a generated struct literal was not feasible).  Serverbound: Known
  Packs (`has_core`: a `Prefixed` of structs does not decode), the queued payload stash (`send_stash` reads the
  length prefixes it wrote), the frame and compression headers (`Connection.frame` / `unpack`), and `Position`'s
  bit fields.  Clientbound, in the bots (which reuse the server's packet structs only to *encode*): Status Pong, Set
  Compression, Keep Alive, Synchronize Player Position, the frame and compression headers (`Inbound.next`) -- 5.
  The world files are decoded by hand too (`mc.world.anvil`: the region header, the chunk NBT through mc.nbt's
  node list), as is mc.nbt itself (an explicit stack, D-406).
* **`??`, `.get(` and `checked_`: 236 sites** outside the `test` blocks.  The appendix lists every one with its
  kind; the kinds and their reasons:

| Kind | Sites | Reason |
| --- | ---: | --- |
| get-match | 59 | a `get` / `get_mut` whose `None` arm handles a stale key or a missing entry (a `match`, not a fallback) |
| error | 57 | the missing value is the error returned (`?? return Err(..)`): not a fallback |
| index | 32 | an index the loop condition keeps in range, but `get` / `slice` return `?T` (the range analysis does not see a bound through a `List` or a slice length): a never-taken fallback (`?? &0`, `?? ""`, `?? return`) |
| return | 25 | the missing value ends a `void` function early (`?? return`) -- mostly a player index that a kick removed |
| usage | 19 | a bad command-line value: a usage error (exit 2) |
| convert | 10 | a numeric conversion that cannot fail for the values that reach it (`i16.try_from(delta)` after a check that the delta is below 8 blocks; the range facts do not survive `try_from` / `truncate`, D-402): a never-taken fallback |
| time | 9 | an `Instant` / `Duration` overflow (centuries away): the fallback is "now" |
| loop | 8 | `?? break` / `?? continue` |
| none | 8 | `?? return None` in a `?T` function |
| float | 4 | a float-to-integer conversion: `None` for NaN, infinities and values out of range (the tick thread refuses non-finite moves first; a bot's own position is finite): 0 |
| default | 4 | a meaningful default (an unknown block written as air after `all_known` ruled it out; a kick reason missing after the queue went; a header word of a slot the length check already passed) |
| overflow | 1 | `max * 3` for a `BoundedStr(usize.MAX)`: saturates |

So 47 of the 236 (index, convert, float) are fallbacks that cannot be taken but that the compiler cannot prove
untaken; the other 189 handle a real absence.  None hides an error: an `E!T` cannot be `??`-ed (spec 5.1).

## Compile errors fought

The errors met while writing the code, with their cause and fix.  6.1a and 6.1b's are from their decisions; 6.1c's
were logged as they happened (19 in about 3,000 new lines, and one more the full ./ci.sh found in round 1).

| Slice | Code | Cause | Fix |
| --- | --- | --- | --- |
| 6.1a | B0101 | a local `Gpa` lent beside the `InboxSender` into main's inbox: a `String` made from it could be sent into the inbox, which outlives it (D-401) | allocate from the process allocator |
| 6.1a | B0102 | `fn decode(payload, alloc) P`: a value that views one parameter and holds strings of the other (D-402) | the allocator travels inside the one `Reader` parameter |
| 6.1a | I0002 | a method named `send` hides the reflection member `T.send` (D-404) | `send_packet` |
| 6.1a | L0001 | spec 9.6's `cipher: _` destructure drops a linear cipher (D-404; the spec now frees it) | destructure every field |
| 6.1a | B0102 | `fn parse_reply(alloc, text) Profile`: an owner built from a borrowed document keeps its loans (D-407) | `profile_of(&doc, &mut p)` fills a caller's value |
| 6.1a | B0001 | a slice field in the NBT parser tied its loans to the lists on every call (D-406) | the input travels as an argument |
| 6.1a | P0202 | `Deflater.init` built a 340 KiB state on the stack (D-408) | std's `Box.new_zeroed` |
| 6.1a | L0006 | `comptime W: Sink` pre-checks the generic with opaque linear field types (D-403) | `W` is a plain `type` |
| 6.1b | L0104 | the queued payloads moved out from under a `MutexGuard` kept the guard borrowed (D-415, before D-419) | a byte-by-byte copy, then `extend_from_slice` after D-419 |
| 6.1b | B0102 | the queues' `Mutex` in `Wait`: the session check's `Profile` "may borrow from `alloc` and `w`" (D-415) | a `KickTable` holding no allocation |
| 6.1b | B0001 | the `Mutex` in `Connection`: every `&mut List` argument of a method could be stored there (D-415) | kept out of `Connection` |
| 6.1b | B0102 | `fn copy(alloc, text) List(u8)`: the allocator object "enclosed" the text (D-419) | a compiler fix (allocator objects enclose nothing) |
| 6.1b | L0001 | a tuple `(ConnId, List(u8))` is not disposable, so its `List` cannot `deinit` (D-415) | a linear struct `Out` with a `deinit` |
| 6.1c | N0203 | `import std.io` and a helper `fn io(..)` in the same module | renamed the helper |
| 6.1c | T0006 | `for b in &ARRAY` yields the elements by value; `Some(*b)` | `Some(b)` |
| 6.1c | T0001 | `opt ?? Err(e)` in an `E!T` function (`??` wants the payload type) | a `match` |
| 6.1c | T0402 x4 | `usize as i32`, `usize as u32`, `u64 as f64`, `i64 as f64` | `truncate`; `u32 as f64`; `float.floor` |
| 6.1c | N0004 | `slice_mut` on a `[4096]u8` array | `let whole: []mut u8 = &mut buf` first |
| 6.1c | B0102 | `World.on_disk(alloc, disk)`: "may borrow from `alloc` and `disk`" | `use_disk(&mut self, ..)` |
| 6.1c | L0104 + B0101 x5 | a `String` name passed to `nbt.Writer.string` through a `&mut Writer` parameter: the writer holds a `&mut List(u8)` and is taken to keep the slice | the names became `const`s in mc.version (backlog) |
| 6.1c | B0101 | `doc.name_of(&p)` of a local `Node` outlived `p` | computed inside the arm where `p` lives |
| 6.1c | B0102 | `fn chunk_of_doc(doc, x, z, alloc) Chunk`: "may borrow from `doc` and `alloc`" | `fill_chunk(&doc, x, z, &mut chunk)` (the D-407 shape again) |
| 6.1c | P0101 | `which[slot] - 1` not proven free of overflow (the slot is non-zero there, by the `if`) | `-%` |
| 6.1c | L0001 | a test's `doc` not freed on a `?` exit | `errdefer doc.deinit()` |
| 6.1c | B0001 x6 | `World` held `?Disk { fs, dir: []u8, out }`: every `&mut self` method of `Game` taking a slice or a reference (the broadcast's `copy_to(t, bytes)` in a loop, ...) could store it in the slice field | the directory is the world's own `List(u8)` (backlog, repro) |
| 6.1c | L0004 | the fatal path discarded the tick thread's spawn hand-back with `Err(_)` | call the handed-back closure |
| 6.1c | T0001 | `&[0x18, 1, 2, 3]` is a `&[4]i32`, not a `[]u8` | `0x18u8` |
| 6.1c | L0001 x3 | an early `return Ok(false)` in a test helper holding three lists | a flag, one exit |
| 6.1c | L0001 | `report(..)?` in a loop while the bots' results list was live | the result discarded with `let _` (it only prints) |
| 6.1c | B0101 x4 | the run test saved a world whose map and regions came from the `Gpa` with a `FixedBuffer` allocator: a half-done save would have stored the buffer's lists in the map | a scratch world made from the one buffer (a real bug the checker caught) |
| 6.1c | P0202 | probing the bot's stack with an early build | 128 KiB per bot |
| 6.1c | P0202 | the full ./ci.sh's -O0 build of the bots: 192,848 bytes needed; `BotConn`'s inline 16 KiB read buffer was copied through the frames of `connect` (81 KiB) and `status_ping` (98 KiB) | the buffer from the allocator (a `List(u8)` freed by `disconnect`): 30,144 bytes at -O0, 23,840 at -O2 |

Most fixes took a minute; three cost real time: the B0001 cascade (the message points at six unrelated methods, not
at the field that caused it), the `Writer.string` L0104 (the checker's reason for thinking a copying method keeps its
argument is invisible), and the B0102 constructor shape, met for the third time.

## Where linearity and no-panic helped

**The error paths are closed by construction.**  Every connection, both on the server and in the bots, is a linear
value whose only consumer sends the goodbye, frees and closes.  A forgotten error path does not leak a socket: it
does not compile.  The bot's session is the shape the whole application uses:

```
fn session(n: &net.Net, opts: &Options, clock: &Clock, name: []u8, rng: &mut Rng,
           stats: &mut BotStats, alloc: Allocator) BotError!void {
    var c = BotConn.connect(n, opts.addr, alloc)?
    errdefer c.disconnect()
    var buf = List(u8).init(alloc)
    errdefer buf.deinit()
    login(&mut c, opts, clock, name, &mut buf)?
    configure(&mut c, opts, clock, &mut buf)?
    stats.joined = true
    play_loop(&mut c, opts, clock, rng, stats, name, &mut buf)?
    ...
    c.disconnect()
```

Without the `errdefer` the first `?` is L0001 (examples/rejected/mc_dropped_botconn.charmi; the same holds in a
match arm, a generic instance, a taken `comptime if` and a macro-made `?`, tests/reject/l0001_botconn_error_path.charmi).
The load test confirms what the compiler promised: after 10 bots for 20 s, `fibers 2 live, connections 0 open`, the
descriptor count back to its start, no leak line from either `--leak-check` binary; the hour-long soak the same (100 connections opened and
disconnected, both exit 0, no leak line).

**Bugs caught.**
* *A half-done save into the wrong allocator* (6.1c, run test): saving the main world with a `FixedBuffer`
  allocator to test the out-of-memory path is B0101 -- if the save succeeded for one region before failing, the map
  would hold a list from the buffer, which dies first.  That was a real bug in the test's first version.
* *Buffers on error paths* (6.1c): `save_region` holds four buffers and returns from five places; each buffer has
  its `errdefer` right after it is made.  A test that parsed a document and then failed a `?` without one, and a test
  helper returning early with three lists, were L0001 at once.
* *Views crossing threads* (6.1b, D-418): a chat message decoded as a view of the fiber's payload buffer put into a
  `ToTick` message is B0101 where the buffer dies (examples/rejected/mc_view_escape.charmi); the server copies it.
* *A local allocator lent to a thread* (6.1a, D-401) and *stores into memory a scoped thread borrows* (6.1a review,
  D-410, a soundness hole in 6d found by this application) -- both found by writing the server.

**No panics on malformed input.**  The fuzzer's 2,000 cases (6.1a/b) and 6.1c's corrupt regions are handled as
values: a region cut at any byte, a chunk with flipped zlib bytes, the wrong compression type, a length past its
sectors, an offset past the file, a valid zlib stream of an NBT that is not a chunk, a 10 MB zlib bomb -- each is a
`ChunkError`, logged, the chunk regenerated and saved again (tests/minecraft/test_persist.py).  The no-panic rules
made this the default: `slot_payload` cannot index past the region because indexing is `get(..) ?? return
Err(ChunkError.BadSlot)`, and `inflate` takes a `limit`:

```
pub fn slot_payload(region: []u8, slot: usize) ChunkError!?(usize, usize) {
    let loc = be_at(region, slot *% 4, 4) ?? return Err(ChunkError.BadSlot)
    if loc == 0 { return Ok(None) }
    let off = (loc >> 8) as usize
    let count = (loc & 255) as usize
    if off < 2 or count == 0 { return Err(ChunkError.BadSlot) }
```

**Range types.**  `block_index(x, y, z: Range(u32, 0, 16)) Range(usize, 0, 4096)` indexes a section's 4,096 cells
with no test (D-414); `palette_bits(n) Range(u32, 4, 13)` makes `64 / bits` and the shifts provable in the Anvil
packer.

## Where they hurt

* **Owner / worker splits and the B0102 constructor.**  A function that builds an owner from a borrowed input and an
  allocator cannot return it (B0102: "may borrow from `doc` and `alloc`").  Met three times (6.1a's `Profile`, the
  `Reader`, 6.1c's `Chunk`); each time the fix is to fill a caller's value through `&mut`.  It works but reads
  backwards, and it is the most common design-bending error of the application (backlog; proposal 1).
* **Copying methods taken to keep their arguments.**  `nbt.Writer.string(name, s)` copies `s` into the writer's
  list, but a writer holding `&mut List(u8)` is assumed to keep it (L0104 / B0101): block names had to become
  constants.  `copy_to(t, bytes)` copies `bytes`, but once `Game` held any `[]u8` field every such method was B0001.
  Both are D-099's call model (a callee may store any loan anywhere its types allow); the fix in the code is to own
  the bytes (`List(u8)`) instead of holding a slice (backlog, two repros; proposal 1).
* **Hand-backs.**  Every `try_push` / `try_send` / `spawn` of a linear value returns it on failure, and each site
  spells the hand-back: 50 `Err((_, back))`-style arms, tests included (`back.deinit()`, `back.join()`, a closure run inline, a kick kept for the next tick).  It is honest (no silent drop) but noisy;
  for disposable values the plain `push` exists, but not for `try_send` of a linear message.
* **Broadcast copies.**  A payload for several players is encoded once and copied per recipient (D-415: 13 us for a
  55,899-byte chunk, 22 ns for a chat line): a `List(u8)` has one owner, and there is no shared immutable buffer
  type.  Chunks are encoded per player (25 per join), which is most of the measured 1.2 - 2 MB RSS per joining
  player while the queue drains (backlog).
* **Threads and `Send` / `Sync`.**  `Connection` is `Send` but not `Sync` and never leaves its fiber; `RsaPrivateKey`
  is `Send` but not `Sync` (D-405; the checklist expected neither), so the online key lives on the net thread and is
  lent to its fibers.  `io.Stdin` holds a `&` of a linear token and is neither, so the console thread borrows the
  `Env` and calls `env.stdin()` itself (D-401).  Each was a short detour, and each kept a real rule.
* **Views copied before crossing threads.**  Decoded strings are views of a fiber's payload buffer; whatever goes to
  the tick thread is copied into an owned `List(u8)` first (D-402, D-413).  Correct and cheap here, but every packet
  type crossing threads needs its owned twin (`PlayIn` beside `PlayRead`).
* **No TLS.**  Online mode runs `curl` from `PATH` (D-407); the session check is a child process read through a pipe
  that is an `event.Source` (D-410).  It works, and the linear `Child` made it impossible to forget a `wait`.
* **No signal handling** (fixed since: proposal 3 became `std.os.signal`, D-2640..D-2643; Ctrl-C, SIGTERM and
  SIGHUP now stop the server as `stop` does, saving the world).  Ctrl-C killed the process: no `stop`, no save of
  what changed since the last autosave.
* **camelCase JSON names.**  std.json encodes a struct by its field names, so the status struct has a field named
  `enforcesSecureChat` (D-409; backlog; proposal 4).
* **Reflection names shadowed.**  A method `send` hides `T.send` (I0002, D-404): the connection's method is
  `send_packet`, `InboxSender(T).send` has the same clash (backlog; proposal 5).
* **Spec 9.6's `cipher: _`** (6.1a): the spec's own example dropped a linear cipher with `_`; it is fixed in the spec
  (the fragment now frees it), and L0001 caught it at once in the server.
* **`unsafe` for compile-time strings.**  Joining two strings at compile time takes `@comptime_alloc` and a raw
  pointer write; that is 2 of the application's 3 `unsafe` (backlog; proposal 6).
* **Compile time.**  mc.version parses data/registries.json at compile time (about 2.5 s of every build, check and
  language-server open of a module importing it, D-411): the bots pay it too.  A generated `const` table would cost
  nothing (backlog).

## Fibers against the bots' threads

The user's decision of 2026-11-01 put the server's network I/O on one thread running a `std.fiber` scheduler, one
fiber per connection, written in plain blocking style with `errdefer`.  The bots use the other model: one OS thread
per bot in a `thread.Scope`, blocking sockets with a 10 ms read timeout.  Same protocol, same style of code.

* **Blocking style with `errdefer` versus a state machine.**  Both the connection handler and the bot read like the
  protocol: `handshake(..)?`, `login(..)?`, `configure(..)?`, `play(..)?`, with the linear connection held by one
  `errdefer`.  A `Poller` loop would have needed each connection's state (handshake, login substate, encryption,
  configuration, play) as an enum with its buffers, resumed per readiness event; every `?` would become "store the
  error, close, remove from the table", and the linear connection would live in a container (D-400's second
  container rule for handles; a `Slab(Connection)` keyed per descriptor).  The fiber version is 1,404 lines of
  mc.net.server; an estimate of the state machine is half again as much and much harder to check by reading.  This
  is where fibers clearly won.
* **Stacks and P0202.**  P0202 sizes every stack at compile time.  Connection fibers need 89,632 bytes at -O0 and
  83,872 at -O2 (D-415), the acceptor 91,840 and 84,792, the net thread 115,880 and 91,968, the tick thread 67,352
  and 41,080 (-O0 and -O2, measured again with the Anvil code); a bot thread 30,144 and 23,840 once its 16 KiB read
  buffer moved to the allocator (inline, the -O0 frames copied it to 192,848 bytes).  So fibers get 128 KiB, bots
  128 KiB, the tick thread 1 MiB (it builds 8 KiB sections on its stack).  The fibers' and the net thread's bounds
  are dominated by the default 64 KiB stack hint of an `extern` without `@stack_hint` (`posix_spawnp`, under the
  curl pipe of `has_joined`): with a measured hint a connection fiber would fit 64 KiB (backlog, D-401).
* **RSS and descriptors per connection** (measured with 1, 10, 25 bots at view distance 2): the server's RSS goes
  from 4.9 MB idle to 6.9 MB with one player, 20.6 MB with 10, 35.8 MB with 25 (1.2 - 2 MB per player, mostly the
  25 chunk payloads queued at the join; it falls back to 6.5 MB once they leave); one descriptor per connection,
  none per fiber.  The bots' process: 4.9 MB with one bot, 5.5 MB with 10, 6.5 MB with 25 (144 - 550 kB per
  thread); one descriptor per connection, one thread per bot.  50 players in the hour-long soak: 81.8 - 83.0 MB, flat.
* **Spawn hand-backs.**  `fiber.spawn` hands the closure back unrun when it cannot start the fiber; the acceptor then
  runs it on its own fiber, which disconnects at once ("Server full", D-401).  `Scope.spawn` does the same for the
  bots, which then run on the main thread.  Both are tested; both mean the linear connection is never stranded.
* **The `Mutex` queue and the 50 ms drain.**  A fiber cannot wait on its socket and on an inbox at once (6i), so a
  connection fiber in play reads with a 50 ms timeout and then drains its output queue (a `Slab(OutQueue)` behind a
  `Mutex` the router fills, D-415): the tick thread's packets wait up to 50 ms, and an idle connection wakes 20
  times a second.  The bots' threads poll the same way at 10 ms.  This is 6i's biggest gap (backlog; proposal 2).
* **The curl pipe.**  The session check is a child process; its stdout is an `event.Source` since D-410, so the
  fiber reads it as it arrives and checks the stop flag between 50 ms waits.  Fine.
* **Shutdown.**  There is no cancellation: `stop` sets a flag, wakes the acceptor by connecting to it, and every
  fiber notices at its next park (at most 50 ms).  The tick thread kicks everyone, saves the world, sends
  `Shutdown`, and drains `Left` messages; the net thread joins its fibers; main joins the threads.  Measured: three
  players are kicked "Server closed" and the process exits within 3 s (test_play); after the 50-bot soak, within 1 s.
  The bots need nothing of the kind: each thread ends when its time is up.
* **What 6i should change**: (1) a wait on a socket *or* an inbox (or any two sources) with a timeout, so a
  connection fiber sleeps until it has something to do; (2) cancellation of a parked fiber (wake it with
  `Cancelled`), so stopping does not depend on 50 ms polls; (3) measured stack hints for std's own externs, halving
  every fiber's stack; (4) `fiber.live()` (added in 6.1c for the load test's leak check) belongs in its docs as the
  way to see stranded fibers.

## Load, soak and build times

* **Load test** (tests/minecraft/test_load.py, the `minecraft_load` stage of ./ci.sh): the server and 10 bots for
  20 s, both `-O2 --leak-check`: 20.1 s; 401 ticks (of 402 expected), no overrun, no kick; each bot about 400 moves,
  4 chats sent and about 40 seen, 10 blocks placed or broken; the RSS 20.5 MB at 5 s and 6.5 MB at the end; both
  exit 0 with no leak line; 20 connections opened and disconnected; `fibers 2 live` and the descriptors back to
  their start once the bots left.
* **Soak** (examples/minecraft/scripts/soak.sh, 50 bots for an hour): see [the soak run](#the-soak-run) below.
* **The other tests**: tests/minecraft without the load test runs 52 tests in about 55 s on an idle machine (the
  fuzzer 5 s, play 18 s, persistence 8 s, protocol 2 s); with the load test beside it the `minecraft` stages' wall
  time is about 60 s plus the builds (at most 120 s plus the build, the checklist's bound).
* **Builds** (this machine, idle): the server `charmc check` 10.5 s, `build` -O0 11.8 s, `build -O2 --leak-check`
  17.1 s; the bots `check` 4.1 s, -O0 4.9 s, -O2 6.5 s.  About 2.5 s of each server figure is the registries'
  comptime parse.  `charmc test` of the server package (66 tests) 29 s; of the bots (7 tests) 5 s.  The language
  server opens the 25 modules with no diagnostics in about 80 s (tests/lsp/test_minecraft.py).

### The soak run

50 bots for one hour (`SOAK_BOTS=50 SOAK_SECONDS=3600`, 2026-11-03, both binaries `-O2 --leak-check`; for 33 of its
60 minutes a full ./ci.sh ran beside it on the same 16 cores): **OK**.

* Every minute: the server's RSS 81.8 - 83.0 MB (no growth: 81.8 MB at minute 1, 82.7 MB at minute 59), 56
  descriptors, `fibers 52 live, connections 50 open, players 50 online`, no tick overrun logged.
* At the end: 72,028 ticks (of 72,000 expected; overruns 0, batches handed back 0), 50 players joined, 3,692,614
  broadcasts (168,175,358 per-player copies); the world saved 13 times (12 autosaves at 6,000 ticks and the `stop`),
  222 chunks in 51 region writes, none failed, 4 region files.
* The bots: 50 ran, 0 failed; 3,599,591 moves, 36,000 chats sent and 1,797,642 seen, 45,000 blocks placed and
  45,000 broken, 17,900 keep-alives answered.
* 0 too-slow kicks and no other kick; `connections: opened 100, disconnected 100` (a status ping and a session per
  bot); both processes exited 0, nothing on either stderr (no leak line); the server stopped within a second of the
  bots' end.  Of the 50 sessions' ends the server logged 33 as "closed by the client" and 17 as "I/O error": a bot
  that closes its socket with unread bytes in its receive buffer (the last broadcasts) makes the kernel send a
  reset, which the server's next read sees as `ECONNRESET`.  Both paths disconnect the same way.

The soak's binaries were built before round 1 moved the bots' 16 KiB read buffer to the allocator (see
"Stacks and P0202" in [Fibers against the bots' threads](#fibers-against-the-bots-threads)); the change does not touch the protocol, and test_load passes with it.
A 5-bot, 70 s trial of the script before it ended OK too: 2,460 ticks, no overrun, 0 too-slow kicks, equal
connection counters, `fibers 2 live, connections 0 open` after the bots left.

## Proposals

Proposed spec changes, quoted; none is applied (spec 11 Phase 6.1 item 9).  Every other pain point is a
`docs/backlog.md` line of slice 6.1c.

1. **Spec 4.4, a parameter that is only read.**  *"A reference or slice parameter may be declared `@noescape` (a
   function's body is checked to store no loan of it in another argument, a result or a global); a call then passes
   no loan from that argument anywhere.  std marks the copying methods so: `List.extend_from_slice`,
   `List.from_slice`, `String.push_str`, `io.Writer.write` and those built on them."*  It would remove the B0001
   cascade of a slice field, the `Writer.string` L0104, and most owner / worker splits (B0102 of `fn of(doc,
   alloc) Owner` where the owner copies from `doc`).
2. **Spec 7.4, waiting on two sources.**  *"`fiber.wait_any(sources, timeout)` parks the running fiber until one of
   the given `event.Source`s or `Inbox`es is ready or the timeout passes, and returns which."*  A connection fiber
   would sleep until its socket or its queue had work.
3. **Spec 7.3, signals.**  *"`env.signals()` lends a `Signals` capability; `signals.inbox(alloc, [SIGINT,
   SIGTERM])?` makes an `Inbox(Signal)` the runtime fills from a signal handler (self-pipe), so a program can stop
   cleanly."*
4. **Spec 7.5 (std.json), field names.**  *"A field attribute `@json(name = "enforcesSecureChat")` renames a field
   in `json.encode` / `json.decode`."*
5. **Spec 3.2, reflection names.**  *"A type's reflected properties are also reachable as `@type_info(T).send`
   (and `.sync`, `.linear`, `.fields`, ...), which no member can shadow."*
6. **Spec 6.1, compile-time strings.**  *"`@concat(a, b)` joins two comptime `[]u8` values into a comptime `[]u8`."*
   With it the codec has no `unsafe`; with an `unreachable` consumer for linear values after `@compile_error`
   (*"`@compile_error(..)` has type `never`, so the rest of its block is unreachable and its linear values need no
   consumer"*) none at all.

## Appendix: every `??`, `.get(` and `checked_` site

Generated (2026-11-03) from the sources, `test` blocks excluded.  Kinds as in [Counts](#counts); paths are under
`examples/minecraft/`.

| Where | Code | Kind |
| --- | --- | --- |
| `bot/src/bot/client.charmi:145` | `pub fn floor_i32(v: f64) i32 { i32.try_from(float.floor(v)) ?? 0 }` | float |
| `bot/src/bot/client.charmi:194` | `let deadline = clock.now().checked_add(Duration.from_millis(REPLY_MS)) ?? clock.now()` | time |
| `bot/src/bot/client.charmi:274` | `let deadline = clock.now().checked_add(Duration.from_millis(REPLY_MS)) ?? clock.now()` | time |
| `bot/src/bot/client.charmi:309` | `let deadline = clock.now().checked_add(Duration.from_millis(REPLY_MS)) ?? clock.now()` | time |
| `bot/src/bot/client.charmi:341` | `fn later(t: Instant, ms: u64) Instant { t.checked_add(Duration.from_millis(ms)) ?? t }` | time |
| `bot/src/bot/conn.charmi:97` | `i32.try_from(n) ?? return Err(BotError.Proto(ProtoError.TooLarge)),` | error |
| `bot/src/bot/conn.charmi:114` | `let v = i32.try_from(n) ?? return Err(BotError.Proto(ProtoError.TooLarge))` | error |
| `bot/src/bot/conn.charmi:118` | `oom(out.extend_from_slice(s.slice(0, k) ?? s))` | index |
| `bot/src/bot/conn.charmi:145` | `let rest = all.slice(self.pos, all.len) ?? ""` | index |
| `bot/src/bot/conn.charmi:160` | `let body = all.slice(start, start +% n) ?? return Err(BotError.Proto(ProtoError.Truncat...` | error |
| `bot/src/bot/conn.charmi:170` | `self.data.as_slice().slice(self.pos, self.data.len()) ?? "",` | index |
| `bot/src/bot/conn.charmi:184` | `let payload = List(u8).from_slice(out.alloc, out.as_slice().slice(skip, out.len()) ?? "")` | index |
| `bot/src/bot/conn.charmi:209` | `?? return Err(BotError.Proto(ProtoError.Truncated))` | error |
| `bot/src/bot/conn.charmi:319` | `let got = buf.slice(0, n) ?? return Err(BotError.Io(IoError.Short))` | error |
| `bot/src/bot/main.charmi:47` | `if a[i] != *(b.get(i) ?? return false) { return false }` | return |
| `bot/src/bot/main.charmi:67` | `let a = args.next() ?? break` | loop |
| `bot/src/bot/main.charmi:68` | `let v = args.next() ?? usage(env, "an option is missing its value")` | usage |
| `bot/src/bot/main.charmi:70` | `host = net.Ipv4Addr.parse(v) ?? usage(env, "bad --host")` | usage |
| `bot/src/bot/main.charmi:72` | `port = u16.try_from(parse.parse_uint(v, 10) ?? usage(env, "bad --port"))` | usage |
| `bot/src/bot/main.charmi:73` | `?? usage(env, "bad --port")` | usage |
| `bot/src/bot/main.charmi:75` | `let n = parse.parse_uint(v, 10) ?? usage(env, "bad --bots")` | usage |
| `bot/src/bot/main.charmi:79` | `seconds = parse.parse_uint(v, 10) ?? usage(env, "bad --seconds")` | usage |
| `bot/src/bot/main.charmi:81` | `let d = parse.parse_uint(v, 10) ?? usage(env, "bad --view-distance")` | usage |
| `src/main.charmi:88` | `let a = args.next() ?? break` | loop |
| `src/main.charmi:94` | `let v = args.next() ?? usage(env, "an option is missing its value")` | usage |
| `src/main.charmi:96` | `cfg.port = u16.try_from(parse.parse_uint(v, 10) ?? usage(env, "bad --port"))` | usage |
| `src/main.charmi:97` | `?? usage(env, "bad --port")` | usage |
| `src/main.charmi:107` | `parse.parse_uint(v, 10) ?? usage(env, "bad --max-players"),` | usage |
| `src/main.charmi:109` | `?? usage(env, "bad --max-players")` | usage |
| `src/main.charmi:111` | `let t = parse.parse_int(v, 10) ?? usage(env, "bad --compression-threshold")` | usage |
| `src/main.charmi:115` | `cfg.threshold = Some(u32.try_from(t) ?? usage(env, "bad --compression-threshold"))` | usage |
| `src/main.charmi:118` | `cfg.login_timeout_ms = parse.parse_uint(v, 10) ?? usage(env, "bad --login-timeout-ms")` | usage |
| `src/main.charmi:122` | `let d = parse.parse_uint(v, 10) ?? usage(env, "bad --view-distance")` | usage |
| `src/main.charmi:124` | `let b = u8.try_from(d) ?? usage(env, "bad --view-distance")` | usage |
| `src/main.charmi:127` | `let k = parse.parse_uint(v, 10) ?? usage(env, "bad --keepalive-ms")` | usage |
| `src/main.charmi:134` | `cfg.autosave_ticks = parse.parse_uint(v, 10) ?? usage(env, "bad --autosave-ticks")` | usage |
| `src/main.charmi:160` | `if a[i] != *(b.get(i) ?? return false) { return false }` | return |
| `src/main.charmi:225` | `while b > 0 and (*(s.get(b -% 1) ?? &0) == 13 or *(s.get(b -% 1) ?? &0) == 32) { b -= 1 }` | index |
| `src/main.charmi:227` | `while a < b and *(s.get(a) ?? &0) == 32 { a += 1 }` | index |
| `src/main.charmi:228` | `s.slice(a, b) ?? ""` | index |
| `src/main.charmi:232` | `let ip = net.Ipv4Addr.parse(cfg.bind) ?? return Err(error.BadBindAddress)` | error |
| `src/mc/auth/online.charmi:66` | `for i in 0usize..16usize { secret[i] = *(s.get(i) ?? &0) }` | index |
| `src/mc/auth/online.charmi:182` | `seal(env.random(), key.der.as_slice(), s.slice(0, secret_len) ?? s, &mut es)?` | index |
| `src/mc/auth/session.charmi:223` | `oom(out.extend_from_slice(all.slice(0, n) ?? all))?` | index |
| `src/mc/auth/session.charmi:238` | `if *(text.get(i) ?? &0) == 10 {` | index |
| `src/mc/auth/session.charmi:243` | `let code = text.slice(cut +% 1, text.len) ?? return Err(SessionError.Failed)` | error |
| `src/mc/auth/session.charmi:245` | `let body = text.slice(0, cut) ?? return Err(SessionError.Failed)` | error |
| `src/mc/auth/session.charmi:264` | `let s = (v ?? return Err(SessionError.Failed)).as_str() ?? return Err(SessionError.Failed)` | error |
| `src/mc/auth/session.charmi:273` | `let id = (root.get("id") ?? return Err(SessionError.Failed)).as_bytes()` | error |
| `src/mc/auth/session.charmi:274` | `?? return Err(SessionError.Failed)` | error |
| `src/mc/auth/session.charmi:275` | `p.uuid = Uuid.parse_hex(id) ?? return Err(SessionError.Failed)` | error |
| `src/mc/auth/session.charmi:276` | `fill(root.get("name"), &mut p.name)?` | get-match |
| `src/mc/auth/session.charmi:279` | `let arr = root.get("properties") ?? return Ok({})` | return |
| `src/mc/auth/session.charmi:282` | `let item = it.next() ?? break` | loop |
| `src/mc/auth/session.charmi:286` | `fill(item.get("name"), &mut pn)?` | get-match |
| `src/mc/auth/session.charmi:289` | `fill(item.get("value"), &mut pv)?` | get-match |
| `src/mc/auth/session.charmi:290` | `let sig: ?String = match item.get("signature") {` | get-match |
| `src/mc/game/tick.charmi:209` | `if *(self.visible.get(i) ?? return) == e {` | return |
| `src/mc/game/tick.charmi:219` | `pub fn block_of(v: f64) i32 { i32.try_from(float.floor(v)) ?? 0 }` | float |
| `src/mc/game/tick.charmi:222` | `pub fn fixed(v: f64) i64 { i64.try_from(float.floor(v * 4096.0)) ?? 0 }` | float |
| `src/mc/game/tick.charmi:226` | `let t = i64.try_from(float.floor((deg as f64) * 256.0 / 360.0)) ?? 0` | float |
| `src/mc/game/tick.charmi:355` | `let p = self.players.get(i) ?? return None` | none |
| `src/mc/game/tick.charmi:410` | `Some(i) => match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:517` | `max_players: VarInt.of(i32.try_from(self.settings.max_players) ?? i32.MAX),` | convert |
| `src/mc/game/tick.charmi:567` | `let (id, entity) = match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:636` | `properties: Prefixed(Property, 16).of(all.slice(0, n) ?? all),` | index |
| `src/mc/game/tick.charmi:658` | `let i = self.find(id) ?? return` | return |
| `src/mc/game/tick.charmi:659` | `let p = self.players.swap_remove(i) ?? return` | return |
| `src/mc/game/tick.charmi:695` | `match self.players.get_mut(k) {` | get-match |
| `src/mc/game/tick.charmi:711` | `let kicked = match self.players.get(i) {` | get-match |
| `src/mc/game/tick.charmi:721` | `PlayIn.KeepAlive(k) => match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:750` | `match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:758` | `match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:772` | `match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:788` | `let (id, pending, px, py, pz) = match self.players.get(i) {` | get-match |
| `src/mc/game/tick.charmi:806` | `match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:827` | `let (id, sync) = match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:854` | `let (id, moved, cx, cz) = match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:895` | `let id = match self.players.get(i) {` | get-match |
| `src/mc/game/tick.charmi:934` | `match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:948` | `let ok = match self.players.get(i) {` | get-match |
| `src/mc/game/tick.charmi:970` | `let p = self.players.get(i) ?? return false` | return |
| `src/mc/game/tick.charmi:978` | `let id = match self.players.get(i) {` | get-match |
| `src/mc/game/tick.charmi:1023` | `let held = match self.players.get(i) {` | get-match |
| `src/mc/game/tick.charmi:1075` | `let ok = match self.players.get(i) {` | get-match |
| `src/mc/game/tick.charmi:1094` | `let (id, waiting, since, kicked) = match self.players.get(i) {` | get-match |
| `src/mc/game/tick.charmi:1113` | `match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:1128` | `let step = match self.players.get_mut(i) {` | get-match |
| `src/mc/game/tick.charmi:1173` | `let viewer = match self.players.get(v) {` | get-match |
| `src/mc/game/tick.charmi:1220` | `match self.players.get_mut(v) {` | get-match |
| `src/mc/game/tick.charmi:1229` | `match self.players.get_mut(v) {` | get-match |
| `src/mc/game/tick.charmi:1369` | `dx: (i16.try_from(dx) ?? 0),` | convert |
| `src/mc/game/tick.charmi:1370` | `dy: (i16.try_from(dy) ?? 0),` | convert |
| `src/mc/game/tick.charmi:1371` | `dz: (i16.try_from(dz) ?? 0),` | convert |
| `src/mc/game/tick.charmi:1383` | `dx: (i16.try_from(dx) ?? 0),` | convert |
| `src/mc/game/tick.charmi:1384` | `dy: (i16.try_from(dy) ?? 0),` | convert |
| `src/mc/game/tick.charmi:1385` | `dz: (i16.try_from(dz) ?? 0),` | convert |
| `src/mc/game/tick.charmi:1444` | `var next = clock.now().checked_add(step) ?? clock.now()` | time |
| `src/mc/game/tick.charmi:1450` | `let wait = next.since(now) ?? break` | loop |
| `src/mc/game/tick.charmi:1473` | `next = next.checked_add(step) ?? clock.now()` | time |
| `src/mc/game/tick.charmi:1480` | `next = now.checked_add(step) ?? now` | time |
| `src/mc/game/tick.charmi:1517` | `let deadline = clock.now().checked_add(Duration.from_millis(STOP_WAIT_MS)) ?? clock.now()` | time |
| `src/mc/nbt.charmi:81` | `let n = self.nodes.get(i) ?? return None` | none |
| `src/mc/nbt.charmi:86` | `self.bytes.as_slice().slice(n.name_start, n.name_end) ?? ""` | index |
| `src/mc/nbt.charmi:90` | `pub fn data_of(self: &Self, n: &Node) []u8 { self.bytes.as_slice().slice(n.start, n.end...` | index |
| `src/mc/nbt.charmi:94` | `let c = self.node(i) ?? return None` | none |
| `src/mc/nbt.charmi:98` | `let m = self.node(k) ?? return None` | none |
| `src/mc/nbt.charmi:145` | `let b = data.get(self.pos) ?? return Err(ProtoError.Truncated)` | error |
| `src/mc/nbt.charmi:163` | `let end = start.checked_add(n) ?? return Err(ProtoError.Truncated)` | error |
| `src/mc/nbt.charmi:196` | `match self.stack.get_mut(at) {` | get-match |
| `src/mc/nbt.charmi:207` | `match self.doc.nodes.get_mut(top.node) {` | get-match |
| `src/mc/nbt.charmi:219` | `let f = self.stack.pop() ?? return` | return |
| `src/mc/nbt.charmi:221` | `match self.doc.nodes.get_mut(f.node) {` | get-match |
| `src/mc/nbt.charmi:237` | `let raw = data.slice(a, b) ?? return Err(ProtoError.Truncated)` | error |
| `src/mc/nbt.charmi:287` | `let size = count.checked_mul(width) ?? return Err(ProtoError.Truncated)` | error |
| `src/mc/nbt.charmi:289` | `let raw = data.slice(a, b) ?? return Err(ProtoError.Truncated)` | error |
| `src/mc/nbt.charmi:350` | `let enc = utf8.encode(scalar, &mut buf) ?? return Err(ProtoError.BadNbt)` | error |
| `src/mc/nbt.charmi:358` | `let b0 = *(m.get(i) ?? return Err(ProtoError.BadNbt)) as u32` | error |
| `src/mc/nbt.charmi:361` | `let b1 = *(m.get(i +% 1) ?? return Err(ProtoError.BadNbt)) as u32` | error |
| `src/mc/nbt.charmi:369` | `let b2 = *(m.get(i +% 2) ?? return Err(ProtoError.BadNbt)) as u32` | error |
| `src/mc/nbt.charmi:386` | `let (c, used) = utf8.decode(s, i) ?? return Err(ProtoError.InvalidUtf8)` | error |
| `src/mc/nbt.charmi:525` | `match self.out.get_mut(f.count_at +% i) {` | get-match |
| `src/mc/net/conn.charmi:164` | `let marked = g.get().marked(k.id)` | get-match |
| `src/mc/net/conn.charmi:293` | `let got = buf.slice_mut(0, n) ?? return Err(ConnError.Io(IoError.Short))` | error |
| `src/mc/net/conn.charmi:303` | `let first = *(got.get(0) ?? &0)` | index |
| `src/mc/net/conn.charmi:321` | `var r = Reader.of(data.slice(self.in_pos, data.len) ?? "")` | index |
| `src/mc/net/conn.charmi:398` | `?? return Err(ConnError.Proto(ProtoError.Truncated))` | error |
| `src/mc/net/conn.charmi:405` | `?? return Err(ConnError.Proto(ProtoError.Truncated))` | error |
| `src/mc/net/conn.charmi:452` | `i32.try_from(n) ?? return Err(ConnError.Proto(ProtoError.TooLarge)),` | error |
| `src/mc/net/conn.charmi:488` | `?? return Err(ConnError.Io(IoError.Short))` | error |
| `src/mc/net/conn.charmi:615` | `let v = i32.try_from(n) ?? return Err(ConnError.Proto(ProtoError.TooLarge))` | error |
| `src/mc/net/conn.charmi:619` | `oom(out.extend_from_slice(s.slice(0, k) ?? s))` | index |
| `src/mc/net/conn.charmi:630` | `l.extend_from_slice(z.slice(0, k) ?? z)?` | index |
| `src/mc/net/conn.charmi:647` | `let v = *(s.get(i +% k) ?? return)` | return |
| `src/mc/net/conn.charmi:648` | `match s.get_mut(i) {` | get-match |
| `src/mc/net/server.charmi:432` | `let too_slow = match g.get_mut().get_mut(to) {` | get-match |
| `src/mc/net/server.charmi:448` | `g.get_mut().mark(id)` | get-match |
| `src/mc/net/server.charmi:456` | `let found = match g.get_mut().get_mut(id) {` | get-match |
| `src/mc/net/server.charmi:508` | `while a < b and (*(s.get(a) ?? &0) == 32 or *(s.get(a) ?? &0) == 13) { a += 1 }` | index |
| `src/mc/net/server.charmi:509` | `while b > a and (*(s.get(b -% 1) ?? &0) == 32 or *(s.get(b -% 1) ?? &0) == 13) { b -= 1 }` | index |
| `src/mc/net/server.charmi:510` | `s.slice(a, b) ?? ""` | index |
| `src/mc/net/server.charmi:623` | `g.get_mut().remove(id)` | get-match |
| `src/mc/net/server.charmi:631` | `let deadline = ctx.clock.now().checked_add(Duration.from_millis(ctx.cfg.login_timeout_ms))` | time |
| `src/mc/net/server.charmi:724` | `let ro = g.get()` | get-match |
| `src/mc/net/server.charmi:739` | `entries[i] = SampleEntry { name: n.slice(0, lens[i] as usize) ?? "", id: iv }` | index |
| `src/mc/net/server.charmi:748` | `sample: all.slice(0, k) ?? all,` | index |
| `src/mc/net/server.charmi:811` | `if i < nlen { name[i] = *(start.name.s.get(i) ?? &0) }` | index |
| `src/mc/net/server.charmi:814` | `let player = nm.slice(0, nlen) ?? nm` | index |
| `src/mc/net/server.charmi:943` | `let p = profile.props.get(i) ?? break` | loop |
| `src/mc/net/server.charmi:961` | `let v = i32.try_from(t) ?? i32.MAX` | convert |
| `src/mc/net/server.charmi:975` | `properties: Prefixed(login.Property, 16).of(all.slice(0, n) ?? all),` | index |
| `src/mc/net/server.charmi:991` | `g.get_mut().add(id, copy, len, u)` | get-match |
| `src/mc/net/server.charmi:1116` | `let name = version.ENTRIES.get(g.first +% k) ?? break` | loop |
| `src/mc/net/server.charmi:1123` | `entries: Prefixed(RegistryEntry, 4096).of(all.slice(0, k) ?? all),` | index |
| `src/mc/net/server.charmi:1151` | `let made: ?ConnId = match g.get_mut().try_insert(OutQueue.new(ctx.alloc)) {` | get-match |
| `src/mc/net/server.charmi:1196` | `Err(ConnError.Kicked) => Ok(kicked ?? Reason.Closed),` | default |
| `src/mc/net/server.charmi:1205` | `let _ = fmt("{} lost connection: {}\n", nm.slice(0, nlen) ?? "", why).write_to(` | index |
| `src/mc/net/server.charmi:1214` | `let k: ?Reason = match g.get_mut().remove(key) {` | get-match |
| `src/mc/net/server.charmi:1273` | `let kick: ?Reason = match g.get().get(key) {` | get-match |
| `src/mc/net/server.charmi:1297` | `match g.get_mut().get_mut(key) {` | get-match |
| `src/mc/net/server.charmi:1310` | `match g2.get_mut().get_mut(key) {` | get-match |
| `src/mc/proto/codec.charmi:45` | `let x = a.get(i) ?? return false` | return |
| `src/mc/proto/codec.charmi:46` | `let y = b.get(i) ?? return false` | return |
| `src/mc/proto/codec.charmi:78` | `let c = seen.get(i) ?? return false` | return |
| `src/mc/proto/codec.charmi:82` | `let part = seen.slice(start, i) ?? return false` | return |
| `src/mc/proto/codec.charmi:95` | `let first = T.name.get(0) ?? return false` | return |
| `src/mc/proto/reader.charmi:46` | `let b = self.data.get(self.pos) ?? return Err(ProtoError.Truncated)` | error |
| `src/mc/proto/reader.charmi:53` | `let end = self.pos.checked_add(n) ?? return Err(ProtoError.Truncated)` | error |
| `src/mc/proto/reader.charmi:54` | `let s = self.data.slice(self.pos, end) ?? return Err(ProtoError.Truncated)` | error |
| `src/mc/proto/reader.charmi:61` | `let s = self.data.slice(self.pos, self.data.len) ?? ""` | index |
| `src/mc/proto/reader.charmi:138` | `let limit = max.checked_mul(3) ?? usize.MAX` | overflow |
| `src/mc/proto/reader.charmi:152` | `for i in 0usize..16usize { u.bytes[i] = *(b.get(i) ?? return Err(ProtoError.Truncated)) }` | error |
| `src/mc/proto/types.charmi:120` | `let v = hex_value(c) ?? return None` | none |
| `src/mc/proto/types.charmi:334` | `let u = Uuid.parse_hex("b50ad385-829d-3141-a216-7e7d7539ba7f") ?? return Err(error.Parse)` | error |
| `src/mc/proto/writer.charmi:36` | `self.put(s.slice(0, n) ?? return Err(ProtoError.TooLarge))` | error |
| `src/mc/proto/writer.charmi:66` | `self.put(s.slice(0, n) ?? return Err(ProtoError.TooLarge))` | error |
| `src/mc/proto/writer.charmi:82` | `let v = i32.try_from(n) ?? return Err(ProtoError.TooLarge)` | error |
| `src/mc/proto/writer.charmi:155` | `s.slice(0, self.len) ?? s` | index |
| `src/mc/version.charmi:57` | `if *(d.get(i) ?? return d.len) == 34 { return i }` | return |
| `src/mc/version.charmi:71` | `let c = *(d.get(i) ?? return (regs, entries))` | return |
| `src/mc/version.charmi:113` | `let c = *(d.get(i) ?? return out)` | return |
| `src/mc/version.charmi:116` | `let s = d.slice(i +% 1, e) ?? ""` | index |
| `src/mc/version.charmi:154` | `if *(a.get(i) ?? return false) != *(b.get(i) ?? return false) { return false }` | return |
| `src/mc/version.charmi:167` | `let e = ENTRIES.get(g.first +% k) ?? return -1` | return |
| `src/mc/version.charmi:168` | `if same(*e, name) { return i32.try_from(k) ?? -1 }` | convert |
| `src/mc/version.charmi:354` | `let i = usize.try_from(it.id) ?? continue` | loop |
| `src/mc/version.charmi:365` | `let i = usize.try_from(id) ?? return None` | none |
| `src/mc/version.charmi:366` | `let s = *(ITEM_TO_BLOCK.get(i) ?? return None)` | none |
| `src/mc/world.charmi:104` | `match self.sections.get_mut(i) {` | get-match |
| `src/mc/world.charmi:146` | `let (si, ly) = section_of(y) ?? return version.STATE_AIR` | return |
| `src/mc/world.charmi:147` | `let s = self.sections.get(si) ?? return version.STATE_AIR` | return |
| `src/mc/world.charmi:150` | `SectionStore.Full(b) => b.get()[block_index(x, ly, z)],` | get-match |
| `src/mc/world.charmi:165` | `let (si, ly) = section_of(y) ?? return Ok(false)` | return |
| `src/mc/world.charmi:168` | `let s = self.sections.get_mut(si) ?? return Ok(false)` | return |
| `src/mc/world.charmi:189` | `let cells = b.get_mut()` | get-match |
| `src/mc/world.charmi:194` | `if changed and state == version.STATE_AIR { empty = all_air(b.get()) }` | get-match |
| `src/mc/world.charmi:215` | `let s = self.sections.get(si) ?? continue` | loop |
| `src/mc/world.charmi:221` | `let cells = b.get()` | get-match |
| `src/mc/world.charmi:509` | `match self.chunks.get_mut(&k) {` | get-match |
| `src/mc/world.charmi:523` | `match self.chunks.get(&k) {` | get-match |
| `src/mc/world.charmi:524` | `Some(c) => Ok(c.get(local_of(x), y, local_of(z))),` | get-match |
| `src/mc/world.charmi:533` | `match self.chunks.get_mut(&k) {` | get-match |
| `src/mc/world.charmi:547` | `let c = self.chunks.get(&k) ?? return Err(ProtoError.OutOfMemory)` | error |
| `src/mc/world.charmi:575` | `let s = c.sections.get(si) ?? return Err(ProtoError.OutOfRange)` | error |
| `src/mc/world.charmi:636` | `SectionStore.Full(b) => put_full(b.get(), w)?,` | get-match |
| `src/mc/world/anvil.charmi:149` | `v = (v << 8) \| (*(b.get(at +% i) ?? return None) as u64)` | none |
| `src/mc/world/anvil.charmi:159` | `match out.get_mut(at +% i) {` | get-match |
| `src/mc/world/anvil.charmi:231` | `let cells = b.get()` | get-match |
| `src/mc/world/anvil.charmi:256` | `let b = block_info(state) ?? version.BLOCKS[0]` | default |
| `src/mc/world/anvil.charmi:280` | `SectionStore.Full(b) => put_full(w, b.get(), alloc)?,` | get-match |
| `src/mc/world/anvil.charmi:358` | `let s = c.sections.get(si) ?? return Err(ProtoError.OutOfRange)` | error |
| `src/mc/world/anvil.charmi:400` | `let i = doc.get(c, name) ?? return Err(ChunkError.BadChunk)` | error |
| `src/mc/world/anvil.charmi:401` | `let n = doc.node(i) ?? return Err(ChunkError.BadChunk)` | error |
| `src/mc/world/anvil.charmi:407` | `let i = doc.get(c, name) ?? return Err(ChunkError.BadChunk)` | error |
| `src/mc/world/anvil.charmi:408` | `let n = doc.node(i) ?? return Err(ChunkError.BadChunk)` | error |
| `src/mc/world/anvil.charmi:420` | `let n = doc.node(l) ?? return Err(ChunkError.BadChunk)` | error |
| `src/mc/world/anvil.charmi:426` | `let e = doc.node(k) ?? return Err(ChunkError.BadChunk)` | error |
| `src/mc/world/anvil.charmi:438` | `let found = match doc.get(e, "Properties") {` | get-match |
| `src/mc/world/anvil.charmi:440` | `let props = doc.node(pi) ?? return Err(ChunkError.BadChunk)` | error |
| `src/mc/world/anvil.charmi:444` | `let p = doc.node(pi +% 1) ?? return Err(ChunkError.BadChunk)` | error |
| `src/mc/world/anvil.charmi:478` | `let v = *(palette.get(0) ?? return Err(ChunkError.BadChunk))` | error |
| `src/mc/world/anvil.charmi:493` | `let word = be_at(raw, l *% 8, 8) ?? return Err(ChunkError.BadChunk)` | error |
| `src/mc/world/anvil.charmi:499` | `cells[i] = *(palette.get(k) ?? return Err(ChunkError.BadChunk))` | error |
| `src/mc/world/anvil.charmi:522` | `let root = doc.node(0) ?? return Err(ChunkError.BadChunk)` | error |
| `src/mc/world/anvil.charmi:577` | `let loc = be_at(region, slot *% 4, 4) ?? return Err(ChunkError.BadSlot)` | error |
| `src/mc/world/anvil.charmi:583` | `let len = be_at(region, at, 4) ?? return Err(ChunkError.BadSlot)` | error |
| `src/mc/world/anvil.charmi:585` | `let kind = *(region.get(at +% 4) ?? return Err(ChunkError.BadSlot))` | error |
| `src/mc/world/anvil.charmi:595` | `let (at, n) = slot_payload(region, slot_of(x, z))? ?? return Ok(None)` | return |
| `src/mc/world/anvil.charmi:596` | `let payload = region.slice(at, at +% n) ?? return Err(ChunkError.BadSlot)` | error |
| `src/mc/world/anvil.charmi:645` | `let f = fresh.get((which[slot] -% 1) as usize) ?? return Err(ChunkError.BadSlot)` | error |
| `src/mc/world/anvil.charmi:651` | `stamp = (be_at(old, SECTOR +% slot *% 4, 4) ?? 0).truncate(u32)` | convert |
| `src/mc/world/anvil.charmi:653` | `old.slice(at, at +% n) ?? ""` | index |
| `src/mc/world/anvil.charmi:692` | `let rest = buf.slice_mut(got, buf.len) ?? return Ok(false)` | return |
| `src/mc/world/anvil.charmi:731` | `let l = be_at(&loc, 0, 4) ?? 0` | default |
| `src/mc/world/anvil.charmi:739` | `let len = be_at(&head, 0, 4) ?? 0` | default |
| `src/mc/world/anvil.charmi:751` | `let part = whole.slice_mut(0, want) ?? return Err(ChunkError.BadSlot)` | error |
