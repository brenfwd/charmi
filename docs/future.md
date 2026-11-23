# Future features

Ideas the project intends to pursue eventually but has not scheduled. They are not on the roadmap (spec §11) and not
in docs/backlog.md (which holds deferred findings and small agreed work). An entry moves to the roadmap only when the
user schedules it; until then it records the design direction and the reasons, so later work does not close it off.

## Native plugins

Loading Charmi code at run time from a shared object built by Charmi (user 2026-11-03: "nice to have in the future").

- **Charmi plugins only, not arbitrary system libraries.** A plugin is a `.so` / `.dylib` built by charmi0/charmc
  without a libc of its own; it resolves its imports against the host program. Loading glibc-linked libraries into a
  static (LLVM-libc) program is out of scope: two C libraries in one process disagree on `malloc`, `errno` and thread-local
  storage, and threads made by one have no TLS block for the other.
- **A small loader written in Charmi** (map the `PT_LOAD` segments, apply the x86-64 / aarch64 relative, `GLOB_DAT` and
  `JUMP_SLOT` relocations, resolve symbols against the host's exports; no TLS in plugins). It works in static and
  dynamic builds alike. Dynamic builds may instead use the system `dlopen` for the same plugins.
- **Checked at load time.** The host compares the plugin's library metadata (below) with what it expects (exported
  function types, linearity, `Send`/`Sync`, compiler hash, target) before calling anything, so an ABI mismatch is an
  error value, not a crash on the first call. A load is a linear handle; unloading consumes it.
- **Trust.** A plugin's summaries (stack bounds, panic-freedom, borrow effects) are claims the host cannot re-derive:
  loading one is `unsafe`, and `charmc audit` lists plugin loads.
