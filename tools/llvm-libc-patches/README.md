# LLVM-libc patches

`tools/llvm_libc_build.py` applies these patches, in name order, to the pinned
llvm-project 22.1.2 source before building LLVM-libc for `charmi0 build --static`
(decisions D-456, D-458).  They add C and POSIX functions that std and the generated
start-up call and LLVM-libc 22.1.2 lacks, so a static build calls the C library as a
dynamic one does.  A patch that does not apply stops the build; the patches' names and
contents are part of the recipe hash, so changing one makes a new cache entry.

The series follows LLVM-libc's stated goals (`libc/docs/index.rst`: a modular,
multiplatform C library for static linking into applications; `contributing.rst`
invites the Linux system-call wrappers of the POSIX API): each patch is a standard
interface, C or POSIX, implemented on Linux, except the Linux `<sys/eventfd.h>` (std's
event loop wakes epoll with it) and `accept4` (a close-on-exec socket in one call).
Nothing is added only to match glibc: the series has no `syscall`, no
`pthread_getattr_np`, no `statx` (std uses POSIX `stat` / `fstat` with
`st_mtim`) and no `_np` file action (D-458).

Each patch is one topic in LLVM-libc's own style (`LLVM_LIBC_FUNCTION`,
`add_entrypoint_object`, the entrypoint listed for `x86_64` and `aarch64` in
`libc/config/linux/*/entrypoints.txt`, the header yaml with its `standards`,
clang-format's LLVM style), with a commit message, and nothing specific to Charmi.
Upstream status: **all unsubmitted**.  Before submitting, each needs LLVM-libc's unit
tests (`libc/test/src/...`); "ready for PR" below means the design needs no
discussion first.

| Patch | Standard | Upstream | What it does |
|-------|----------|----------|--------------|
| 0001 | POSIX (`accept4`: Linux, POSIX.1-2024 has it too) | ready for PR | `accept`, `accept4`, `connect`, `getpeername`, `getsockname`, `getsockopt`, `listen`, `setsockopt`, `shutdown` (direct system call, else `socketcall`); `SOCK_NONBLOCK`/`SOCK_CLOEXEC`, `SOL_SOCKET`, `SO_*`, `MSG_*`, `SHUT_*`; `accept`'s yaml parameter becomes `struct sockaddr *`. |
| 0002 | POSIX | ready for PR | Lists the existing `send`, `sendto`, `sendmsg`, `recv`, `recvfrom`, `recvmsg`, `socketpair` for AArch64 too. |
| 0003 | POSIX | ready for PR | `clock_nanosleep` (returns the error number, as POSIX says) and `TIMER_ABSTIME`. |
| 0004 | POSIX (a build fix) | ready for PR | `exclude.txt` decides `stat` and `faccessat` from `__NR_statx` / `__NR_faccessat2` in the kernel headers (`LIBC_KERNEL_HEADERS`) instead of compiling against the host C library, which a full build usually has not: POSIX `stat` was silently missing on x86-64. |
| 0005 | Linux | ready for PR | `<sys/eventfd.h>`: `eventfd_t`, `EFD_*`, `eventfd` (through `eventfd2`), `eventfd_read`, `eventfd_write`. |
| 0006 | C (C99 `<math.h>`) | needs RFC (accuracy) | Double-precision `sinh`, `cosh`, `tanh`: fdlibm's algorithms over the correctly rounded `math::exp` / `math::expm1` (about 1 ulp); overflow sets `ERANGE` / `FE_OVERFLOW`.  LLVM-libc's math functions are correctly rounded, so upstream wants an accurate implementation or agreement on the bound. |
| 0007 | C (C11 `<threads.h>`; a bug fix) | ready for PR | `CndVar::wait` with an optional absolute timeout (`ETIMEDOUT`; a waiter that times out withdraws, or waits for a racing signaller's write); fixes `notify_one` dereferencing a null waiter when the queue is empty (`cnd_signal` without waiters crashed). |
| 0008 | POSIX | ready for PR | `pthread_cond_init`, `_destroy`, `_wait`, `_timedwait` (the clock of `pthread_condattr_setclock`), `_signal`, `_broadcast`; `pthread_cond_t`, `PTHREAD_COND_INITIALIZER`. |
| 0009 | POSIX (conformance) | ready for PR | `posix_spawn` reports a failed `execve`, `open`, `dup2` (and later `chdir`) through a close-on-exec pipe and reaps the child, instead of returning 0 and the child exiting 127; the internal `open` accepts descriptor 0; `F_DUPFD_CLOEXEC`. |
| 0010 | POSIX | ready for PR | `posix_spawnattr_t` gets its fields; `posix_spawnattr_init`, `_destroy` and the get/set pairs of flags, pgroup, sigdefault, sigmask; `POSIX_SPAWN_RESETIDS`, `SETPGROUP`, `SETSIGDEF`, `SETSIGMASK`, applied in the child. |
| 0011 | POSIX | ready for PR | `posix_spawnp`: the caller's `PATH` (default `/bin:/usr/bin`) searched in the child after the file actions ran once, with execvp's skip rules (EACCES remembered). |
| 0012 | POSIX.1-2024 | ready for PR | `posix_spawn_file_actions_addchdir` and `posix_spawn_file_actions_addfchdir` (the standard names; glibc, musl and macOS have them as `_np` functions, which this patch does not add); `addchdir` copies the path, as the standard requires. |
| 0013 | POSIX | needs an upstream RFC first (resolver design: `/etc/hosts`, `resolv.conf`, DNS, no NSS) | `<netdb.h>`: `struct addrinfo`, `AI_*`, `EAI_*` (glibc's values), `getaddrinfo`, `freeaddrinfo`, `gai_strerror`.  Numeric addresses (the `inet_aton` forms; IPv6 with a numeric scope), `/etc/hosts`, `localhost` names without a hosts file (RFC 6761), then DNS over UDP to the `/etc/resolv.conf` nameservers (A and AAAA together; `search`, `domain`, `options ndots: timeout: attempts:`); services numeric or from `/etc/services`.  Not done: NSS, DNS over TCP, EDNS, RFC 6724 ordering; `AI_ADDRCONFIG` is accepted and ignored. |

## Working on the patches

The series is the history of a git checkout of the pristine `libc/` directory:

    mkdir -p WORK && cp -a <cache>/src/x/llvm-project-22.1.2.src WORK/llvm-project
    cd WORK/llvm-project && git init -q && git add libc && git commit -qm base
    git am <repo>/tools/llvm-libc-patches/*.patch
    # edit, commit (or `git commit --fixup` + `git rebase -i --autosquash`), then
    uv run --group libcbuild python <repo>/tools/llvm_libc_build.py --arch x86_64 --source WORK/llvm-project
    # (an incremental build into <cache>/22.1.2-x86_64-dev), and when done:
    git format-patch --zero-commit --no-signature --no-numbered <base>..HEAD -o <repo>/tools/llvm-libc-patches

then delete the `-dev` entries and rebuild with the series (`--arch all`).
