## Static builds (phase 7d)

`charmc build --static` (or `[build] static = true`, or `--target
x86_64-unknown-linux-llvm`) makes a static executable linked against
LLVM-libc built in full-build mode -- the only static libc charmc supports: there is no
musl target and `--static` never means static glibc.  It is for x86-64 and
AArch64 Linux; macOS has no static executables (F0202).  `tools/llvm_libc_build.py`
builds LLVM-libc once into the cache (`$XDG_CACHE_HOME/charmc/llvm-libc`; about
two minutes, `uv run`, no sudo); `--llvm-libc DIR`, `[build] llvm-libc` or
`$CHARMI_LLVM_LIBC` name another install.  `tools/awslc_build.py` builds the aws-lc
`libcrypto.a` that `std.crypto` links (below).  A release charmc embeds all of these for every target and extracts the
ones a build needs into that cache on first use (decision embed-vendored), so it needs no
builder, clang or network.  `std.target.is_static()` is a compile-time
`bool` (`comptime if target.is_static()` folds).

A static executable is a static-PIE (phase 7f, decisions D-501..D-506): position
independent, with no program interpreter and no shared library, so the kernel loads
it at a random address (ASLR) and an entry charmc adds applies its relocations before
LLVM-libc's start-up; its RELRO segment is made read-only before `main`.  `--no-pie`
(or `[build] pie = false`) makes the non-PIE executable at a fixed address instead.  A
`--link-arg` object that is not position-independent fails the link (rebuild it with
`-fPIE`, or use `--no-pie`), and so does one that needs an `ifunc` (F0202).  The
AArch64 tests run under qemu-user, which chooses the load address itself: ASLR is
checked on x86-64 natively; std has no `is_pie()` (nothing depends on it).

Static builds call the C library as dynamic builds do: std has no static-only
code paths.  std calls the C and POSIX interfaces first -- POSIX `stat` / `fstat`,
`posix_spawnp`, `pthread_cond_*`, `clock_gettime` -- and a Linux extension only where it
makes a descriptor close-on-exec atomically (`pipe2`, `accept4`, `SOCK_CLOEXEC`) or is
the event loop's backend (epoll, `eventfd`); it makes no raw system call (decisions
D-458).  The LLVM-libc that `tools/llvm_libc_build.py` builds is a pinned commit of LLVM's
main branch (decisions D-500) with the patch series `third_party/patches/llvm-libc/` (D-456, D-458;
its README gives each patch's standard and upstream readiness), which adds what main still
lacks: `stat` on x86-64 (a configuration fix), `clock_nanosleep`, `posix_spawnp` with
`posix_spawnattr_*` and POSIX.1-2024's `posix_spawn_file_actions_addchdir` (a failed
`execve`, `chdir` or file action is an `Err` of the spawn), and `getaddrinfo` /
`freeaddrinfo`.  What differs between C libraries is
read from the target's C headers by the compiler, never written in std (D-457, D-458):
`errno` is the function `<errno.h>` expands it to (`__llvm_libc_errno` here,
`__errno_location` with glibc, `__error` on macOS); the `addchdir` file action is the
standard one where `<spawn.h>` declares it, else `_np` (glibc, macOS); `struct stat`'s
offsets come from compiling a probe against the headers.  The start-up maps the main
thread's stack itself on every target (a guard page below it), so the `@recursive`
limit is exact everywhere.  So files, pipes, sockets,
`std.event` (epoll, `eventfd`), threads and fibers, `std.process`, `std.time`,
`std.math`, `net.resolve`, the hashes and all of `std.crypto` (`aes`, `random`,
`ct`) have the same API and results as in the dynamic build.  What differs:

* **Name resolution has no NSS.** LLVM-libc's `getaddrinfo` (patch 0013, musl's
  model) handles numeric addresses (the `inet_aton` forms and IPv6 with a numeric
  scope), `/etc/hosts`, `localhost` names without a hosts file, then DNS over UDP to
  the `nameserver`s of `/etc/resolv.conf` (none: 127.0.0.1) with its `search` /
  `domain` list and `options ndots: timeout: attempts:`; no `nsswitch.conf`, mDNS or
  LDAP, no TCP fallback (a truncated answer keeps the addresses that fit), no RFC 6724
  sorting (the results come in the order found) and `AI_ADDRCONFIG` is ignored.
* **aws-lc is built from source for LLVM-libc.**  A distribution's `libcrypto.a` is built for glibc, so
  `tools/awslc_build.py` compiles aws-lc (pinned, sha256-checked) against the LLVM-libc entry's headers into
  `awslc-<version>-<arch>-<recipe>` in the cache; charmc links it into a program that imports `std.awslc` or
  `std.crypto` or has an `@link("crypto")`.  Only `libcrypto` is built.  A missing entry is F0202 with the build command
  (it needs cmake, ninja and, once, the network).
* C code linked in (`--link-arg`) sees LLVM-libc, not glibc: its headers are `<install>/include`, and
  `fflush(NULL)` crashes there (flush the stream itself).
* A C function the program declares that LLVM-libc lacks (`dlopen`, `gethostbyname`) is
  F0202 at compile time, naming the declaration, not a linker error.  `@link("dl")` and
  `@link("ssl")` are refused the same way; a user's own `extern` against `@link("crypto")` is
  checked against the aws-lc entry's `libcrypto.a`; objects given with `--link-arg` are
  linked as they are and their undefined symbols are checked too.  An aws-lc directory of another architecture,
  or a damaged `libcrypto.a`, is a F0202 naming it (D-460).

### C's `malloc` in static builds (phase 7g, decisions D-507..D-513)

