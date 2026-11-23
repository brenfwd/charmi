# Wave 22: twelve novel ideas

Lane `novel-ideas`, 2026-11-22.  Proposals only: nothing here is implemented or scheduled.

Each idea is something Rust, Swift, Zig and Go do not ship, and that Charmi can do cheaply because of what it
already is: effects only through the `Env` capability, linear types, no panics, comptime reflection with
annotations (`std.wire`, `std.rpc`), fully static binaries, a self-hosted compiler and a wasm seed.  None is an item
of `docs/backlog.md` or `docs/future.md`.

Code blocks are sketches of the intended surface, not checked programs.  Cost: S = one lane, M = 2-3 lanes,
L = a phase.  The "in charmc" paragraphs name the layer that would change; they were written from the module map,
not from a reading of every checker, so each needs a half-day spike before it is scheduled.

| # | Idea | Kind | Cost | Risk |
|---|---|---|---|---|
| 1 | Deterministic simulation from `Env` (`charmi test --sim`) | tooling + std | M | medium |
| 2 | Compatibility locks: breaking changes are errors at the token | compiler + build tool | M | low |
| 3 | Sealed binaries: the sandbox derived from the capability closure | compiler + std | M | medium |
| 4 | Fault sweep: every fallible site fails once (`charmi test --faults`) | tooling | S | low |
| 5 | Capability budgets for dependencies | build tool + compiler | S | low |
| 6 | Free laws: tests derived from annotated types | std + tooling | S | low |
| 7 | Session-typed protocols on `std.wire` | std | M | medium |
| 8 | Mutation testing in the compiler | compiler + tooling | M | low |
| 9 | `ensures` contracts proved by ranges or by enumeration | language | M-L | high |
| 10 | Linear handoff: zero-downtime upgrade of a running binary | std + compiler | L | high |
| 11 | Comptime on wasm: compiled, sandboxed, cached generators | compiler | L | medium |
| 12 | `std.durable`: one declaration from a file to a replicated log | std | M-L | medium |

---

## 1. Deterministic simulation from `Env`

**Problem.**  The bugs that hurt a server are orderings: a packet that arrives during shutdown, a timer that fires
between two writes, a peer that vanishes mid-frame.  FoundationDB and TigerBeetle find them with deterministic
simulation, and both wrote their whole I/O layer by hand to get it.  In Rust, Go, Swift and Zig the clock, the
network and the scheduler are ambient, so a simulator needs a parallel runtime (`turmoil`, `madsim`, `loom`) and
every dependency must opt in.

Charmi already routes every effect through `Env` (`env.net()`, `env.clock()`, `env.fs()`, random, threads and
fibers), and `time.manual_clock()` shows the pattern for one of them.  The simulator is the same move applied to all
of them at once.

**Before** (examples/47, a hand-built loopback with a manual clock, one ordering tested):

```charmi
var l = TcpListener.bind(env.net(), "127.0.0.1:0")?
var c = TcpStream.connect(env.net(), l.local_addr()?)?
let clock = time.manual_clock()
defer time.retire_manual_clock(clock)
clock.advance(Duration.from_millis(100))
```

**After:**

```charmi
test sim "three nodes agree after a partition" (world: &mut sim.World) {
    let nodes = world.spawn(3, raft_main)            // each gets its own simulated Env
    world.partition(nodes[0], nodes[1..])
    world.run_for(Duration.from_secs(30))            // simulated time: microseconds of real time
    world.heal()
    world.run_until(|w| w.all(nodes, is_caught_up))?
}
```

```
$ charmi test --sim --seeds 10000
FAIL three nodes agree after a partition   seed 0x5eed_0193, 412 events
  replay: charmi test --sim --seed 0x5eed_0193 --trace
```

**In charmc / std.**  `std.sim` implements the `Env` interfaces: one thread, a seeded scheduler that picks the next
runnable fiber, a virtual clock that jumps to the next timer, an in-memory network with loss, delay, reorder and
partition, an in-memory file system with torn writes.  `test sim` is a test block whose `Env` is the simulated one.
Threads become fibers under the simulator (`std.thread` asks `Env` for its spawner).  The compiler's part is small:
a `--sim` build rejects, at the call, any `extern` or `unsafe` syscall reachable from a `test sim` block that does
not go through `Env` ("`getpid` is not simulated; help: take it from `env.process()`"), using the call graph that the
stack-depth check already builds.  No wall clock is read anywhere, which also satisfies the no-wall-clock-tests
rule by construction.

