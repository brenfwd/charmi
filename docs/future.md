# Future features

Ideas the project intends to pursue eventually but has not scheduled.  They are not in `docs/backlog.md`, which holds
known defects and small agreed work.  An entry records the design direction and the reasons, so later work does not
close it off.

## Native plugins

Loading Charmi code at run time from a shared object built by Charmi.

- **Charmi plugins only, not arbitrary system libraries.**  A plugin is a `.so` / `.dylib` built by charmi without a
  libc of its own; it resolves its imports against the host program.  Loading glibc-linked libraries into a static
  (LLVM-libc) program is out of scope: two C libraries in one process disagree on `malloc`, `errno` and thread-local
  storage, and threads made by one have no TLS block for the other.
- **A small loader written in Charmi** (map the `PT_LOAD` segments, apply the x86-64 / aarch64 relative, `GLOB_DAT` and
  `JUMP_SLOT` relocations, resolve symbols against the host's exports; no TLS in plugins).  It works in static and
  dynamic builds alike.  Dynamic builds may instead use the system `dlopen` for the same plugins.
- **Checked at load time.**  The host compares the plugin's library metadata (below) with what it expects (exported
  function types, linearity, `Send`/`Sync`, compiler hash, target) before calling anything, so an ABI mismatch is an
  error value, not a crash on the first call.  A load is a linear handle; unloading consumes it.
- **Trust.**  A plugin's summaries (stack bounds, panic-freedom, borrow effects) are claims the host cannot re-derive:
  loading one is `unsafe`, and `charmi audit` lists plugin loads.
- Considered and not chosen: third-party loaders that bridge to the system `ld.so` from a static binary, FreeBSD's
  `rtld-elf` or bionic's linker (each is tied to its own libc), static glibc's `dlopen` (needs the exact glibc at run
  time; static glibc is rejected).

## Library metadata for prebuilt libraries (`.charmi.meta`)

Prerequisite for plugins, and for prebuilt or closed-source packages.  Today every build sees the whole program from
source (packages are source; the build cache saves the work), which several guarantees rely on.

- **Standard containers.**  Machine code stays in ordinary `.o` / `.a` / `.so` (and Mach-O); a `.charmi.meta` section
  (or sidecar file) carries what a whole-program build would otherwise read from source:
  - the public interface: types, functions, interfaces, linearity, `Send`/`Sync`, `@satisfies`;
  - generic, comptime and macro bodies as serialized syntax trees, so users can instantiate them;
  - per-function summaries: P0202 stack bound, P0201 may-recurse, trap and panic obligations, borrow and linear effects
    on arguments;
  - audit data: `unsafe` sites with their `// SAFETY:` text, externs, `@link` libraries;
  - identity: compiler hash, target and features, a hash of the source it was built from.