- Considered and not chosen: third-party loaders that bridge to the system `ld.so` from a static binary (for example
  detour, Cosmopolitan's `cosmo_dlopen`), FreeBSD's `rtld-elf` or bionic's linker (each is tied to its own libc), static
  glibc's `dlopen` (needs the exact glibc at run time; static glibc is rejected, D-448).

## Library metadata for prebuilt libraries (`.charmi.meta`)

Prerequisite for plugins, and for prebuilt or closed-source packages. Today every build sees the whole program from
source (packages are source, 7a; 7c caches the work), which several guarantees rely on.

- **Standard containers.** Machine code stays in ordinary `.o` / `.a` / `.so` (and Mach-O); a `.charmi.meta` section
  (or sidecar file) carries what a whole-program build would otherwise read from source:
  - the public interface: types, functions, interfaces, linearity, `Send`/`Sync`, `@satisfies`;
  - generic, comptime and macro bodies as serialized syntax trees, so users can instantiate them;
  - per-function summaries: P0202 stack bound, P0201 may-recurse, trap and panic obligations, borrow and linear effects
    on arguments;
  - audit data: `unsafe` sites with their `// SAFETY:` text, externs, `@link` libraries;
  - identity: compiler hash, target and features, a hash of the source it was built from.
- **Exact compiler version only at first** (like Rust's rlib metadata); a stable format is a separate, later decision.
- **Summaries are trusted, not verified,** so prebuilt dependencies appear in `charmc audit` as unverified surface.
- Best written after Phase 8: charmc is where these structures are serialized.

## Live reload for `@embed_dir` (user 2026-11-07: future work)

rust-embed-style development mode: in a debug build, `@embed_dir`'s `Dir` reads the files from disk at run time
so assets (CSS, HTML) can be edited without rebuilding.  Needs a filesystem capability (`env.fs()`), so the
`Dir` API would gain a capability-taking variant, and debug and release would behave differently (a missing file
is a compile error in release, a run-time `None` in live mode).  Revisit after phase 9a ships.

## A mimalloc-style correctness allocator (user 2026-11-07: future, after the bootstrap; no full port)

Evolve std's correctness allocator (the Gpa behind `--leak-check` and `--c-malloc=charmi`, D-228, 7h's D-519..D-523)
toward mimalloc's design rather than porting mimalloc: free lists sharded per page, a separate free list for blocks
freed by other threads (returned to the owning heap later), pages per size class inside larger segments, empty pages
returned to the OS (`madvise`), a cache of large mappings, and branch hints / inlining control on the fast path.
Exact leak accounting stays available as a mode.  Goal: one allocator with the same behaviour in static, dynamic
and macOS builds, competitive with Scudo / glibc, so it could later become a default.  Needs: language hooks for
likely/unlikely, forced inlining and `noinline` on slow paths if absent (each a small slice); a ported stress suite
(mimalloc's tests as a reference).  Not chosen: a full port of mimalloc (about 8-10k lines of almost entirely
`unsafe` code, upstream fixes and tuning lost, our own security hardening to maintain).  Also a useful large
`unsafe`-heavy program for testing charmc.  Revisit after 8z (bootstrap).

**User-provided process allocators (user 2026-11-07: "would want to easily allow the user to provide their own").**
Today a user can already write a `mem.RawAllocator` and pass it explicitly (tests/run/std_user_allocator.charmi),
but cannot replace the process allocator that `env.allocator()` returns, nor what C libraries get.  Make that a
one-liner, designed with the same mechanism the built-in choices use (platform malloc, the correctness allocator,
the future mimalloc-style one), so they are just three pre-made instances of it:
- the root package names it, e.g. `[build] allocator = "app.alloc.Mine"` in charmi.toml (or a `pub const
  process_allocator = ...` declaration in the main module, as Rust's `#[global_allocator]`): any type satisfying
  `mem.RawAllocator` plus a zero-state requirement (usable before `main`, from any thread, never freed);
- `--c-malloc=process` (or `program`) routes the C malloc family to that same allocator in static builds, reusing
  7g's export machinery (std/heap/cexport.charmi), so one allocator serves Charmi and C;
- `--leak-check` wraps whatever allocator is chosen (counting layer) instead of replacing it, so a user allocator
  still gets leak reports;
- checked like the built-ins: thread-safety required (`Sync`), stack bound (P0202) of its methods within what a C
  caller leaves (D-336), no allocation from inside itself;
- follows CLAUDE.md's ergonomics gate (before/after: swapping in an arena-per-request or a bump allocator for a
  short-lived tool should be one line).

## A WebAssembly bootstrap seed (user 2026-11-07: the eventual bootstrap goal; future work)

Zig's approach (`zig1.wasm` + its own wasm2c): keep a wasm build of the previous working compiler in the repository
and bootstrap from it, so building Charmi from source needs a C compiler (or a wasm runtime) and LLVM, not Python
or an earlier Charmi binary.  Replaces the Python seed charmi0 (tag `charmi0-seed-1`) as the root of the bootstrap (done: D-1951, and since D-3353 the only seed).
Pieces:
- a `wasm32-wasi` target for std and the compiler (spec §11's unticked "WebAssembly target"); LLVM 22.1.0 and
  llvmlite both have the WebAssembly backend (checked 2026-11-07).  Under WASI the seed has files, args and env but
  no process spawn, sockets, mmap or (by default) threads, so a small driver links what it emits;
- charmc buildable without std.llvm: front end, sema, CIR and 8v's LLVM IR text writer, emitting IR text that the
  host toolchain compiles;
- a seed runner: our own small wasm2c in C committed to the repo (only `cc` needed) or a wasm runtime (wasmtime;
  a third-party binary);
- stack bounds (P0202) and frame-size-dependent sizes without LLVM in the seed: a trusted mode with fixed
  conservative stacks (the native stage-2/3 rebuild produces the real compiler and the identity check), or two
  passes through the host's `llc`;
- a seed update process: a committed, compressed `charmc.wasm`, refreshed only when the language changes in ways
  the old seed cannot compile; CI checks it rebuilds bit-for-bit from the commit it records.
Compatibility kept now: docs/checklists/phase8-plan.md "Wasm seed compatibility".

## Registry, publishing and signing (user 2026-11-07, 2026-11-11: future work)

**Status (user decision 2026-11-11, D-2004).**  Phase 12's v0 is Go-style: dependencies are git repositories (or
paths), versions are semver git tags, minimal version selection picks one version per package, `charmi.lock` pins
commit and content hash, `charmi vendor` copies everything into the tree, private repositories use git's own
authentication, and there is no registry and no server (docs/checklists/phase12-build-tool.md, slices 12c and 12g).
What the 2026-11-07 entry asked for and v0 delivers: everyday commands (`add`, `remove`, `update`, `tree`, `vendor`,
`new` / `init`), version resolution across the graph (MVS over tags instead of first-source-wins and `K0101`),
workspaces and features (12e, 12f).  This entry keeps what comes after v0:

- **A registry.**  Hosting (an index of small files keyed by package id, immutable archives addressed by content
  hash, the domain, a publish service, the transparency log below), its policy (names, yanking, takedowns), private
  and mirror registries, `--offline` from a mirror.  Git and path sources stay.
- **`charmi publish` / `install`.**  Publishing from a clean checkout after `charmi test`; the compiler's public-API
  diff refusing a breaking change under a minor version bump; `install` / `uninstall` of a package's binaries.
- **Identity beyond the repository URL.**  In v0 a package's identity is its repository URL, mapped mechanically to
  the reverse-DNS convention (`github.com/foo/bar` is `com.github.foo.bar`, D-2004); a registry adds `[package] id`
  ownership: namespace verification for a domain (`charmi namespace verify com.foo`, a DNS TXT record) and
  `io.github.<user>.*` through the GitHub account (D-2002, D-2003).
- **A checksum database or module proxy** (Go's sum.golang.org / proxy.golang.org): v0 trusts on first use
  knowingly (a warning when a tag's content differs from a hash seen before); a transparency-backed checksum
  database makes the first use trustworthy too.
- **Side-by-side major versions** (Go's `/vN` module paths): v0 allows one major version of a package per build and
  names who wants which when two are asked for.
- **Installing a toolchain.**  The toolchain pin (12n, D-2098) only notices a different compiler.  Fetching the pinned
  one (a release tag's binary, checked against the pin's hash; Go's `toolchain` download, rustup, bazelisk) belongs
  with releases and the registry-free fetch of a tag; semver or edition labels join the same `toolchain` key then.
- **Supply-chain checks.**  `audit` flagging dependencies that use `unsafe`, `extern` or `@link` (it already lists the
  program's own unsafe surface) and known-vulnerable versions, and lock diffs that show new transitive packages.
- **Prebuilt packages**, through `.charmi.meta` (above).

Constraints to keep: builds stay offline and reproducible from `charmi.lock` and the cache; a dependency still cannot
see the root's modules or its other dependencies; ad hoc projects need no id, key or account (D-2003).  Compare Cargo
(crates.io), Go modules (the proxy and the checksum database), Zig's `build.zig.zon` (URL + hash, no registry),
SwiftPM, Maven Central (namespace verification).

### Package and binary signing without a CA (user 2026-11-11: future work)

Packages are identified by reverse-DNS ids (`com.foo.example`, Phase 12).  Signing should prove "whoever controlled
foo.com at the time of publishing signed this", with no certificate authority, and keep proving it after the domain
lapses or changes hands.  Sketch (Sigstore-like transparency, with DNS instead of a CA as the identity root):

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
- **Binaries too.**  `charmi build --sign` signs executables the same way; with reproducible builds (spec 8.6), anyone
  can rebuild from the signed source and compare, and the log can carry rebuilders' attestations.

**Ease of adoption comes first (user 2026-11-11).**  None of this may stand between a newcomer and a working
project; the cost appears only when publishing, and even then the default path takes one command:

- **Ad hoc and local projects need nothing.**  `charmi new kv` writes `name = "kv"`, no `id`, no keys, no DNS;
  path and git dependencies work as today (git ones pinned by commit and content hash in `charmi.lock`).  Signing is
  never checked for path dependencies and only reported (not enforced) for git ones.
- **`id` is optional until `charmi publish`,** which proposes one: "no id set; publish as io.github.alice.kv? [Y/n]"
  after `charmi login` (GitHub OIDC).  That namespace is keyless: the signature is made with a short-lived key bound to
  the login, so the publisher never handles a key or a DNS record.
- **A domain namespace is an upgrade, done once:** `charmi namespace verify com.foo` prints the TXT record to add,
  checks it, and from then on publishes under `com.foo.*` sign with the DNS-published key.
- **Consumers see nothing when all is well:** verification is on by default and silent on success; a failure says
  what changed and how to accept it, in one screen.
- **Quality still holds where it matters:** the registry accepts only signed, logged releases (keyless counts), and
  `charmi audit` lists any unsigned git dependencies so a team can decide to forbid them in CI.

Prerequisites: the Phase 12 registry and publish slices (reverse-DNS ids, content-addressed archives, the index).
Compare Sigstore (cosign, Rekor, Fulcio: OIDC identity, short-lived certs), Go's checksum database (sum.golang.org:
transparency without publisher signatures), TUF (role keys, freshness), and Maven Central (PGP plus namespace
verification by DNS TXT).  The first decision: whether the log is run by the registry (simple) or is an independent
service with witnesses from day one (stronger, more to operate).

## An HTML documentation generator (user 2026-11-10: future work)

Planned as Phase 12 slice 12k (`charmi doc`, local HTML; docs/checklists/phase12-build-tool.md), 2026-11-11.  Unit 1
landed the site and doc examples as tests (docs/checklists/phase12k-doc.md, D-2082, D-2083); what follows is the
whole plan, its remaining parts are units 2 and 3 there.

`///` doc comments attach to items (spec 2) and the language server shows them on hover, but nothing renders them as
documentation. A `charmc doc` command (a tool in the style of `charmc fmt` and `charmc audit`, written in Charmi on
top of the compiler's own parse and type information) should produce a static HTML site:

- **Per package and module.** An index of modules, then one page per module listing its public items (functions,
  types, constants, interfaces, macros) with signatures printed as the compiler prints types, and the doc comment
  rendered as Markdown. Private items are left out unless `--private` is given.
- **Cross-links.** Types in signatures and `[`name`]` references in doc comments link to the item's page, including
  items of dependencies and of `std`; a reference that resolves to nothing is a warning, not a silent dead link.
- **Examples that are tests.** Fenced code blocks in doc comments are compiled and run by `charmc test` (or
  `charmc doc --check`), so examples cannot rot; a block can be marked to be shown only.
- **Search.** A client-side index (a small JSON file and a few lines of script, no server), plus a source view that
  links each item to its definition line.
- **Language-specific facts.** Show what readers need and other generators omit: which parameters are linear (must be
  released), which errors a function returns (the inferred error set, spec 5), whether it allocates (takes an
  `Allocator`), whether it is `unsafe`, and the `@comptime` parameters.
- **Reproducible and offline.** The output is a pure function of the sources and `charmi.lock` (deterministic, no
  network, no timestamps), so a docs build can be checked in CI and diffed; the std reference (docs/std/index.md) can
  then be generated from the source instead of written by hand.

Prerequisites: the doc comments are kept in the AST (the formatter already preserves them), and the slice that adds
field and item annotations (Phase 11q) decides how a doc comment is attached to reflected items. `rustdoc`, `godoc`,
`zig autodoc` and `odin doc` are the models; the design note should say what each does for examples and cross-links.

## Remote execution and a build daemon (user 2026-11-11: future work)

Phase 12 gives monorepos a remote *cache* (slice 12l: content-addressed entries any machine with the same inputs can
use, D-2005).  After it: **remote execution** in the style of Bazel's Remote Execution API (REAPI): a compile's
inputs (its input log, 12a) are already an exact action description, so a worker pool could run compiles near the
cache; and a **shared build daemon** that keeps the parsed and checked std (12b) and the workspace's module graph in
memory across commands and editors (the language server is a first user).  Both stay opt-in and invisible to a
single-package project.
12l's remote entries (`<URL>/<ns>/<key>`, D-2090) are the cache such a worker pool would read and write; a REAPI
gRPC cache is deferred with it.


## Per-declaration type checking (user 2026-11-11: future work)

Incremental semantic analysis at the granularity of one declaration, so that an edit to one function body re-checks
that function (and only the declarations whose answers it changes), not the module.  It is what "< 300 ms after a
one-function edit" (phase 12b's original acceptance) needs: 12b measured that a whole-program `check` of
examples/minecraft takes 3.8 s with a release charmc (2.05 s after a one-function edit with the stage caches), sema
alone ~45% of it, and judged per-declaration sema a redesign of about 30-40 agent-hours, so 12b's acceptance became
stage-level instead (D-2010: after a one-function edit the checker stages take at most 10% of their cold time).

Shape, from D-2010's design review and how others do it:
- **Queries with recorded dependencies** (rustc's query system with red/green marking, Zig's per-`Decl` incremental
  analysis): each declaration's signature, body check and facts are a cached answer keyed by the inputs it read; an
  edit invalidates the answers whose inputs changed and recomputes on demand.  Go gets most of the benefit at package
  granularity; Charmi's modules are larger, so declaration granularity is the target.
- **Prerequisites already named by 12b:** function-relative spans (a body edit must not shift every later span),
  deterministic type ids (the checkers intern types, so a cached answer must not depend on interning order: content
  keys or a per-declaration id space), callee facts as explicit keyed inputs (`callable_once`, `thread_spawn`, a
  function's `thread_entries`, whether a file is std's, `std_nominals`; not `instance_notes` or closure symbols), and a
  per-function closure counter.
- **Comptime and macros** make dependencies dynamic: a comptime evaluation records the declarations it read; macro
  expansions are keyed by their input tokens.
- **The language server is the first user:** an editor keeps the query database in memory across edits, so the win
  shows there before the command-line cache stores it on disk.
