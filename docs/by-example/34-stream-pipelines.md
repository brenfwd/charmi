# 34. Stream pipelines

`std.pipe` describes a connection as a stack of layers, lowest first: byte layers (a cipher), one framer, frame
layers (compression), and a codec for typed messages. Reading and writing both come from the one declaration.

```charmi
import std.io
import std.pipe
import std.wire
import std.wire.*

const MC = Protocol {
    endian: .Big,
    varint: VarKind.LEB_LENIENT,
    bools: .Strict,
    prefix: .Varint,
    max_len: 32767
}
const FRAME = Framing { prefix: .Varint, max_bytes: Some(3), min: 1, max: 2097151 }

@packet(0x00)
pub const Login = struct { @wire.field(.Str, max = 16) pub name: []u8 }

@packet(0x01)
pub const Chat = struct { @wire.field(.Str, max = 32) pub text: []u8 }

pub const In = enum { Login(Login), Chat(Chat) }  // what the server reads, by packet id

// A connection is a stack of layers, lowest first: here a length-prefix framer, then a packet codec.
const Link = pipe.Stack(
    struct {
        pub framing: pipe.Framed(MC, FRAME),
        pub codec: pipe.Codec(MC),
    },
)

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var client = Link.init(env.allocator())
    defer client.deinit()
    var server = Link.init(env.allocator())
    defer server.deinit()

    client.write(Login, &Login { name: "ada" })?  // encode, frame, append to the output
    client.write(Chat, &Chat { text: "hello" })?
    io.println(&mut out, "client wrote {} bytes", client.output().len)?
    client.drain_to(&mut server)?  // in a real program: `client.flush_to(dyn io.Writer(&mut socket))?`

    loop {
        match server.read(In)? {  // `None`: no whole frame yet
            Some(In.Login(l)) => io.println(&mut out, "login {}", l.name)?,
            Some(In.Chat(c)) => io.println(&mut out, "chat {}", c.text)?,
            None => break,
        }
    }
    let long = Chat { text: "this text is longer than thirty-two bytes" }
    if client.write(Chat, &long) is Err(e) { io.println(&mut out, "error: {}", e)? }  // errors name the field
    Ok()
}
```

```console
$ charmi run 34-stream-pipelines.charmi
client wrote 14 bytes
login ada
chat hello
error: codec: frame 2: `Chat.text`: length 41 bytes exceeds max 32 bytes (at byte 1)
```

- The layer order is checked at compile time; a misplaced layer is an error naming the field.
- `link.write(T, &msg)` encodes into `link.output()`; `link.read(In)` returns the next whole message or `None`.
- With a socket, use `link.read_frame(dyn io.Reader(&mut conn))` and `link.flush_to(dyn io.Writer(&mut conn))`.
- `pipe.Switch(L)` starts off and is turned on mid-stream with `link.enable(..)` (encryption, compression).

Previous: [Binary protocols](33-binary-protocols.md) | [Index](README.md) | Next: [Networking](35-networking.md)
