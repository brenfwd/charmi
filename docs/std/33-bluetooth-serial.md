## Bluetooth serial links: `net.RfcommStream`

A classic-Bluetooth device that offers a serial port (a label or receipt printer, a scale, a GPS, an Arduino's
HC-05) speaks RFCOMM.  `net.RfcommStream` is that link, shaped like `TcpStream`: a linear handle with `read`,
`write_all`, `set_timeout` (or `set_read_timeout` / `set_write_timeout`), `close`, and the `io.Reader`,
`io.Writer`, `io.Stream` and `event.Source` interfaces, so `std.pipe`, `std.wire` and a fiber waiting on
`std.event` all take it.  The address is a `net.BtAddr`, as `bluetoothctl devices` prints it; the channel is the
device's serial-port channel (1 on most printers; `sdptool browse ADDR` lists it).

```charmi
import std.net
import std.time.Duration

fn print_label(env: &Env, label: []u8) !void {
    let addr = net.BtAddr.parse("3A:9F:3B:3D:C4:E5")?   // or "3A9F3B3DC4E5"; a typo says where and how to write it
    var link = net.RfcommStream.connect(env.net(), addr, 1)?
    defer link.close()
    link.set_write_timeout(Some(Duration.from_secs(10)))?   // a stuck printer is an error, not a hang
    link.write_all(label)?
}
```

It uses BlueZ's kernel sockets directly: no libbluetooth, no D-Bus, and the binary stays fully static.  Pairing is
done once outside the program (`bluetoothctl pair ADDR`), for a device that needs it.  Only Linux has RFCOMM
sockets: on another target, and on a Linux kernel built without Bluetooth, `connect` returns an error of kind
`Unsupported`, so the program still builds everywhere.

### Errors you retry on

A failed `connect` names the device (`connect 3A:9F:3B:3D:C4:E5 channel 1: host is down (EHOSTDOWN)`) and keeps
the kind a reconnect loop needs:

| `e.kind()` | errno | what happened |
|---|---|---|
| `HostDown` | `EHOSTDOWN` | page timeout: the device is off, asleep or out of range |
| `Busy` | `EBUSY` | the previous link to the device is still being torn down |
| `ConnectionRefused` | `ECONNREFUSED` | nothing listens on that channel (yet) |
| `TimedOut` | `ETIMEDOUT` | the link setup timed out |
| `ConnectionReset` | `ECONNRESET` | an open link dropped |
| `Unsupported` | `ENOSYS`, `EAFNOSUPPORT` | no Bluetooth sockets on this target or kernel |

`RfcommStream.should_retry(&e)` is true for the first five (and for `BrokenPipe` / `NotConnected` after a link
drops), false for the rest.

**`EBUSY` on the first connect after a restart.**  When a service restarts or exits while a Bluetooth link is
open, the kernel closes the socket descriptor right away, while BlueZ keeps tearing down the RFCOMM DLC and
baseband ACL link for up to a few seconds.  The first `RfcommStream.connect`, `fiber.connect_rfcomm`, or
`fiber.connect_rfcomm_or` in the new process therefore often fails immediately with `EBUSY` (`ErrorKind.Busy`)
before any Bluetooth page starts.  `connect` and `connect_rfcomm` return that error unchanged so callers keep
control of their timeout and cancellation budget — put `connect` / `connect_rfcomm_or` inside a backoff loop
keyed on `RfcommStream.should_retry(&e)` (which accepts `Busy`), rather than treating the first `Busy` as fatal.

### Keep a printer link open

Connecting costs seconds (a Bluetooth page, then the RFCOMM channel), so a program that prints often keeps one link
open and reconnects only when it drops, waiting longer after each failure (`std.time.Backoff`).  This program
builds and runs as it is:

