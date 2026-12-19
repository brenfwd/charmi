# Static linking

Every binary Charmi builds or ships, `charmi` included, is statically linked against LLVM-libc on Linux and links
only libSystem on macOS.  There is no dynamic linking: no `-l` of a system shared library, no glibc, no `.so`, no
`dlopen`.

## The rules

- **Linux is static-PIE.**  The default link is `-static-pie` with a small self-relocating entry stub, so the
  executable gets address-space randomization without a program interpreter.  `--no-pie` produces the older fixed
  address static executable; macOS executables are always PIE.  RELRO is applied before `.init_array` runs.
- **The libc is LLVM-libc**, built from one pinned llvm-project commit and cached by commit and recipe.  A small
  patch series (`third_party/patches/llvm-libc/`) adds what upstream lacks for std (the `posix_spawn` family,
  `getaddrinfo`, `stat` detection from the kernel headers, `erf`).  Patches follow LLVM-libc's own standards-first goal;
  one that upstream
  makes unnecessary is dropped at the next bump.
- **std calls C and POSIX interfaces first.**  A Linux-only extension is used only where it buys correctness or
  atomicity, and only inside `std/sys/linux.charmi`.  So no `syscall` from std's ordinary calls, no glibc-only `_np`
  functions, and a portable parking lot built from `pthread` mutexes and condition variables stands in for futexes.
- **System libraries are refused.**  `@link("dl")` is error `F0202` (a static executable has no dynamic loader), and
  `@link` of a library that is not libc or a vendored one (`zlib`, `sqlite3`, aws-lc, ...) fails at the link
  (`F0201`, "unable to find library").  The old `[build] system_libs` key is an error.  Vendored C libraries are
  built from source against LLVM-libc and linked as archives.
- **Facts come from the target's headers, not from std.**  Struct layouts (`struct stat`, `pthread_mutex_t`),
  `errno` values and similar are probed by compiling a tiny C file for the target, never linking or running it, so
  cross targets work.  If the headers are missing the error is `F0103`, with the fixes named.
- **A dependency's link arguments are restricted.**  A non-root package may say how its libraries are found
  (`-l`, `-L`, group and static/dynamic switches), not write files or override symbols.  The root package's own
  arguments stay free.
- **A release is checked.**  `tools/check_static.py` fails a release whose Linux binary has a `DT_NEEDED` entry or
  an interpreter, or whose macOS binary links anything but libSystem.

## Why

**Go's model for the same reasons.**  One file copied to a machine runs, with no glibc version, no distribution,
no `LD_LIBRARY_PATH`.  A deployed Charmi service is its binary; a container can be `FROM scratch`.  The build is
also reproducible: the libc is part of the input, not the host's.

**Why LLVM-libc rather than glibc or musl.**  glibc does not support fully static programs well (NSS and
`dlopen` need the loader).  musl does, but is a second C ecosystem to patch and track.  LLVM-libc is designed for
static linking into applications, comes from the same project as the compiler, shares Charmi's license, and
welcomes the system-call wrappers std needs.  Following upstream's main branch at
a pinned commit, rather than releases, means gaps are closed upstream where possible and the local patch series
stays short.

**Why no `dlopen`.**  A static-PIE has no loader behind it.  Writing one in-process means reimplementing
`ld.so`: symbol resolution, TLS blocks, init and fini order, a second libc instance, per-OS formats and the
hardened-runtime rules macOS enforces.  Go ships a `plugin` package of this kind and it is widely regarded as a
mistake, almost unused.  Extensibility is answered at the right level instead: build-time linking (a dependency
that registers itself at comptime) and out-of-process plugins over `std.rpc`.  `charmi bindgen`, the one in-tree
user of `dlopen` (for libclang), links libclang statically.

**Why probe C facts instead of hard-coding them.**  `struct stat` differs between C libraries on the same
architecture, and `errno` numbers differ between operating systems.  A table in std would be wrong for the next
libc.  A probe is exact for the headers actually used, at the cost of needing target headers when cross compiling
(Zig's bundled ones, or a sysroot).

**Why portable threads and stacks.**  The main thread's stack and every `std.thread` stack are mapped by Charmi
itself, with a guard page, and handed to `pthread_attr_setstack`.  The recursion limit the compiler enforces
(`@recursive`) is then exact and does not depend on a C library's account of its own thread's stack, which POSIX
does not offer.  macOS is the exception: its pthread library keeps running on a thread's stack after `pthread_join`
returns, so there pthread owns the allocation and std only asks for a size.

## Alternatives rejected

- **Dynamic by default, static as an option.**  Two link modes let a program work on one machine and fail on
  another.  The dynamic Linux link, its cross fallback and the `system_libs` build option were removed.
- **musl as the libc.**  Works, but is a second C ecosystem to patch and track beside the LLVM one the toolchain already
  uses.
- **glibc static.**  Is not designed for it: NSS and `dlopen` need the loader at run time.
- **A custom in-process loader, or a `dlopen` that returns NULL.**  The first is the cost above.  The second
  turns a compile-time error into a run-time surprise.  The only use of a NULL-returning stub is link compatibility
  for vendored C code that probes for optional plugins.
- **Raw syscalls on Linux.**  They tie std to one kernel ABI and to the libc's internals.  Gaps in the libc are
  filled by patches to the libc, not by a syscall wrapper in std.
- **A trimmed vendored library to save size.**  A trimmed OpenSSL would have made a user's own `@link` calls to
  the removed algorithms fail in static builds only.  Size is saved by not linking what a program does not use.

## Consequences

- A C library that needs C++ (aws-lc's TLS) needs libc++, libc++abi and libunwind built against LLVM-libc.
- Anything that wants a plugin ABI must be a process boundary or a build-time dependency.
- `charmi` itself is built this way, so its LLVM static libraries are built from source against LLVM-libc too: the
  prebuilt release libraries are for glibc and libstdc++.
- Hard guarantees follow from the shape: no loader means a sealed binary can derive its system-call allowlist from
  the call graph.

## What would change the answer

- A platform where static linking of the system C library is unsupported by the vendor (macOS is the case, which
  is why libSystem is the one allowed dynamic dependency there).
- A requirement for third-party closed-source plugins in-process.  That would be a separate, explicit design, not
  `dlopen`.
