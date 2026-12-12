## The `Env` capability

A program that does I/O starts at

```
pub fn main(env: &Env) !void
```

`Env` is a linear bundle of capabilities (spec 7.3), made once per process
by the start-up.  It is a built-in name: no import is needed.  Its
accessors all take `&Self`, so their results live side by side:

| Accessor | Gives |
| --- | --- |
| `env.stdin()` / `stdout()` / `stderr()` | `io.Stdin` / `io.Stdout` / `io.Stderr`, unbuffered views (`print`, `write_all`, `read`) |
| `env.fs()` | `&fs.Fs`: open files (`File.open(env.fs(), path)`), directories, `stat`, `read_to_string`, ... |
| `env.clock()` | `&time.Clock`: `now()`, `wall()`, `sleep(d)`, `sleep_until(t)` |
| `env.net()` | `&net.Net`: the capability to create sockets and resolve names (`TcpStream.connect(env.net(), addr)`) |
| `env.random()` | `&crypto.Random`: `fill(buf)`, `next_u64()`, `below(n)`, `siphash_key()` (the kernel's getrandom) |
| `env.spawner()` | `&process.Spawner`: `spawn(alloc, &cmd)`, `status(alloc, &cmd)`, `output(alloc, &cmd)` |
| `env.signals()` | `&signal.Signals`: `signal.listen(env.signals(), &inbox, &[Signal.Interrupt, ...])`, SIGINT / SIGTERM / SIGHUP as `Channel` messages (std.os.signal) |
| `env.current_exe(alloc)` / `current_dir(alloc)` / `set_current_dir(path)` | the executable's path and the working directory |
| `env.args()` / `env.vars()` | `process.Args` / `process.Vars`, views of argv / the start-up environment |
| `env.allocator()` | the process allocator, a `mem.Allocator`: the platform's `malloc` (LLVM-libc's in a Linux build, libSystem's on macOS), or std's correctness allocator (the process `Gpa`) under `--leak-check` |
| `env.alloc_stats()` | its statistics (`live_allocations` is 0 once everything is released; `bad_frees` only under `--leak-check`) |
| `env.c_alloc_stats()` | the same for the allocator `--c-malloc=charmi` gives C code (`malloc` from LLVM-libc and the C libraries of the build); all zero in any other build |
| `env.caps()` | a `Caps` struct holding every capability, for one helper argument |
| `env.seal()` / `env.seal_audit()` | seals the process (Linux seccomp): from here on only the system calls the compiler found reachable; see **Sealing** below |
| `env.println(..)` / `print` / `eprintln` / `eprint` | a best-effort status line: formats as `out.println` does, `void`, a failed write dropped (no `let _ =`) |
| `env.finish()` | consumes the `Env`; no I/O |

Each view borrows `env`, so `env.finish()` while one is still used is
L0104 -- also a container that stores `env.allocator()`.  `main` returning
`Err(e)` prints `error: ` and the error (as `{}` shows it, or the variant's `///` doc, else its name) on standard error
and exits 1;
`std.process.exit(code)` ends the process at once with another status.
`charmc build --leak-check` (or `[build] leak_check = true` in
charmi.toml) makes the program fail at exit when allocations are still
live.

**Which allocator**.  By default
`env.allocator()` is the platform's C allocator -- Scudo from LLVM-libc on
Linux, libSystem's `malloc` on macOS -- the fast choice for programs.  `--leak-check` swaps in std's *correctness
allocator* (the same
`heap.Gpa` you can make yourself), which is slower but checks: exact leak
counts, a double or foreign free counted in `alloc_stats().bad_frees` (and
ignored), freed blocks overwritten with `0xdd`.  Use it in tests and CI:

```
$ charmc run app.charmi                 # platform malloc
$ charmc run --leak-check app.charmi    # correctness allocator
error: 1 allocations (40 bytes) still live at exit
```

`env.alloc_stats()` works in both modes: `live_allocations` and
`live_bytes` are exact whenever no other thread is allocating;
`peak_bytes` is exact with any number of threads -- the largest live total
the calls reached, kept by per-thread credit rather than a counter every
call writes.  `charmc test`'s per-test leak check uses the same
counts.  `Allocator.realloc` moves a block of the platform allocator with
C's `realloc` (the allocator's `remap_bytes`), so a growing `List`
needs no copy of its own.

**Sealing.**  `env.seal()` installs a seccomp
allowlist on every thread: the system calls of the C functions the program's
call graph reaches (std's `read`, `accept4`, `epoll_wait`, ...), plus what
the run time needs (exit, the allocator's pages, futexes, signal return).
Any other system call kills the process with SIGSYS, so a compromised parser
cannot `execve`, `connect` or open files the program never opens.  Seal after
the start-up work that needs more (binding a port, opening files) when that
is all the program does with it; rung 1 allows the whole program's reachable
set, so code before the seal still counts: calling it first or last gives
the same allowlist, and a file the program opens anywhere can still be
opened after the seal (the report warns about such calls).
`env.seal_audit()` logs instead of killing (`dmesg` / `journalctl -k`, or
auditd, as type SECCOMP), for trying a seal first.  The policy is
fixed at build time; `charmc build --seal-report` prints it:

```
$ charmc build --seal-report app.charmi
seal: x86_64-linux, env.seal() is reached
  allowed (23): brk clock_getres clock_gettime exit exit_group futex getpid getrandom ... tgkill write
  denied, among others: accept4 bind clone clone3 connect execve execveat fork kill listen mkdirat open ...
  paths: not restricted (Landlock rules are a later rung)
```

Check the report in as a golden to see a change that newly reaches `execve`
in review.  A sealing program that reaches a C function charmc has no system
call entry for (a hand-written `extern "c"`) is F0205: add the function to
`charmc/src/checkers/seal.charmi`.  The seal never fails silently: when the kernel
refuses the filter the program prints why and exits 70.  A child spawned
after the seal inherits it (the kernel keeps a seccomp filter across
`exec`): spawn helpers before sealing, or expect them to be confined too.  macOS and WASI:
`env.seal()` does nothing and the report says so.

