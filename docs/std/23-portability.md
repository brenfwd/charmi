## Portability

std is one API on its three native targets: x86-64 Linux, aarch64 Linux and aarch64
macOS (11 or later); wasm32-wasi is also a target, where what a WASI host lacks (file locks, file watching) returns
`Os(ENOSYS)`.  `std.fs`, `std.io`, `std.process`, `std.time`, `std.net`,
`std.event`, `std.thread`, `std.sync` and `std.crypto.random` keep every path and
signature; what differs per OS lives in std's private OS layer (std.sys and its
`linux` / `macos` modules) and is chosen at compile time from `--target` (else
the host).  The differences a program can notice:

* Errno numbers differ (`IoError.Os(n)` holds the OS's own number); match on
  `e.kind()` (`ErrorKind`), which is the same everywhere.
* `File.sync` on macOS is `F_FULLFSYNC` (data on the medium, not in the drive's
  cache): slower and stronger than Linux's `fsync`.
* `File.lock` and its relatives are `flock(2)` on Linux and macOS (advisory,
  per open file: two opens of one file in one process are two owners); a
  target whose C library has no `flock` (WASI) gives `Os(ENOSYS)`.
* `std.event` on macOS (kqueue) reports a handle that is both readable and
  writable as two events, updates a handle registered twice instead of failing
  with `EEXIST`, and reports a `Waker`'s wake-up once (`reset` has nothing to do).
* Page sizes differ (4 KiB, up to 64 KiB, 16 KiB): thread stacks are rounded up
  to them.
* aws-lc (`std.crypto`) is vendored and linked statically on every target; no system libcrypto or `--link-arg` is
  needed.

Per-OS code of your own is `match target.os` or `comptime if target.is_macos()`
(std.target, `is_linux` / `is_macos` / `is_windows`, `is_static`, `macos_min`): only the
branch the target takes is compiled (a `comptime if` checks only that branch; a
`match` type-checks every arm but runs the linearity check on the taken one), so a
resource leaked on one OS's path is an error when building for that OS.  To build for a Mac from
Linux, link through `zig cc` (the link's `$CC`); a Linux target is always static (LLVM-libc), so it needs no
sysroot:

```sh
CC="zig cc -target aarch64-macos" charmi build app.charmi --target aarch64-apple-darwin
charmi build app.charmi --target aarch64-linux   # static (LLVM-libc), see 24-static-builds.md
charmi test std --target aarch64-apple-darwin --no-run   # build std's tests for macOS, run nothing
```

macOS builds are checked at the IR, object and link level and against the SDK's headers;
`tools/target_smoke.sh` runs the test corpus, the examples and std's tests natively on a Mac.