**Scaling ladder.**  (1) `test sim` with the default world: no configuration.  (2) Fault knobs on `World`.
(3) `--seeds N` in the gate, seeds that failed are kept in `tests/sim-seeds/` as regressions.  (4) Record and
replay of a *production* run: `charmi run --record trace.bin` logs every `Env` result; `charmi replay trace.bin`
re-executes it under a debugger, bit for bit.  (5) A fleet of seeds on the remote-execution backend.

**Cost** M (std.sim network and scheduler: one lane; fs and threads: one; the reject check and runner flags: one).
**Risk** medium: C code (sqlite, aws-lc) calls the OS directly; the first cut simulates only what goes through
`Env` and says so in the diagnostic.  **Prior art:** FoundationDB simulation, TigerBeetle VOPR, Antithesis (a
hypervisor), `turmoil` / `madsim` / `loom` (opt-in libraries), rr (record and replay at the syscall level).  None is
a property of the language's standard `main`.

## 2. Compatibility locks: breaking changes are errors at the token

**Problem.**  `@wire.since`, `rpc.Service` and `std.db` describe formats that other processes and stored data
depend on, and nothing notices when a commit changes one incompatibly.  Other ecosystems bolt a tool on afterwards
(`buf breaking` for protobuf, `cargo-semver-checks`, Go's `apidiff`); each sees only one kind of surface and
reports after the fact, in CI, in its own vocabulary.

**Before:** a field's type is widened; every test passes because both ends were rebuilt; old clients break in
production.

**After:**

```charmi
@compat.locked("mc-handshake")
pub const Handshake = struct {
    @wire.field(.Varint) pub version: i32,
    @wire.field(.Str, max = 255) pub host: []u8,
    pub port: u32,
}
```

```
error[K001]: `Handshake.port` changed from `u16` to `u32`: peers on lock revision 3 send 2 bytes here
  --> proto/handshake.charmi:5:9
   = help: keep `port: u16` and add `@wire.since(4) pub port32: ?u32`, or run `charmi compat accept mc-handshake`
           to record a deliberate break (bumps the major version)
```

**In charmc.**  A locked type's *shape* (field names, order, types as written, annotations) is serialized at
comptime by a `std.compat` function using the reflection that `std.wire` already uses, and compared with
`compat.lock` (a TOML file in the package, committed).  The comparison is ordinary comptime code that ends in
`@compile_error` at the field's span; the only compiler work is a comptime read of a declared package file (the
`@embed_file` machinery) and `charmi compat accept|show`.  Rules per surface are data: wire (append-only unless
`since`), rpc (methods may be added, parameters not changed), db (a column change needs a migration with the
matching id), JSON, CLI flags.  The same shape hash goes into `std.rpc`'s handshake so two binaries that disagree
refuse to talk with a message naming the field.

**Scaling ladder.**  (1) One attribute on one struct.  (2) `[compat] lock = "all-wire"` in `charmi.toml`: every
wire and rpc type of the package.  (3) `pub` API of a library: the lock is the package's public signature set and
`charmi publish` derives the required semver bump from it.  (4) Fleet: locks of *deployed* revisions are fetched
from the registry, so the error says which running version breaks.

**Cost** M.  **Risk** low: opt-in, pure comptime; the hard part is good rules and messages, not machinery.
**Prior art:** `buf breaking`, `cargo-semver-checks`, Elm's enforced semver (API only), Avro schema registries
(run time).  None reports at the declaration from inside the compiler across wire, rpc, db and API with one lock.

## 3. Sealed binaries: the sandbox derived from the capability closure

**Problem.**  OpenBSD's `pledge` and Linux seccomp / Landlock are the best defence against a compromised parser,
and almost nobody uses them: the policy is written by hand, drifts from the code, and a dynamic libc makes the
syscall set unknowable.  A Charmi binary is fully static and every effect starts at an `Env` capability, so the
compiler knows exactly which syscalls the program can make and often with which arguments.

**Before:** no sandbox, or 80 lines of hand-kept seccomp BPF.

**After:**

```charmi
pub fn main(env: Env) !void {
    var l = TcpListener.bind(env.net(), "0.0.0.0:8080")?
    let site = env.fs().open_dir("/srv/site", .ReadOnly)?
    env.seal()        // from here on: only what the rest of the program can reach
    serve(&env, &mut l, &site)
}
```

