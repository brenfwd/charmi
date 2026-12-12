## Signals: `std.os.signal`

By default Ctrl-C (SIGINT), `kill PID` (SIGTERM) and a closed terminal
(SIGHUP) end the process at once: no `defer` runs, nothing is saved.  A
program that must stop cleanly asks for them as messages in a `Channel`:

```charmi
import std.process
import std.sync.Channel
import std.os.signal
import std.os.signal.Signal

fn save_everything() !void {}

pub fn main(env: &Env) !void {
    var signals = Channel(Signal).init(env.allocator(), 4)?
    defer signals.deinit()
    let listening = signal.listen(env.signals(), &signals, &[.Interrupt, .Terminate])?
    defer listening.stop()
    var rx = signals.receiver() ?? return Err(error.NoReceiver)
    defer rx.close()
    // ... a loop that polls `rx.try_recv()`, or a thread / fiber parked in `rx.recv()`:
    if rx.try_recv() is Ok(sig) {
        save_everything()?
        return Err(error.Stopped)  // or process.exit(sig.exit_code())
    }
}
```

* **Delivery.**  The signal handler only writes one byte to a self-pipe
  (async-signal-safe: no allocation, no lock, errno kept); a forwarding
  thread reads it and `try_send`s the `Signal` into the inbox, so a fiber
  parked in `recv` wakes as for any other message and a thread blocks
  until one comes.  A signal that finds the inbox full is dropped, as the
  OS merges a signal that is already pending.
* **`Listener` is linear**: `stop()` restores the default actions, stops
  the forwarding thread and closes the pipe; it borrows the inbox, so the
  inbox is freed after it.  One listener per process
  (`ListenError.AlreadyListening` for a second); `Unsupported` on WASI.
* **Exit status.**  `sig.exit_code()` is the shell's status for a process
  that signal ended (128 + its number: 130 for SIGINT, 143 for SIGTERM), for
  a program that wants its caller to still see why it stopped.
* **Children** start with the default actions (a caught signal is reset by
  `exec`), and the pipe is close-on-exec.

Compared with other languages: Rust's `ctrlc` / `signal-hook` crates and
Go's `signal.Notify(ch, os.Interrupt)` deliver to a channel the same way;
Go's channel is the closest (here the `Channel` is fiber-aware, and the
capability comes from `Env`, so a library cannot take over signals
behind `main`'s back).  Examples: a game server saves its world on
Ctrl-C; `charmi watch` stops its run's program on SIGTERM / SIGHUP.

