# 58. Sealed binaries

`env.seal()` installs a Linux seccomp allowlist that the compiler derives from the program's call graph: the system
calls of every C function the program can reach, plus what the run time needs.  Anything else kills the process
with SIGSYS, so a bug in a parser cannot `execve` a shell or `connect` out.  There is no list to write and none to
keep in step with the code.  On macOS and WASI `env.seal()` does nothing.

```charmi
import std.io
import std.str

/// The untrusted part of the program: it only parses, so after the seal a bug here cannot reach
/// `execve`, `socket` or `openat`.
fn sum_fields(line: []u8) u64 {
    var total: u64 = 0
    for field in str.split(line, 44) {
        var n: u64 = 0
        for c in field {
            if c < 48 or c > 57 { return 0 }
            n = n.saturating_mul(10).saturating_add((c - 48) as u64)
        }
        total = total.saturating_add(n)
    }
    total
}

pub fn main(env: &Env) !void {
    env.seal()  // from here on: only the system calls this program can reach (Linux)
    io.println(&mut env.stdout(), "{}", sum_fields("1,20,300"))?
}
```

```console
$ charmi run 58-sealed-binaries.charmi
321
```

`charmi build --seal-report` prints the policy, so it can be reviewed and checked in as a golden:

```
$ charmi build --seal-report 58-sealed-binaries.charmi
seal: x86_64-linux, env.seal() is reached
  allowed (23): brk clock_getres clock_gettime exit exit_group futex getpid getrandom gettid madvise mmap mprotect mremap munmap restart_syscall rt_sigaction rt_sigprocmask rt_sigreturn sched_yield seccomp sigaltstack tgkill write
  denied, among others: accept4 bind clone clone3 connect execve execveat fork kill listen mkdirat open openat renameat2 socket unlinkat vfork
  paths: not restricted (Landlock rules are a later rung)
```

- `env.seal_audit()` logs a call outside the policy (`dmesg`, type SECCOMP) and lets it run: try a seal on a program
  before enforcing it.
- The allowlist is the whole program's: calling `env.seal()` first or last gives the same one, and the report's
  `warning:` line names risky calls (such as `open`, `openat`, `connect`, `execve`) the program still reaches somewhere.
- A sealing program that reaches a hand-written `extern "c"` function charmi has no system call entry for is F0205.
- The seal does not narrow to what is reachable after the `seal()` call, and it restricts no file paths.

Compared with OpenBSD's `pledge("stdio", NULL)` (one call, but the promise is written by hand) and Rust's
`seccompiler` (a JSON or code allowlist kept beside the program), the Charmi spelling is one call with nothing to
keep in step.

Previous: [Compatibility locks](57-compatibility-locks.md) | [Index](README.md) | Next: [Deterministic simulation](59-deterministic-simulation.md)