- **Exact compiler version only at first** (like Rust's rlib metadata); a stable format is a separate, later decision.
- **Summaries are trusted, not verified,** so prebuilt dependencies appear in `charmi audit` as unverified surface.

## Live reload for `@embed_dir`

rust-embed-style development mode: in a debug build, `@embed_dir`'s `Dir` reads the files from disk at run time so
assets (CSS, HTML) can be edited without rebuilding.  Needs a filesystem capability (`env.fs()`), so the `Dir` API
would gain a capability-taking variant, and debug and release would behave differently (a missing file is a compile
error in release, a run-time `None` in live mode).

## A mimalloc-style correctness allocator

Evolve std's correctness allocator (the `Gpa` behind `--leak-check` and `--c-malloc=charmi`) toward mimalloc's design
rather than porting mimalloc: free lists sharded per page, a separate free list for blocks freed by other threads
(returned to the owning heap later), pages per size class inside larger segments, empty pages returned to the OS
(`madvise`), a cache of large mappings, and branch hints / inlining control on the fast path.  Exact leak accounting
stays available as a mode.  Goal: one allocator with the same behaviour in static, dynamic and macOS builds,
competitive with Scudo / glibc, so it could later become a default.  Needs language hooks for likely/unlikely, forced
inlining and `noinline` on slow paths if absent.  Not chosen: a full port of mimalloc (about 8-10k lines of almost
entirely `unsafe` code, upstream fixes and tuning lost, hardening to maintain).

**User-provided process allocators.**  A user can already write a `mem.RawAllocator` and pass it explicitly, but cannot
replace the process allocator that `env.allocator()` returns, nor what C libraries get.  Make that a one-liner,
designed with the same mechanism the built-in choices use (platform malloc, the correctness allocator, a future
mimalloc-style one), so they are three pre-made instances of it:
- the root package names it, e.g. `[build] allocator = "app.alloc.Mine"` in charmi.toml (or a `pub const
  process_allocator = ...` declaration in the main module, as Rust's `#[global_allocator]`): any type satisfying
  `mem.RawAllocator` plus a zero-state requirement (usable before `main`, from any thread, never freed);
- `--c-malloc=process` routes the C malloc family to that same allocator in static builds, reusing the export
  machinery of `--c-malloc=charmi`, so one allocator serves Charmi and C;
- `--leak-check` wraps whatever allocator is chosen (a counting layer) instead of replacing it;
- checked like the built-ins: thread-safety required (`Sync`), a stack bound (P0202) of its methods within what a C
  caller leaves, no allocation from inside itself.

## Registry, publishing and signing

The build tool is Go-style: dependencies are git repositories (or paths), versions are semver git tags, minimal
version selection picks one version per package, `charmi.lock` pins commit and content hash, `charmi vendor` copies
everything into the tree, private repositories use git's own authentication, and there is no registry and no server.
What comes after:

- **A registry.**  Hosting (an index of small files keyed by package id, immutable archives addressed by content
  hash, the domain, a publish service, the transparency log below), its policy (names, yanking, takedowns), private
  and mirror registries, `--offline` from a mirror.  Git and path sources stay.
- **`charmi publish` / `install`.**  Publishing from a clean checkout after `charmi test`; the compiler's public-API
  diff refusing a breaking change under a minor version bump; `install` / `uninstall` of a package's binaries.
- **Identity beyond the repository URL.**  A package's identity is its repository URL, mapped mechanically to the
  reverse-DNS convention (`github.com/foo/bar` is `com.github.foo.bar`); a registry adds `[package] id` ownership:
  namespace verification for a domain (`charmi namespace verify com.foo`, a DNS TXT record) and `io.github.<user>.*`
  through the GitHub account.
- **A checksum database or module proxy** (Go's sum.golang.org / proxy.golang.org): today a new tag's content is
  trusted on first use (with a warning when it differs from a hash seen before); a transparency-backed checksum
  database makes the first use trustworthy too.
- **Side-by-side major versions** (Go's `/vN` module paths): one major version of a package per build today.
- **Installing a toolchain.**  The toolchain pin only notices a different compiler.  Fetching the pinned one (checked
  against the pin's hash; Go's `toolchain` download, rustup, bazelisk) belongs with releases; semver or edition labels
  join the same `toolchain` key then.
- **Supply-chain checks.**  `audit` flagging dependencies that use `unsafe`, `extern` or `@link` (it already lists the
  program's own unsafe surface) and known-vulnerable versions, and lock diffs that show new transitive packages.
- **Prebuilt packages**, through `.charmi.meta` (above).

Constraints to keep: builds stay offline and reproducible from `charmi.lock` and the cache; a dependency still cannot
see the root's modules or its other dependencies; ad hoc projects need no id, key or account.  Compare Cargo
(crates.io), Go modules, Zig's `build.zig.zon` (URL + hash, no registry), SwiftPM, Maven Central (namespace
verification).

### Package and binary signing without a CA

Packages are identified by reverse-DNS ids (`com.foo.example`).  Signing should prove "whoever controlled foo.com at
the time of publishing signed this", with no certificate authority, and keep proving it after the domain lapses or
changes hands.  Sketch (Sigstore-like transparency, with DNS instead of a CA as the identity root):

- **Key in DNS.**  The publisher puts an Ed25519 public key in a TXT record, e.g.
  `_charmi.foo.com TXT "v=charmi1; k=ed25519; p=<base64>"` (several keys allowed, for rotation).  DNSSEC-signed
  answers are recorded as proof when the zone has them; otherwise the observation is made from several independent
  network vantage points (as multi-perspective domain validation does), so one spoofed resolver is not enough.
- **Signature plus a timestamped observation.**  `charmi publish` signs the archive's content hash.  A transparency log
  (an append-only Merkle log, Rekor / Certificate Transparency style) records the signature, the DNS observation (the
  TXT answer, DNSSEC chain if any, vantage points) and its time, and returns a signed inclusion proof.  The time comes
  from the log's signed tree head, optionally also from an RFC 3161 timestamp server; independent witnesses cosign
  tree heads so the log cannot fork its history unseen.
- **Verification needs no CA and no live DNS.**  `charmi fetch` checks the signature, the inclusion proof, the
  timestamp, and that the recorded observation at that time named this key for this domain.  A release stays valid
  after the domain expires or is sold; a new owner's key is valid only from its own first observation on.
- **Pinning and rotation.**  `charmi.lock` records each dependency's id and key fingerprint (trust on first use, like
  SSH known_hosts).  A new key for the same id is accepted silently only with a rotation statement signed by the old
  key; otherwise the tool shows the change (new DNS observation, its date, the gap) and asks.  Revocation is a log
  entry ("key K compromised since T"): releases signed with K after T are rejected, earlier ones flagged.
- **Namespaces without a domain** (`io.github.<user>.*`): an OIDC identity (the GitHub account) replaces the DNS
  observation, as in Sigstore's keyless flow; same log and timestamps.
- **Binaries too.**  `charmi build --sign` signs executables the same way; with reproducible builds, anyone can
  rebuild from the signed source and compare, and the log can carry rebuilders' attestations.

Ease of adoption comes first.  None of this may stand between a newcomer and a working project; the cost appears only
when publishing, and even then the default path takes one command:

- **Ad hoc and local projects need nothing.**  `charmi new kv` writes `name = "kv"`, no `id`, no keys, no DNS; path and
  git dependencies work as today (git ones pinned by commit and content hash in `charmi.lock`).  Signing is never
  checked for path dependencies and only reported (not enforced) for git ones.
- **`id` is optional until `charmi publish`,** which proposes one: "no id set; publish as io.github.alice.kv? [Y/n]"
  after `charmi login` (GitHub OIDC).  That namespace is keyless: the signature is made with a short-lived key bound to
  the login, so the publisher never handles a key or a DNS record.
- **A domain namespace is an upgrade, done once:** `charmi namespace verify com.foo` prints the TXT record to add,
  checks it, and from then on publishes under `com.foo.*` sign with the DNS-published key.
- **Consumers see nothing when all is well:** verification is on by default and silent on success; a failure says
  what changed and how to accept it, in one screen.
- **Quality still holds where it matters:** the registry accepts only signed, logged releases (keyless counts), and
  `charmi audit` lists any unsigned git dependencies so a team can decide to forbid them in CI.

Compare Sigstore (cosign, Rekor, Fulcio), Go's checksum database (transparency without publisher signatures), TUF
(role keys, freshness), and Maven Central (PGP plus namespace verification by DNS TXT).  The first decision is whether
the log is run by the registry (simple) or is an independent service with witnesses from day one (stronger, more to
operate).

## Documentation generator follow-ups

`charmi doc` writes a static HTML site of a package's public items with their doc comments, runs the examples in doc
comments as tests, and links types.  What is left:

- module imports on the page; lifted examples run after items; examples of items that are not shown (private items,
  `extern`, nested members; `--private`); `~~~` fences; the column of an unresolved link through the diagnostic
  renderer;
- a flat side bar (nest it, collapse std); the type signature's body line; the summary shows raw Markdown;
- generate the std reference (`docs/std`) from the sources instead of writing it by hand.

## Remote execution and a build daemon

The build tool has a remote *cache* (content-addressed entries any machine with the same inputs can use).  After it:
**remote execution** in the style of Bazel's Remote Execution API: a compile's input log is already an exact action
description, so a worker pool could run compiles near the cache; and a **shared build daemon** that keeps the parsed
and checked std and the workspace's module graph in memory across commands and editors (the language server is a first
user).  Both stay opt-in and invisible to a single-package project.  A REAPI gRPC cache is deferred with them.

## Per-declaration type checking

Incremental semantic analysis at the granularity of one declaration, so that an edit to one function body re-checks
that function (and only the declarations whose answers it changes), not the module.  Today the stage caches make a
one-function edit skip the front stages' work, but sema re-runs for the whole program; a per-declaration redesign is
what a sub-300 ms re-check needs.

- **Queries with recorded dependencies** (rustc's query system with red/green marking, Zig's per-`Decl` incremental
  analysis): each declaration's signature, body check and facts are a cached answer keyed by the inputs it read; an
  edit invalidates the answers whose inputs changed and recomputes on demand.
- **Prerequisites:** function-relative spans (a body edit must not shift every later span), deterministic type ids (the
  checkers intern types, so a cached answer must not depend on interning order: content keys or a per-declaration id
  space), callee facts as explicit keyed inputs, and a per-function closure counter.
- **Comptime and macros** make dependencies dynamic: a comptime evaluation records the declarations it read; macro
  expansions are keyed by their input tokens.
- **The language server is the first user:** an editor keeps the query database in memory across edits, so the win
  shows there before the command-line cache stores it on disk.

## Sealed binaries: what is left

A Charmi binary is fully static and every effect starts at an `Env` capability, so the compiler knows which system
calls the program can make.  `env.seal()` installs a seccomp allowlist derived from that closure, and `charmi build
--seal-report` prints it ([by example 58](by-example/58-sealed-binaries.md)).  Left to build: file-path rules
(Landlock); narrowing the allowlist to what is reachable after the `seal()` call instead of in the whole program;
and `@seal.forbid(.Exec)`, which would make the absence of a capability a claim the compiler checks.

## Fault sweep: every fallible site fails once

Error paths are where linear cleanup, `errdefer` and partial writes go wrong, and tests do not reach them.  Without
panics, with fallible allocation, and with every other failure entering through `Env`, "every way this test can fail
from outside" is a finite, countable list.  `charmi test --sweep` would run each test once per fallible site (each
allocation, each I/O call) with that one site failing, and report the sites whose failure leaks, crashes or corrupts.
SQLite does this by hand for `malloc` and I/O; Zig offers it for one allocator.

## Capability budgets for dependencies

A package that is never handed `env.net()` cannot reach the network unless it uses `extern` or `unsafe`, and the
compiler sees exactly that.  A `[capabilities]` table in `charmi.toml` would state what each dependency may use
(`net`, `fs`, `spawn`, `unsafe`) and fail the build when the dependency graph needs more, with `charmi audit` showing
the difference after an update.  It makes a supply-chain change (a compression library that starts opening sockets)
a build error instead of a code-review task.

## Laws derived from annotated types

Every `std.wire` struct should satisfy `decode(encode(x)) == x`, reject every truncation and never read past its
limit; `std.json` types, `std.cli` structs and `rpc.Service`s have laws of the same kind.  A test mode would derive
these checks from the type's annotations and generate inputs by reflection, so `@wire.message` on a type is enough to
have it round-trip tested without a hand-written test or harness per type.

## Session-typed protocols on `std.wire`

A protocol is packets and an order: handshake, then login, then play.  `std.wire` checks the packets; the order is an
enum field and `if state != .Play` checks scattered through the program.  Linear values can make the order a type: each
state is a linear type whose methods consume it and return the next state, so sending a packet in the wrong state, or
dropping a connection mid-handshake without closing it, is a compile error (L0001) rather than a runtime check.

## Mutation testing in the compiler

Coverage says a line ran, not that a test would notice if it were wrong.  `charmi test --mutate` would flip operators
and constants in the checked CIR (`<` to `<=`, `+` to `-`) and re-run only the tests that reach the mutated function,
so the question "would any test fail if this were wrong?" is cheap enough for the inner loop, unlike tools that rewrite
source and rebuild the world per mutant.

## `ensures` contracts proved by ranges or by enumeration

The range checker removes a bounds check only when it sees the fact locally.  A helper that returns "an index below 16"
loses the fact at the call, so callers write `xs.get(i) ?? 0` for a case that cannot happen.  An `ensures` clause on a
function (`ensures result < 16`) would be proved by the range analysis (or by enumerating a small domain at compile
time, with no SMT solver) and then assumed at every call site, which also lets `Range` types flow through helpers.

## Linear handoff: zero-downtime upgrade of a running binary

A static binary is upgraded by killing it; connections drop and caches go cold.  A server's live state is a set of
linear values, and "every one is either handed to the successor process or closed" is an L0001 obligation the compiler
can check.  A handoff module in std would pass listening sockets, accepted connections and serialized state to a new
binary over a Unix socket (what nginx's binary upgrade and HAProxy's seamless reload do by hand), with the old process
exiting only when every linear value has moved.

## Comptime on wasm: compiled, sandboxed, cached generators

Comptime is a tree-walking evaluator, and the wire, rpc, cli, json and orm generators lean on it heavily.  Charmi
already has a WebAssembly backend and runs a wasm module to bootstrap.  Compiling a comptime function to wasm and
running it in an embedded interpreter would make generators faster, sandboxed (no host access beyond what comptime
allows today), deterministic and cacheable by the hash of their inputs, with no change to source.

## Durable state: one declaration from a file to a replicated log

Small servers keep state in memory and lose it; the step to SQLite needs a schema, an ORM and migrations; the step after
that (replication) is a rewrite.  A durable store declared once (`Store(State)`, with `State` an annotated
struct and its updates as typed commands) would persist to a file for one process, to SQLite when it must be
queried, and to a replicated log when given peers, with the same application code at each level.

## Typed HTTP handlers and OpenAPI

Routing is `http.get("/api/state", handler)`; the handler body still checks, parses, maps errors and serializes by
hand.  A handler `fn(Req) !Resp` over annotated request and response types would derive the extractor glue, the error to
status mapping (an enum annotation) and the JSON, and the same reflection would emit an OpenAPI document and a typed
`fetch` client for a browser front end.

## `charmi expand` and generated members in the language server

`charmi expand TYPE|FN` would print what comptime generated for a declaration (wire codec, cli parser, derived
`deinit`, HTTP glue) as formatted Charmi, as `cargo expand` does, and the editor would show the same on hover.  Every
generated member would complete and carry hover text saying which rule or annotation produced it; an annotation
argument would complete from the annotation type's fields.

## Scripts and tools

`charmi run FILE.charmi` exists.  Around it, small additions in the manner of uv and Deno: a `#!/usr/bin/env charmi run`
first line with the binary cached by content so the second start is instant; dependencies in `//! dep: ...` lines at
the top of a script, locked beside the file; `charmi x PKG@VERSION ARGS` to run a tool once; `charmi install PKG` into
a per-user bin directory; and `[tasks]` in `charmi.toml` run by `charmi task NAME`.  Top-level statements are not
proposed: one way to start a program.

## Range analysis across calls

The range analysis is intraprocedural.  Summaries of small functions (the result's range as a function of the
arguments' ranges) would carry facts across calls without annotations; `ensures` (above) is the explicit form.

## Async/await around linear futures

Concurrency today is fibers (blocking calls park the fiber) and threads, with no coloured functions.  If event loops
prove too painful, async/await would be designed around linear futures: a future that must be awaited or cancelled,
checked like any other linear value.

## A Windows target

Targets are Linux (x86-64, aarch64), macOS (aarch64) and `wasm32-wasi`.  Windows needs a `std.sys` backend (files,
sockets, threads, processes), a linker path for COFF, and an LLVM-libc configuration for the platform.

## Plans for the standard library

**`std.compat`.**  A `[compat]` table in `charmi.toml` that names the locks of a package; `charmi compat update` to
rewrite the lock files after a reviewed change; locks for rpc and db surfaces, not only `std.wire` messages; a semver
level derived from the public API's difference between two versions; locks of deployed revisions, so a service can
check a new revision against every revision still running.

**`std.rpc`.**  Streams (server, client and bidirectional); a Noise transport next to TLS; concurrency across
connections of one server; seams for authentication and policy beyond mutual TLS (tokens, trust on first use),
quotas, load balancing and retries.

**`std.http` and the `web` package.**  TLS in the server, HTTP/2, one scheduler per core, connection pooling in the
client, middleware as route tuples; precompressed assets, a typed `fetch` client generated from the route table, a
client-certificate provider for `web.auth`, and session replay ([proposal](proposals/pkg-replay.md)).

**`std.db.orm`.**  PostgreSQL and MySQL dialects beside SQLite: the grammar and the type tables are per dialect by
design ([docs/design/sql-compiler.md](design/sql-compiler.md)).

**`std.sync`.**  Cancellation as an error of `recv` and `send`, a deadline on a scope, `select` arms for a scope's
cancellation and for a socket becoming readable, and a broadcast channel whose slow receivers learn how many values
they missed.

**`std.table`.**  A struct type built from a table's columns at compile time, so that each row is a typed struct.

**`std.crypto`.**  A FIPS mode: a build that links aws-lc's validated module and refuses the primitives outside it.

**`std.wire`.**  A version table for ids that change between protocol versions, so one message type serves several
versions of a protocol with the right id for each.

**`std.cli`.**  A `NAME.toml(5)` man page for the config file; completions of the config file's keys; a cross-field
`check` method on the options struct; `cli.reload` for a running daemon; `charmi run --env-file`; arrays of tables in
the config file; per-option `[file: key]` notes in `--help`.

## Growable stacks for recursion

`@recursive(max_depth = N)` bounds the stack of a recursive function and turns a deeper call into an error value.
`@recursive(grow)` would grow the stack in segments on demand instead.  The attribute and the `max-grow-stack`
setting are parsed, but the run time behind them is not built: using it is the error F0204.

## Importing C headers

Today C is reached through `extern "c"` declarations, `@repr(c)` types, `@link` and the declarations `charmi bindgen`
writes from a header.  [docs/proposals/c-interop.md](proposals/c-interop.md) designs the next step: importing a
header directly, a per-library file of ownership facts, and C handles as linear values.

## Typestate declarations

`@sealed linear` types with consuming methods express typestates today
([docs/design/linear-sugar.md](design/linear-sugar.md)).  A declarative form would generate the state types and
their transitions from one table.

## Deterministic simulation beyond the scheduler

`charmi test --sim` seeds the fiber schedulers, and a manual clock gives virtual time.  Next: a virtual
`env.clock()`, an in-memory network and file system, fault injection, a sweep over many seeds in one command, and
recording an `Env` to replay it.

## More of `charmi code`

Queries for callers and implementations, structural search and rewrite, extract and inline refactorings, filters on
`find` and `diag`, stable names for fixes and the sites they apply to, and a daemon that keeps checked modules in
memory across commands and workspaces.

## More of `charmi package`

A Windows target (an archive layout, a service wrapper, an installer); generated CI workflows; `tar.zst` archives;
more sections in the generated man page and a page for the config file; PowerShell completions; a software bill of
materials; notarization on macOS.

## Recursive comptime builders

A comptime builder that calls itself with lazily evaluated arguments, so recursive type and value constructors need no
explicit unrolling.