```
$ charmi build --seal-report
after seal(): accept4 read write close epoll_wait clock_gettime futex exit_group   (9 of 373 syscalls)
              fs: read-only below /srv/site        net: no connect, no bind
              dropped by seal: openat (outside /srv/site), socket, bind, execve, ...
```

**In charmc.**  The call graph gives the set of functions reachable after the `seal()` call (those reachable from
its continuation; a conservative first cut is "reachable from `main` minus functions only called before it").  Each
`std.sys` syscall wrapper is annotated with its number; the reachable set becomes a seccomp-BPF filter emitted as a
`const` table that `seal()` installs.  Capability values created before the seal with comptime-known arguments
(`open_dir("/srv/site", .ReadOnly)`) tighten it to Landlock rules.  A capability that is linear and already consumed
contributes nothing.  macOS gets the report and a generated `sandbox_init` profile; wasm needs nothing.  Vendored C
is the hole: its syscalls are listed per library in `./x deps` metadata and added when the library is linked.

**Scaling ladder.**  (1) `env.seal()`: one line, derived policy.  (2) `--seal-report` in review; the report is a
golden, so a commit that newly reaches `execve` shows up in the diff.  (3) `@seal.forbid(.Exec, .Connect)` on
`main`: reaching one is a compile error with the call path.  (4) Per-request sealing in a worker process for
parsers of untrusted input.

**Cost** M.  **Risk** medium: an over-tight filter kills a process in production; ship `seal(.Audit)` (log, do not
kill) first.  **Prior art:** `pledge` / `unveil` (manual), Deno permissions and WASI (run time, coarse), Go's
unshipped `x/sys` seccomp generators, `sysfilter` (binary analysis after the fact).  No compiler derives the policy.

## 4. Fault sweep: every fallible site fails once

**Problem.**  Error paths are where linear cleanup, `errdefer` and partial writes go wrong, and they are the paths
tests do not reach.  SQLite's quality comes from running every test once per `malloc` and once per I/O call with
that call failing.  Zig offers this for one allocator (`checkAllAllocationFailures`); nobody offers it for all
effects.

In Charmi there are no panics, allocation is fallible, and every other failure enters through `Env`.  So "every way
this test can fail from outside" is a finite, countable list.

**After:**

```
$ charmi test std.json --faults
json: 41 tests, 1,312 fault points (988 alloc, 204 read, 120 write); 1,312 runs each returned an error
FAIL "stream decode": fault 77 (alloc at std/json/stream.charmi:210) returned Ok with 3 of 4 items
  replay: charmi test std.json -k "stream decode" --fault 77
```

**In charmc / std.**  No language change.  The test `Env` wraps the allocator and each capability with a counter.
Run 0 counts the fault points a test reaches; run *k* fails the *k*-th.  The harness asserts: the test body returns
an error (or the test declares `tolerates_faults`), nothing leaks (the testing allocator already checks), and no
linear value was forgotten in `unsafe`.  The compiler adds only the site table (counter id to `file:line`), which the
debug info has.  Runs share one build; the build cache keys the binary, so the sweep is CPU only.

**Scaling ladder.**  (1) `--faults` on one module.  (2) `--faults=sample:200` for large suites.  (3) In the gate
for `std`.  (4) Composes with idea 1: fault points become simulator events.

**Cost** S.  **Risk** low; the sweep is quadratic in the worst case, hence sampling.  **Prior art:** SQLite's OOM
and I/O-error tests, Zig's `checkAllAllocationFailures`, FreeBSD `fail(9)`; all hand-wired to one resource.

## 5. Capability budgets for dependencies

**Problem.**  A supply-chain attack is a compression library that opens a socket.  `cargo-vet`, `govulncheck` and
code review are human processes; Deno's permissions are per process, not per package.  In Charmi a package that is
never handed `env.net()` cannot reach the network, unless it uses `extern` or `unsafe`.  That "unless" is the only
thing to police, and the compiler sees it.

**After** (`charmi.toml`):

```toml
[dependencies]
fastzip = { version = "2.1", allow = [] }             # pure computation: no unsafe, no extern, no Env
pgwire  = { version = "0.9", allow = ["net", "clock"] }
simdkit = { version = "1.0", allow = ["unsafe"] }
```

