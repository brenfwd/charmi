# 43. Event loop

`std.event` is a readiness-based event loop: a `Poller` watches sockets (and a `Waker`) and `poll` says which are
ready, by the `Token` each was registered with. It is what [fibers](28-fibers.md) are built on; use it directly
for a hand-written loop.

```charmi
import std.event
import std.io
import std.net.TcpListener
import std.net.TcpStream
import std.time.Duration

const LISTENER: event.Token = 1
const WAKER: event.Token = 2
const CLIENT: event.Token = 3

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let net = env.net()

    var poller = event.Poller.init()?  // a linear handle: close it
    defer poller.close()
    var events = event.Events(8).new()  // room for 8 events per `poll`
    let no_wait = Some(Duration.ZERO)  // a timeout of zero: look, do not wait

    var listener = TcpListener.bind(net, "127.0.0.1:0")?
    defer listener.close()
    listener.set_nonblocking(true)?
    poller.register(TcpListener, &listener, LISTENER, event.Interest.READABLE)?
    var waker = event.Waker.init(&mut poller, WAKER)?
    defer waker.close()

    let n = poller.poll(8, &mut events, no_wait)?
    io.println(&mut out, "nothing happened yet: {} events", n)?

    // A connection arriving makes the listener readable.
    var client = TcpStream.connect(net, listener.local_addr()?)?
    defer client.close()
    poller.poll(8, &mut events, Some(Duration.from_secs(5)))?  // a limit only so a bug cannot hang
    for ev in events.iter() {
        io.println(&mut out, "token {}: readable {}", ev.token, ev.readable)?
    }
    var server = listener.accept()?
    defer server.close()
    server.set_nonblocking(true)?
    poller.register(TcpStream, &server, CLIENT, event.Interest.READABLE)?

    client.write_all("ping")?
    poller.poll(8, &mut events, Some(Duration.from_secs(5)))?
    for ev in events.iter() {
        io.println(&mut out, "token {}: readable {}", ev.token, ev.readable)?
    }
    var buf: [16]u8 = [0u8] ** 16
    let got = server.read(&mut buf)?
    io.println(&mut out, "read {}", buf.slice(0, got) ?? "")?

    // A `Waker` interrupts a `poll` from another thread; here we only wake ourselves.
    waker.wake()?
    poller.poll(8, &mut events, Some(Duration.from_secs(5)))?
    for ev in events.iter() {
        io.println(&mut out, "token {}: woken", ev.token)?
    }
    waker.reset()?  // level-triggered: it stays ready until reset
    Ok()
}
```

```console
$ charmi run 43-event-loop.charmi
nothing happened yet: 0 events
token 1: readable true
token 3: readable true
read ping
token 2: woken
```

- Readiness is level-triggered: a socket stays ready until you read it down to `WouldBlock`. `Events(N)` is a
  fixed-size buffer, so polling allocates nothing.
- `poll(N, &mut events, timeout)`: `None` waits forever, `Some(Duration.ZERO)` only looks.
- A `Waker` makes a blocked `poll` return from another thread (`wake` takes `&self`, so a thread that
  shares it may call it; see [Threads](27-threads.md)).
- The poller holds no loan of a registered socket, so `&mut stream` stays usable. Closing a socket removes it.
- On Linux this is epoll, on macOS kqueue; the code is the same.

Previous: [Vectors and SIMD](42-simd.md) | [Index](README.md) | Next: [Packages and modules](44-packages.md)
