# 30. Arguments, environment and processes

`env.args()` and `env.vars()` give the command line and the environment. `env.spawner()` starts child
processes: `spawn` gives a linear `Child` to wait for, and `output` runs a command to its end and captures its
stdout and stderr.

```charmi
import std.io
import std.process
import std.time.Duration

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()

    let args = env.args()  // argument 0 is the program
    out.println("{} arguments after the program", args.len() -% 1)?
    var i: usize = 1
    while args.get(i) is Some(a) {
        out.println("  {}: {}", i, a)?
        i = i +% 1
    }

    let level = env.vars().get("BY_EXAMPLE_LEVEL") ?? "info"  // an environment variable, or a default
    out.println("level: {}", level)?

    let argv: [3][]u8 = ["/bin/sh", "-c", "echo from the child; exit 3"]
    let cmd = process.Command.new(&argv)  // the child inherits stdout unless told otherwise
    let child = env.spawner().spawn(env.allocator(), &cmd)?
    match child.wait()? {  // `wait` consumes the linear `Child`
        .Exited(code) => out.println("the child exited with {}", code)?,
        .Signaled(sig) => out.println("the child was killed by signal {}", sig)?,
    }
    let script: [3][]u8 = ["/bin/sh", "-c", "echo captured; echo oops >&2"]
    let got = env.spawner().output(env.allocator(), &process.Command.new(&script))?  // runs it, capturing both streams
    defer got.deinit()
    out.print("stdout: {}stderr: {}", got.stdout.as_slice(), got.stderr.as_slice())?
    out.println("success: {}", got.status.success())?
    let d = Duration.from_millis(1500)
    out.println("1.5 s is {} ns", d.as_nanos())?
    Ok()
}
```

```console
$ charmi run 30-processes.charmi -- one two
2 arguments after the program
  1: one
  2: two
level: info
from the child
the child exited with 3
stdout: captured
stderr: oops
success: true
1.5 s is 1500000000 ns
```

- `args.get(i)` returns an option; argument 0 is the program.
- `process.Command` has fields for `stdin`, `stdout`, `stderr` (`Stdio.Pipe` to read the output), `env` and
  `cwd`.
- A `Child` is linear: `wait()` consumes it and returns its `ExitStatus`.
- `process.exit(code)` ends the program at once. For parsing options, use [std.cli](31-command-line.md).

Previous: [Files](29-files.md) | [Index](README.md) | Next: [Command-line arguments](31-command-line.md)