```
error[K010]: package `fastzip` uses `extern "c" fn getenv`, which its budget (`allow = []`) forbids
  --> ~/.charmi/pkg/fastzip-2.1.3/src/tune.charmi:14:5
   = note: new in 2.1.3 (2.1.2 had no extern declarations)
   = help: pin `fastzip = "=2.1.2"`, or add "extern" to `allow` after reading the change
```

**In charmc.**  Two checks per package, both in `resolve` / `sema` where the facts already exist: (a) no `unsafe`
block or `extern` declaration unless allowed; (b) no function of the package has a parameter, field or return type
that mentions a capability type outside the budget (`Net`, `Fs`, `Clock`, `Process`, ...), found by walking
signatures.  Since capabilities cannot be forged in safe code, (a) and (b) are sound together.  `charmi add` writes
the tightest budget the current version satisfies, so the common case costs the user nothing.

**Scaling ladder.**  (1) `charmi add` fills `allow`.  (2) `charmi audit` prints the budget table of the whole
graph.  (3) Workspace policy: `[policy] deny = ["unsafe"]` except listed packages.  (4) The registry shows each
version's computed budget and flags a release that widens it.

**Cost** S.  **Risk** low.  **Prior art:** Austral (capabilities by convention), Deno, WASI components,
`cargo-geiger` (counts `unsafe`, cannot see effects), Java's removed SecurityManager.  None is a checked line in
the dependency manifest.

## 6. Free laws: tests derived from annotated types

**Problem.**  Every `std.wire` struct should satisfy `decode(encode(x)) == x`, reject every truncation, and never
read past its limit; every `std.json` type, `std.cli` struct and `rpc.Service` has the same kind of law.  Users
write these tests by hand or not at all.  Rust's `proptest` / `arbitrary` need a derive and a test per type; Go's
fuzzer needs a harness per type.

**After:**

```
$ charmi test --laws
wire: 212 types x 4 laws (round trip, truncation, limits, mutation), 200 cases each ... ok
FAIL wire round trip `play.EntityMove`: encode writes `yaw` as i8, decode reads u8
  case: EntityMove { id: 7, yaw: -3, .. }    replay: charmi test --laws -k play.EntityMove --seed 0x2c
```

**In charmc / std.**  Each library exports a comptime `laws(T)` that returns test closures; `std.testing.arbitrary(T,
rng)` builds values by reflection and honours the annotations (`max = 255` bounds the generated string).  The
compiler change is a registry: a `@testing.law_provider` annotation on the library function and a `--laws` runner
pass that instantiates it for every reachable type carrying that library's annotations (the annotation index the
language server already keeps).  Types opt out with `@testing.no_laws("reason")`.

**Ladder.**  (1) `--laws`, zero code.  (2) A user library registers its own law provider.  (3) The same generators
seed the coverage-guided fuzzer of phase 12j, structure-aware for free.

**Cost** S.  **Risk** low (flaky only if a law is wrong; seeds are printed).  **Prior art:** QuickCheck's
`checkers` laws for Haskell type classes; `proptest-derive`.  Neither runs with no test written.

## 7. Session-typed protocols on `std.wire`

**Problem.**  A protocol is packets *and* an order: handshake, then login, then play.  `std.wire` checks the
packets; the order is an enum field and `if state != .Play { return Err(..) }` checks scattered through
`examples/minecraft`.  Rust encodes typestates by hand with a struct per state; session types exist only in
research languages because they need linear values.  Charmi has linear values.

**Before:**

```charmi
match (conn.state, packet) {
    (.Handshake, .Handshake(h)) => { conn.state = if h.next == 2 { .Login } else { .Status } },
    (.Login, .LoginStart(l)) => { .. conn.state = .Play },
    (_, _) => return Err(ProtocolError.UnexpectedPacket),
}
```

**After:**

```charmi
pub const Mc = wire.Session(MC, struct {
    @wire.state(start) pub handshake: struct { recv: Handshake, then: enum { status, login } },
    pub login: struct { recv: LoginStart, send: LoginSuccess, then: play },
    pub play: struct { loop: enum { recv: PlayIn, send: PlayOut } },
})

fn serve(c: Mc.Handshake) !void {          // a linear value: the connection in its first state
    let (hello, next) = c.recv()?
    let login = next.login()?              // consumes `next`; `.status()` was the other choice
    let (start, reply) = login.recv()?
    var play = reply.send(&LoginSuccess { name: start.name })?
    // play.recv() / play.send(..) only: sending LoginSuccess again does not type-check
}
```

