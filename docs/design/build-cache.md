# Build cache

## The rule

See spec 8.7.  The cache is an optimisation and nothing else: a compile with it reports the same diagnostics, exits
with the same status, writes the same files and prints the same output as the same compile without it.

- **Namespaces.**  `ast` (parse of a file that parsed cleanly), `obj` (the object LLVM made from one IR text, with its
  frame sizes), `build` (a whole compile: diagnostics, the facts back end needs, the object's key, and the input
  log), `check` (what the three CIR checkers did to each function), `gen` (generator outputs), and `fmt`, `std-ast` and
  `pkg` (formatter results, the standard library's
  parse, the package cache).  Name resolution, sema,
  comptime and lowering are not cached: their results depend on the whole program.
- **Keys are inputs.**  A key holds the compiler's identity (the hash of the executable, which links its LLVM), the
  optimisation level, `-g`, the target triple, CPU and features, the option values, the standard library and package
  cache locations, and what is being made.  An `obj` key is the IR's hash plus what LLVM's output depends on (level,
  `-g`, target, CPU, compiler).  A `check` key is a
  fingerprint of everything that checker can read for that function.
- **The input log.**  A `build` entry also holds every question the front end asked of the file system and its
  answer: does this file exist, what are the directory's names, what is the hash of these bytes, what do the `@link`
  libraries export.  A hit replays the log; any difference is a miss.  Failed probes are in the log, so creating a
  file that would shadow or satisfy an import is a miss.  A compile that ran `git` or saw a file change while it ran
  stores nothing.
- **Entries are relocatable.**  No key, log or entry holds an absolute path, a user name, a host name or `$HOME`.
  Paths under the package root, the repository, std, the package and library caches and `$HOME` are replaced by anchor
  tokens and expanded at replay.  A compile whose output still contains an anchor directory (debug info, a path a
  macro read) is pinned to those anchors and misses elsewhere.
- **Entries are immutable and whole.**  Written to a temporary file and renamed, with a header naming namespace,
  format and key and the payload's hash; a short, corrupt or misfiled entry is a miss.  A new key scheme is a new
  format word; old entries are ignored.
- **Local store.**  Mode 0700, used only when owned by the user, size-capped (`CHARMI_CACHE_MAX`, default 10 GiB) with
  oldest-first eviction
  by one process at a time.  `--no-cache` and `CHARMI_NO_CACHE=1` switch it off, `--no-remote-cache` and
  `CHARMI_NO_REMOTE_CACHE=1` skip the remote; `--explain-cache` says why a compile
  missed, naming the first changed input.
- **Remote cache** (opt-in: `CHARMI_REMOTE_CACHE=URL` or `[cache] remote`).  `GET` reads, `PUT` writes (only with
  `CHARMI_REMOTE_CACHE_WRITE=1` or `--remote-cache-write`), the body is the
  local entry byte for byte, 404 is a miss.  `https`, or `http` to this machine only, or a `file:///` directory.  A
  remote entry is used only when its header names the asked key and its payload hash matches.  Writes come from
  trusted CI; secrets are never in `charmi.toml` and never in a key.  `charmi cache verify` rebuilds sampled remote
  hits with an empty cache and compares bytes.
- **Targets are separated**: object and link entries are partitioned by triple; front-end checks stay shared unless
  target-specific code changes what is checked.

## Why

**Correctness is the only invariant.**  A cache that is sometimes stale is a cache users learn to distrust and bypass,
and the first stale hit on a release build costs more than every cache hit saves.  So every design choice that
trades exactness for speed was refused, and each namespace had to be able to prove its key covers its reads.  A
hunt for stale hits (search roots, symlinks, embedded files, manifests, dependencies, linked-library
symbols, C header facts, `--cpu native`) found gaps, each fixed with a test.

**An input log, not a manifest of files.**  Cargo fingerprints the inputs rustc reports in its dep-info; Zig's
manifests hash input files.  Charmi's compiler has no global state, so each compile can record every question it
asks, including negative ones.  That makes the cache exact for imports that do not exist yet, directory listings
and embedded files, which a list of read files cannot express.

**The cache is the compiler's, so the key is the compiler.**  Identifying the toolchain by the hash of the executable
(LLVM linked statically) means two builds of the compiler never share a result, and an `obj` entry, which is linked
machine code, is exactly as trusted as the compiler that wrote it.  This is also why a remote cache is trusted fully
by its readers and why writes are limited to trusted CI: the hash proves integrity, not authenticity.

**Relocatable from the start.**  A cache keyed by absolute paths is shared by nobody: two checkouts, two users, a CI
job and a laptop all miss.  Large repositories need sharing to be usable at all, and sharing is cheap when a key is a
function of content.  The price is the anchor machinery and the pinning rule for outputs that still hold a path, and
the exactness argument is explicit: a compile is a function of its key and the answers in its log, and under anchor
substitution the answers are the same.

**Cache what is deterministic and separable, in the order the numbers say.**  Measured on real programs (a
multi-package server and the compiler itself), the three CIR checkers are a large share of a check and work one
function at a time, so a per-function fingerprint wins most.  The parse is 3 to 5 percent of a compile, so `ast` came
last.  Sema, comptime and lowering depend on the whole program; caching them would need a fingerprint of everything,
and the risk of a partial one is stale results, which the invariant forbids.

**A remote cache with one variable on readers** is the least configuration of the build tools compared (Bazel needs
flags, Gradle a code block, Cargo a wrapper program, Turborepo an account).  It speaks plain `GET`/`PUT`, so nginx with
WebDAV or a bucket behind a gateway is a server.

## Alternatives rejected

- **A list of the files read** (Cargo's dep-info fingerprints, Zig's manifests): cannot express a probe of a missing
  file or a directory listing.
- **Caching the checkers with a partial fingerprint**: a stale-result risk; the first version declined to cache them
  until a fingerprint covered everything the checkers read, using the serialization of the checked function and shadows
  of each reachable type, so a new field is covered automatically.
- **Bazel's content-addressed layout** (`ac/` + `cas/`): its servers check that a body hashes to its key, but an `obj`
  key is the key of the inputs, not of the object, so it would need a second copy of every object.
- **`http` to private networks**: anyone on the network could serve objects.
- **Cache entries that hold secrets or the URL**: a URL with credentials is refused, and the token is a header read
  from the environment or a file, never stored.
- **A gRPC remote-execution (REAPI) cache**: deferred, with remote execution and a build daemon, to future work.
- **Hashing the C compiler into the key** (100+ MB on a fresh cache): what the compile learned from the C toolchain
  is a log question asked again on a hit, so the tool is keyed by real path and size only.

## What would change the answer

- A function-level cache of sema and lowering becoming feasible (arena-independent IR, stable ids) would move the
  largest remaining cost and would warrant a new namespace under the same invariant.
- If anchors cannot cover a class of path (an output that must embed a build directory), pinning stays; if that class
  is common, a way to declare a path stable would be added rather than weakening exactness.
- A need for remote readers to check who wrote an entry would add authenticity (signatures) beyond the hash, which
  today proves only integrity.