Since phase 7h `env.allocator()` itself is the C library's `malloc` (unless
`--leak-check`), so it is served by whatever `--c-malloc` chooses; `heap.page()`,
`Arena`, `FixedBuffer` and explicit `Gpa`s map pages themselves.  C code calls it too:
LLVM-libc's own internals (stdio's buffers, `opendir`, `strdup`, `getaddrinfo`,
`posix_spawn` file actions, `atexit`, the scanf and asprintf families) and every C
library linked in (`libcrypto` for `std.crypto`, `@link`, `--link-arg` objects,
bindgen'd libraries).  `--c-malloc` chooses what serves them:

* `scudo` (the default; also `[build] c-malloc = "scudo"`): LLVM-libc's Scudo, which
  `libc.a` contains (its malloc family is one member, `wrappers_c.cpp.o`, all weak).  A
  build with this value is byte-for-byte the build without the option.
* `charmi`: std.heap.cexport, which the compiler adds to the program, defines the whole
  family in the program's object -- `malloc free calloc realloc reallocarray
  aligned_alloc posix_memalign memalign valloc pvalloc malloc_usable_size free_sized
  free_aligned_sized`, and `mallopt` (0), `mallinfo` / `mallinfo2` (zero), `malloc_info` /
  `malloc_iterate` (-1), `malloc_disable` / `malloc_enable` (hold / release the lock) and
  Scudo's `malloc_set_*` (no-ops) -- so the linker never takes Scudo (a static hello is
  75 KB instead of 785 KB).  The blocks come from std.heap.cmalloc: std's correctness
  allocator, the Gpa (16 B..256 KiB classes in slabs, an empty slab given back unless it is
  its heap's one kept empty slab of the class; larger or over-aligned blocks mapped alone
  with a cache of 32 freed mappings, a 64-byte header with a magic, freed blocks
  poisoned) over its own zero-initialised state, so C blocks are counted apart
  (`env.c_alloc_stats()`) and a bad C pointer cannot reach Charmi's heap.  It is a
  debugging mode (D-523): Scudo stays the default.  Without `--leak-check`, Charmi's own
  `env.allocator()` blocks go through `malloc` too and so land here as well (counted
  in `c_alloc_stats()`).  Static builds only: a dynamic build keeps the platform's
  `malloc`, and `charmi` there is F0104.

What the functions do (as Scudo, except where marked):

| Call | Result |
| --- | --- |
| `malloc(n)` | a 16-aligned block (64-aligned in fact); `malloc(0)` a distinct non-NULL block |
| `malloc(SIZE_MAX)`, no memory | NULL, `errno = ENOMEM` (never a trap, abort or message) |
| `calloc(n, m)` | `n * m` zero bytes; NULL / `ENOMEM` when the product overflows |
| `realloc(NULL, n)` / `realloc(p, 0)` | `malloc(n)` / frees `p`, NULL |
| `realloc(p, n)` | in place while the size class has room, else moves (copies the smaller size); NULL / `ENOMEM` leaves `p` intact |
| `reallocarray(p, n, m)` | `realloc(p, n * m)`, `ENOMEM` on overflow |
| `aligned_alloc(a, n)`, `memalign` | `a` a power of two, else NULL / `EINVAL`; **any size** (Scudo wants a multiple of `a`; glibc does not) |
| `posix_memalign(&r, a, n)` | 0; `EINVAL` (not a power of two or of `sizeof(void *)`) or `ENOMEM` returned, `r` untouched, `errno` unchanged |
| `valloc(n)` / `pvalloc(n)` | page-aligned (`pvalloc` rounds up to whole pages) |
| `malloc_usable_size(p)` | the size asked (0 for NULL) |
| `free(NULL)` | nothing |
| `free(p)` twice, or a pointer this heap does not own | counted in `c_alloc_stats().bad_frees`, ignored (best effort: the header's magic is read; a block whose slab was given back to the OS faults, D-2901) |

**Threads.** Every call takes the lock of one of 16 heaps (a thread's own, chosen round
robin at its first call; a block is freed into the heap it came from; a waiter parks
through std.sys's parking lot, `pthread_mutex` / `pthread_cond`, which allocate
nothing), so calls from any thread -- C's own, OpenSSL's, LLVM-libc's TSS destructors
at thread exit -- are safe, and the first call from any thread at any time works (no
set-up).  An exported entry needs at most 7.7 KB of stack (the compiler's bound).
On the 8-thread mixed stress test it is about Scudo's speed since wave 21 (D-2900: the
classes up to 256 KiB cut its system calls from 12,832 to 225 at 20,000 rounds; it
was 0.8 s against 0.07 s, 2.8 s with 7g's single lock).  **Not async-signal-safe**: a
signal handler that calls `malloc` while the interrupted code holds the lock deadlocks
(true of `malloc` in every C library).  **fork**: atfork handlers (registered at the
first allocation) take every lock before a `fork` and release them in both processes,
so a child of a multi-threaded process can call `malloc` before `exec` (D-2905).

**Leaks.** `--leak-check` checks the process allocator (then the correctness allocator) only; `--leak-check=all` (`[build]
leak_check = "all"`, needs `charmi`) also fails with `error: N C allocations (B bytes)
still live at exit` when C blocks are live once `main` returned.  C libraries keep
process-lifetime state on purpose: OpenSSL's tables are live at that point (7,353
blocks, 485 KB in a crypto program), so `=all` is for programs whose C code frees
everything.

A C input that defines `malloc` itself collides with the export: the link fails (F0201,
help: drop the C definition or use `--c-malloc=scudo`).  With `scudo` such a definition
wins over Scudo's weak one, as before.