**In charmc.**  Nothing new in the language: `wire.Session` is a comptime function that builds one `linear struct`
per state with exactly the methods legal there, using `std.meta.build`.  The work is in diagnostics (the error for
a wrong send must name the protocol state, "connection is in state `play`; `LoginSuccess` is sent in `login`",
which needs backlog item 6, user-span `@compile_error`) and in completion for the generated types.  The dual (the
client's view) is derived from the same declaration, so a test can wire the two together and both ends cannot
disagree.

**Ladder.**  (1) Linear two-party sessions.  (2) Branches and loops.  (3) The run-time fallback for states chosen
by data (`Mc.Any`, one `match`).  (4) `rpc` streaming methods typed as sessions.

**Cost** M.  **Risk** medium: generated-type errors can be unreadable; the ergonomics review decides whether it
ships.  **Prior art:** session types (Honda), Rust's `session-types` / `dialectic` crates (heavy generic encoding,
affine not linear, so a dropped session is not caught), Scribble.

## 8. Mutation testing in the compiler

**Problem.**  Coverage says a line ran, not that a test would notice if it were wrong.  Most Charmi code is written
by agents whose tests are also written by agents; "would any test fail if this `<` were `<=`?" is the question that
matters.  Existing tools (`cargo-mutants`, `go-mutesting`, Stryker) rewrite source and rebuild the world per mutant,
so nobody runs them in the inner loop.

**After:**

```
$ charmi test --mutate std.pipe
318 mutants in the 41 functions changed since origin/master; 301 killed, 9 equivalent (proved), 8 survived
SURVIVED std/pipe/lines.charmi:88:21  `n > self.max` -> `n >= self.max`   covered by: "overlong line is an error"
  help: no test sends a line of exactly `max` bytes
```

**In charmc.**  Mutants are made on CIR, after all checks: flip a comparison, replace a constant by its neighbour,
drop a store, swap `Ok` / `Err` construction, delete a call whose result is unused.  All mutants of a function are
compiled into *one* binary behind a global `mutant_id` switch (mutant schemata), so there is one build and one
codegen; each mutant runs only the tests that cover its function (the per-test coverage map from phase 12m's
affected-test selection).  A mutant whose optimized code is identical to the original is reported as equivalent
instead of surviving.  Mutants on lines inside `unsafe` or marked `@testing.no_mutate` are skipped.

**Ladder.**  (1) `--mutate` on the diff against master: seconds.  (2) A module.  (3) A gate stage that fails when a
lane's own changed lines have survivors.  (4) A score per package in the registry.

**Cost** M.  **Risk** low (a tool; never changes a release build).  **Prior art:** mutant schemata (Untch 1993),
Mull (LLVM IR, C++), `cargo-mutants`.  No language's own test runner has it, and none prunes with a build-tool
coverage map.

## 9. `ensures` contracts proved by ranges or by enumeration

**Problem.**  The range checker removes a bounds check only when it can see the fact locally.  A helper that
returns "an index below 16" loses the fact at the call, so callers write `xs.get(i) ?? 0` for a case that cannot
happen (the "never-taken fallback" of `docs/ergonomics-minecraft.md`).  Dafny, SPARK and Verus solve this with an
SMT solver, which a self-hosted static compiler will not embed.

**Before:**

```charmi
fn nibble(b: u8) u8 { b >> 4 }
let row = TABLE.get(nibble(b) as usize) ?? TABLE[0]      // never taken
```

**After:**

```charmi
fn nibble(b: u8) u8 ensures result < 16 { b >> 4 }
let row = TABLE[nibble(b)]                               // P0001 is gone: the fact crosses the call
```

**In charmc.**  `ensures EXPR` is checked when the function is checked, by the cheapest of three provers, each of
which already exists in some form: (1) the range checker's own flow facts at each `return`; (2) if every parameter
has at most 2^20 combined values (`u8`, `u16`, small enums, `bool`), the comptime evaluator runs the function on
*all* of them, a proof by exhaustion with the build cache remembering the result; (3) otherwise a compile error
that asks for a narrower signature or a checked return (`help: return ?u8, or prove it with a ranged type`).  There
is no run-time check and no `assume`.  Callers get the fact as a flow fact on the result.