```charmi
import std.io.IoError
import std.net.BtAddr
import std.net.Net
import std.net.RfcommStream
import std.time.Backoff
import std.time.Clock
import std.time.Duration

const CHANNEL: u8 = 1

/// Connects to the printer, retrying what `should_retry` accepts: 0.5 s doubling up to 8 s, with jitter, 8 times.
fn connect_with_backoff(net: &Net, clock: &Clock, addr: BtAddr, seed: u64) IoError!RfcommStream {
    var backoff = Backoff.init(Duration.from_millis(500), Duration.from_secs(8), 8, seed)
    loop {
        match RfcommStream.connect(net, addr, CHANNEL) {
            Ok(link) => return Ok(link),
            Err(e) => {
                if not RfcommStream.should_retry(&e) { return Err(e) }
                clock.sleep(backoff.next() ?? return Err(e))
            },
        }
    }
}

/// Sends `job` on the open `link`, or on a new one if that link has dropped (a printer that slept closes it);
/// returns the link to keep for the next job.
fn send(net: &Net, clock: &Clock, addr: BtAddr, link: RfcommStream, job: []u8, seed: u64) IoError!RfcommStream {
    var old = link
    match old.write_all(job) {
        Ok(_) => return Ok(old),
        Err(e) => {
            old.close()
            if not RfcommStream.should_retry(&e) { return Err(e) }
        },
    }
    errdefer var fresh = connect_with_backoff(net, clock, addr, seed)?
    fresh.write_all(job)?
    Ok(fresh)
}

pub fn main(env: &Env) !void {
    let addr = BtAddr.parse("3A:9F:3B:3D:C4:E5")?
    let seed = env.random().next_u64()?
    errdefer var link = connect_with_backoff(env.net(), env.clock(), addr, seed)?
    link.set_write_timeout(Some(Duration.from_secs(10)))?  // a stuck printer is an error, not a hang
    let jobs: [_][]u8 = ["\x1b@first label", "\x1b@second label"]
    for job in &jobs {
        link = send(env.net(), env.clock(), addr, link, job, seed)?
    }
    link.close()
    Ok()
}
```

A fiber that must not block its scheduler waits with `fiber.sleep` instead of `clock.sleep`, and can wait for
replies with `std.event` (`register(RfcommStream, &link, ...)`), as it would on a `TcpStream`.

### In a fiber service: stop, stalls and deadlines

`fiber.connect_rfcomm(net, addr, chan, t)` parks a fiber for a page, and `fiber.connect_rfcomm_or(stop, net, addr,
chan, t)` also ends with `Err(IoError.Cancelled)` the moment `stop` (a `sync.Cancel`) fires, instead of waiting out the
page; both run out `t` with `Err(IoError.TimedOut)`, as `connect_timeout` does.  Like `RfcommStream.connect`, they
return `EBUSY` (`ErrorKind.Busy`) unchanged if the previous process's link is still tearing down after a restart, so
wrap the connect in a backoff loop using `RfcommStream.should_retry(&e)` and `stop.sleep(delay)` (which wakes
immediately when `stop` fires). The link is a `fiber.RfcommConn`: `read_or` / `write_or` / `with_cancel(stop)` take the
same cancel.  Its errors tell a retry loop what happened: `set_timeout` (one wait went too long: a stalled peer) ends
with `TimedOut`, `set_deadline` (the whole job is past its end) with `DeadlineExceeded`, neither is `WouldBlock`. 
`link.readable_now()` asks, without waiting, whether a reply has arrived.

```charmi
import std.fiber
import std.io.ErrorKind
import std.io.IoError
import std.net.BtAddr
import std.net.Net
import std.net.RfcommStream
import std.sync.Cancel
import std.time.Backoff
import std.time.Duration

const CHANNEL: u8 = 1

/// Connects from a fiber, retrying transient failures (including `Busy` right after a restart) until
/// `backoff` runs out or `stop` is cancelled.
fn connect_fiber_with_backoff(
    net: &Net,
    stop: Cancel,
    addr: BtAddr,
    seed: u64,
) IoError!fiber.RfcommConn {
    var backoff = Backoff.init(Duration.from_millis(500), Duration.from_secs(8), 8, seed)
    loop {
        match fiber.connect_rfcomm_or(stop, net, addr, CHANNEL, Some(Duration.from_secs(8))) {
            Ok(link) => return Ok(link),
            Err(e) => {
                if e.is(ErrorKind.Cancelled) or not RfcommStream.should_retry(&e) {
                    return Err(e)
                }
                let delay = backoff.next() ?? return Err(e)
                if not stop.sleep(delay) { return Err(IoError.Cancelled) }
            },
        }
    }
}

/// One print job: connect (a service stop abandons the page or backoff), send, and wait for the printer's status byte.
fn print_job(net: &Net, stop: Cancel, addr: BtAddr, job: []u8, seed: u64) IoError!u8 {
    var link = connect_fiber_with_backoff(net, stop, addr, seed)?
    defer link.close()
    link.set_timeout(Some(Duration.from_secs(5)))   // a stalled printer is TimedOut
    link.write_all(job)?
    var status = [0u8] ** 1
    let n = link.read_or(stop, &mut status)?
    if n == 0 { return Err(IoError.EndOfStream) }
    Ok(status[0])
}
```

Testing against a real device: `CHARMI_TEST_RFCOMM_ADDR=3A:9F:3B:3D:C4:E5/1 ./x q test tests.unit.test_net_rfcomm`
(the channel after `/`, 1 if left out) connects, writes `ESC @` (the ESC/POS "initialize printer" command, which
prints nothing), closes, and reconnects at once through the `Busy` window; without the variable the test is skipped.
