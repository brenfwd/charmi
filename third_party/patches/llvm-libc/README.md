# LLVM-libc patches

`tools/llvm_libc_build.py` (the hook of `third_party/deps.toml` `[llvm-libc]`, whose `patches` names this
directory) applies these patches, in name order, to the pinned
llvm-project **main** commit (`LLVM_COMMIT`; decisions D-456, D-458, D-500) before building
LLVM-libc for `charmc build --static`.  They add C and POSIX functions that std and the
generated start-up call and LLVM-libc on main still lacks, so a static build calls the C
library as a dynamic one does.  A patch that does not apply stops the build; the patches'
names and contents are part of the recipe hash, so changing one makes a new cache entry.
`tools/llvm_libc_bump.py` moves the pin and rebases the series (D-500); a patch upstream has
made unnecessary is dropped then.  Nine patches of the 22.1.2 series were dropped that way
on 2026-11-07 (the socket calls, the AArch64 socket I/O list, `<sys/eventfd.h>`,
`sinh`/`cosh`/`tanh`, the `CndVar` timed wait, `pthread_cond_*`, the thread-specific-data
destructor rounds, `getegid`, `usleep`): main has them.  On 2026-11-22 (main bb550669) the
`clock_nanosleep` patch was dropped (main has it), and `posix_spawn_file_actions_addchdir`
was ported to main's new file-action storage (the path allocated with the action, freed by
the generic destroy).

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
| 0001 | POSIX (a build fix) | ready for PR | `exclude.txt` decides `stat` and `faccessat` from `__NR_statx` / `__NR_faccessat2` in the kernel headers (`LIBC_KERNEL_HEADERS`) instead of compiling against the host C library, which a full build usually has not: POSIX `stat` was silently missing on x86-64.  The overlay-mode `getrandom`/`getentropy` check stays. |
| 0002 | POSIX (conformance) | ready for PR | `posix_spawn` reports a failed `execve`, `open`, `dup2` (and later `chdir`) through a close-on-exec pipe and reaps the child, instead of returning 0 and the child exiting 127. |
| 0003 | POSIX | ready for PR | `posix_spawnattr_t` gets its fields; `posix_spawnattr_init`, `_destroy` and the get/set pairs of flags, pgroup, sigdefault, sigmask; `POSIX_SPAWN_RESETIDS`, `SETPGROUP`, `SETSIGDEF`, `SETSIGMASK`, applied in the child. |
| 0004 | POSIX | ready for PR | `posix_spawnp`: the caller's `PATH` (default `/bin:/usr/bin`) searched in the child after the file actions ran once, with execvp's skip rules (EACCES remembered). |
| 0005 | POSIX.1-2024 | ready for PR | `posix_spawn_file_actions_addchdir` and `posix_spawn_file_actions_addfchdir` (the standard names; glibc, musl and macOS have them as `_np` functions, which this patch does not add); `addchdir` copies the path into the action's own allocation, as the standard requires. |
| 0006 | POSIX | needs an upstream RFC first (resolver design: `/etc/hosts`, `resolv.conf`, DNS, no NSS) | `getaddrinfo` and `freeaddrinfo` for Linux in place of main's stubs (main has `<netdb.h>`, `struct addrinfo`, the `AI_*`/`EAI_*` macros and `gai_strerror`), and the netdb header and entrypoints moved out of the experimental lists.  Numeric addresses (the `inet_aton` forms; IPv6 with a numeric scope), `/etc/hosts`, `localhost` names without a hosts file (RFC 6761), then DNS over UDP to the `/etc/resolv.conf` nameservers (A and AAAA together; `search`, `domain`, `options ndots: timeout: attempts:`); services numeric or from `/etc/services`.  DNS queries carry an EDNS0 OPT record (repeated without it for a server that rejects it) and a truncated answer is taken again over TCP; the results are in RFC 6724 destination order (rules 1, 2, 5, 6, 8, 9, 10) and `AI_ADDRCONFIG` drops the non-loopback addresses of a family with no route (D-3007).  Not done: NSS, DNSSEC. |
| 0007 | C (`<math.h>`) | needs LLVM-libc's correctly rounded bar (the patch is fdlibm's, < 1 ulp) and unit tests | `erf`: fdlibm's double-precision algorithm (`s_erf.c`; Sun's notice kept in the source).  LLVM's ConstantFolding calls `erf`, so tools/llvm_static_build.py's LLVM needs it; main declares `erf` (`src/math/erf.h`) but implements only `erff`/`erff16`. |
| 0008 | C and POSIX (a config fix) | ready for PR | AArch64 lists what x86_64 lists of `dladdr`, `<locale.h>`, the `*_l` functions, `strftime`/`localtime`, the multibyte conversions and `<wchar.h>` (generic implementations): libunwind calls `dladdr` on every Unix and libc++ with localization (tools/libcxx_build.py's `llvm` profile, charmc's LLVM) needs the rest, so neither built over LLVM-libc on aarch64-linux. |
| 0009 | POSIX (a config fix) | ready for PR | AArch64 lists `<nl_types.h>` and `catopen`, `catclose`, `catgets`, as x86_64 does: libc++ with localization includes `<nl_types.h>` (`<__locale_dir/messages.h>`). |
| 0010 | POSIX (a config fix) | ready for PR | AArch64 lists `utimes` (`<sys/time.h>`; generic, over `utimensat`), as x86_64 does: libc++'s filesystem calls `::utimes`. |
| 0011 | POSIX 2024 (Darwin overlay) | local only | The macOS overlay defines `posix_spawn_file_actions_addchdir` / `addfchdir`, forwarding to libSystem's `_np` forms (macOS 10.15+; libSystem has the POSIX names only from macOS 26), so charmc names only the POSIX functions on every target. |
| 0012 | C (`<math.h>`, a correctness fix) | ready for PR (still on main 2026-11-30) | `atan` takes its `x - sign(x) * epsilon` shortcut only below 2^-27: on [2^-27, 2^-26) `x^3/3` can exceed half an ulp and the shortcut was one ulp off (found by std.math.float's correctly-rounded table, tests/run/std_math_cr).  Its test checks those inputs and a sweep of the binade against MPFR in every rounding mode. |

## Working on the patches

The series is the history of a git checkout of the pinned commit (docs/internals/14-standard-library.md "Patching a vendored library"):

    ./x deps patch llvm-libc          # build/deps-patch/llvm-libc: the pinned tree, one commit per patch
    # edit, commit (or `git commit --fixup` + `GIT_SEQUENCE_EDITOR=true git rebase -i --autosquash upstream`), then
    ./x run -- uv run --group libcbuild python tools/llvm_libc_build.py --arch x86_64 --source build/deps-patch/llvm-libc
    # (an incremental build into <cache>/<label>-x86_64-dev), and when done:
    ./x deps patch llvm-libc --save   # rewrites this directory's NNNN-*.patch from the commits

then delete the `-dev` entries and rebuild with the series (`./x deps build llvm-libc --arch all`).  To move to a
newer main: `uv run python tools/llvm_libc_bump.py` (D-500), then build both architectures and run the full ./ci.sh
before committing.