**Cost** M for (1) + (3), L with (2) and `requires`.  **Risk** high: specification languages grow without limit;
the proposal is deliberately `ensures` on scalar results only, and the expression language is the range checker's
(comparisons with constants, parameters and `.len`).  **Prior art:** SPARK, Dafny, Verus, Liquid Haskell (all SMT);
Ada range subtypes (run-time checks).  Proof by exhaustive comptime evaluation as a first-class discharge is new.

## 10. Linear handoff: zero-downtime upgrade of a running binary

**Problem.**  A static binary is upgraded by killing it.  Connections drop, caches are cold, and the careful
versions of this (nginx's binary upgrade, HAProxy's seamless reload, Envoy's hot restart) are thousands of lines of
hand-written descriptor passing per project.  Erlang has hot code loading; Rust, Go, Swift and Zig have nothing.

Linearity makes the hard part checkable: a server's live state is a set of linear values, and "every one is either
handed to the successor or closed" is exactly an L0001 obligation.

**After:**

```charmi
const Live = linear struct {
    @handoff.fd listener: TcpListener,
    @handoff.fd conns: List(Conn),
    @handoff.wire sessions: Map(SessionId, Session),     // a std.wire type, compat-locked (idea 2)
    @handoff.rebuild cache: Cache,                       // closed here, rebuilt there
}

pub fn main(env: Env) !void {
    var live = handoff.resume(Live, &env) ?? Live.fresh(&env)?     // Some(..) when started by a predecessor
    match serve(&env, &mut live)? {
        .Upgrade(new_binary) => handoff.exec(live, &env, new_binary)?,   // consumes `live`
        .Stop => live.close(),
    }
}
```

**In charmc / std.**  `std.handoff` is a comptime generator over the struct: file descriptors go through
`SCM_RIGHTS` on a socketpair, `@handoff.wire` fields are encoded with `std.wire`, `@handoff.rebuild` fields are
deinitialized.  A field with none of the three is a compile error at the field.  The successor is started with the
socketpair as a capability; it replies "ready" before the predecessor stops accepting, and a failed start hands
everything back (the predecessor still owns `live` on the `Err` path, which the linearity checker enforces for the
generator's own code).  With idea 2, a `sessions` shape the old binary cannot produce is a build error, not a
3 a.m. one.  The only compiler work is diagnostics for the generated code.

**Ladder.**  (1) Listener only (new connections go to the new binary, old ones drain): 5 lines.  (2) Live
connections.  (3) Application state.  (4) Fleet rollouts driven by `std.rpc` health.

**Cost** L.  **Risk** high: kernel socket state (TLS sessions inside aws-lc, partially read frames) does not all
serialize; step 1 is safe and already valuable.  **Prior art:** Erlang/OTP `code_change`, nginx `USR2`, Envoy hot
restart, `tableflip` (Go library, listeners only).

## 11. Comptime on wasm: compiled, sandboxed, cached generators

**Problem.**  Charmi leans on comptime harder than any of the four (wire, rpc, cli, json, orm are all generators),
and comptime is a tree-walking evaluator.  Zig has the same design and the same cost; Rust compiles proc macros to
native code, which makes them fast but unsandboxed, non-deterministic and uncacheable.  Charmi already has a wasm
backend and already runs a wasm module to bootstrap.

**After:** no source change.

```
$ charmi build --timings
comptime: 4.1 s  ->  0.3 s   (wire.codec(PlayIn): 38 instances from cache, 2 run in wasm)
```

**In charmc.**  A comptime function that is hot (called more than N times, or more than M steps) and *pure by
signature* (no `type` values built, arguments and result serializable: integers, arrays, structs, token lists) is
compiled once with the wasm backend at `-O1` and run in the embedded wasm interpreter that runs the seed.  Results
are keyed by (function hash, serialized arguments) in the build cache, shared through the remote cache.  The wasm
sandbox guarantees what the evaluator guarantees today: no I/O, deterministic, fuel-metered so an endless loop is
still a compile error with a span.  Functions that construct types stay on the evaluator.

**Ladder.**  (1) Invisible speed-up.  (2) `comptime import "gen.wasm"`: a generator shipped prebuilt by a package
(a parser generator, a protobuf compiler) with no build step and no trust, since it has no capabilities.  (3) The
same module format is the fmt-plugin and lint-plugin format of `docs/tooling.md`.

**Cost** L.  **Risk** medium: two evaluators must agree; mitigated by running both in the gate on the comptime
corpus and comparing.  **Prior art:** `watt` (Rust proc macros in wasm, a proof of concept never adopted), Zig's
comptime (interpreted), Jai's bytecode `#run`, D's CTFE, Scala 3 macros (JVM, unsandboxed).

## 12. `std.durable`: one declaration from a file to a replicated log

**Problem.**  Small servers keep state in memory and lose it; the step to SQLite means a schema, an ORM and
migrations; the step after that (replication) is a rewrite.  `examples/raft_kv` and `examples/orm` show both ends
exist in Charmi but share nothing.  No mainstream language has a persistence story that is one line at hobby scale
and the same code at three replicas.

**After:**

```charmi
const Bank = durable.State(struct {
    accounts: Map(AccountId, i64),
    pub fn transfer(self: &mut Self, from: AccountId, to: AccountId, amount: i64) BankError!void { .. }
})

var bank = Bank.open(&env, .File("bank.log"))?       // later: .Sqlite(..), .Raft(peers)
defer bank.close()
bank.transfer(a, b, 100)?      // logged (as a std.wire record of the call), fsynced, then applied
```

**In charmc / std.**  `durable.State` reflects over the `&mut self` methods, as `rpc.Service` does: each becomes a
command record (a `std.wire` struct of its arguments), appended to a log before it is applied; recovery replays the
log over the last snapshot.  The methods must be deterministic, which the compiler can check with the machinery of
idea 5: a command method may not take or reach an `Env` capability ("`transfer` reads the clock; help: pass the
time as an argument so it is logged").  Snapshots are `std.wire` encodings of the struct, compat-locked by idea 2,
so an upgrade that cannot read old state fails at build time.  Backends are a seam: file, SQLite, Raft.

**Ladder.**  (1) `.File`: a log and a snapshot.  (2) `.Sqlite`: transactions and queries beside the state.
(3) `.Raft(peers)`: the same commands replicated.  (4) Read replicas and `rpc` exposure derived from the same
struct.

**Cost** M for the file backend, L with Raft.  **Risk** medium: whole-state-in-memory does not fit every program;
it is a library, not a language commitment.  **Prior art:** Prevayler (Java), event sourcing frameworks, Durable
Objects (a platform), Litestream.  The determinism check by capability typing is what a library elsewhere cannot do.

---

## Ranking

Ordered by (value to a user building a server) / (cost), with what each unlocks for the others:

1. **Deterministic simulation** — the feature people choose a language for; `Env` already paid for it.
2. **Compatibility locks** — small, pure comptime, and ideas 10 and 12 depend on it.
3. **Sealed binaries** — only a static, capability-rooted language can do it; a one-line security story.
4. **Fault sweep** — the cheapest item; it is step 0 of idea 1 and could ride in the same lane.
5. **Capability budgets** — small; the determinism check of idea 12 and the reject check of idea 1 reuse it.
6. **Free laws** — small; raises the floor of every wire / json / cli type at once.
7. **Session-typed protocols** — high delight, but only if the diagnostics are good (needs backlog item 6).
8. **Mutation testing** — most useful to this project itself (agent-written tests).
9. **`ensures` contracts** — removes a real ergonomics wart; highest design risk.
10. **Linear handoff** — step 1 is cheap; the full feature is a phase.
11. **Comptime on wasm** — a performance investment; wait for measurements after incremental sema.
12. **`std.durable`** — a product in itself; best after 2 and 5.

## Top 3 to decide

1. **Deterministic simulation (`charmi test --sim`, with the fault sweep as its first slice).**  Decide: is
   `std.sim` allowed to make `std.thread` spawn through `Env` (a std API change), and is "C libraries are not
   simulated" acceptable for the first cut?  Recommended: yes to both; slice order fault sweep, clock + network,
   fs, threads, record / replay.
2. **Compatibility locks (`@compat.locked`, `compat.lock`, K001).**  Decide: opt-in per type (recommended) or on by
   default for every `@wire.packet` and `rpc.Service` of a package with a version above 1.0.
3. **Sealed binaries (`env.seal()`, `--seal-report`).**  Decide: Linux-only first with audit mode as the default
   (recommended), and whether the seal report becomes a golden that the gate diffs.

Default if nobody answers: the coordinator builds 1 next wave, starting with the fault sweep (idea 4, cost S).
