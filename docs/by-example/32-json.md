# 32. JSON

`std.json` parses into a `Document` you read by reference, writes with a streaming `Writer`, and derives
`encode` and `decode` for your types by reflection.

```charmi
import std.io
import std.json
import std.json.write.ListWriter
import std.mem.AllocError
import std.str.String

pub const Server = struct {
    pub name: String,
    pub port: u16,
    @json.field("maxPlayers") pub max_players: u32,  // a different key in the JSON
    @json.field(skip = true) pub cached: ?u64,  // not written, `None` when read

    pub fn deinit(self: Self) void {  // `String` is linear, so `Server` is too
        let Server { name, port: _, max_players: _, cached: _ } = self
        name.deinit()
    }
}

// A PATCH body (a JSON merge patch): a `??T` field tells a missing key (`None`) from `null` (`Some(None)`).
pub const ServerPatch = struct {
    pub port: ??u16,
    @json.field("maxPlayers") pub max_players: ?u32,
}

// Parse embedded or constant JSON at compile time into `.rodata` (no run-time parsing or allocation).
const DEFAULT_CFG: json.Document = json.parse_const("{\"port\":25565}")

// Writing has `WriteError.NestingTooDeep` and parsing has `ParseError.TooDeep`, different errors
// with different payloads: name them in an enum and let `?` lift each one.
const AppError = enum {
    @from Write(json.WriteError),
    @from Parse(json.ParseError),
    @from Io(io.IoError),
    @from(AllocError) OutOfMemory,
    @from(None) Missing,
}

pub fn main(env: Env) !void {
    let r = run(&env)
    env.finish()
    r
}

fn run(env: &Env) AppError!void {
    var out = env.stdout()
    let alloc = env.allocator()

    // Encode a struct (its public fields) into a growable buffer.
    let s = Server {
        name: String.from(alloc, "lobby")?,
        port: 25565,
        max_players: 20,
        cached: Some(1)
    }
    defer s.deinit()
    var lw = ListWriter.init(alloc)
    defer lw.into_list().deinit()
    var w = json.Writer.init(&mut lw, json.Pretty.compact())
    json.encode(&s, &mut w)?
    w.finish()?
    out.println("{}", lw.bytes())?

    // Parse a document and read it by reference.
    defer let doc = json.parse(alloc, lw.bytes())?
    let port = doc.root().path("port")?  // `None` becomes `AppError.Missing`; "a.b[0]" walks nested values
    let def_port = DEFAULT_CFG.root().path("port")?
    out.println("port: {} (default {})", port.as_u64() ?? 0, def_port.as_u64() ?? 0)?

    // Decode it back into a struct.
    match json.decode(Server, alloc, doc.root()) {
        Ok(back) => {
            defer back.deinit()
            out.println(
                "decoded: {} {} {} {:?}",
                &back.name,
                back.port,
                back.max_players,
                back.cached,
            )?
        },
        Err(e) => out.println("decode failed: {:?}", e)?,
    }

    // A patch that clears the port and leaves the player limit.
    match json.decode_text(ServerPatch, alloc, "{\"port\":null}") {
        Ok(p) => out.println("patch: port {:?}, max_players {:?}", p.port, p.max_players)?,
        Err(_) => out.println("not a patch")?,
    }

    // Strict decoding refuses a key the type has no field for.
    match json.decode_text_strict(
        ServerPatch,
        alloc,
        "{\"port\":1,\"maxPlayers\":2,\"motd\":\"hi\"}",
    ) {
        Ok(_) => out.println("strict: accepted")?,
        Err(e) => out.println("strict: {:?}", e)?,
    }
    Ok()
}
```

```console
$ charmi run 32-json.charmi
{"name":"lobby","port":25565,"maxPlayers":20}
port: 25565 (default 25565)
decoded: lobby 25565 20 None
patch: port Some(None), max_players None
strict: error.UnknownField(std.json.NodeId { .. })
```

- `main` calls `run(&env)` and then finishes `env` itself, so `run` can use an explicit error enum.
- `defer lw.into_list().deinit()` runs at the end, after the buffer was used.
- `@json.field("maxPlayers")` renames a field; `@json.field(skip = true)` leaves it out.
- `json.decode` builds owned values, so strings are `String`, and the decoded struct is freed with `deinit`.
- `doc.root().get("port")` returns `?JsonRef`; `as_u64`, `as_str`, `at(i)`, `items()` and `entries()` read it.
  A `JsonRef` borrows the document.
- `json.parse_const(text)` parses JSON at compile time into a read-only `Document` in `.rodata` with no
  run-time allocation or `deinit`, sharing the identical `Document`, `JsonRef`, `json.decode`, and `write.stringify` API.
- Every failure is a value with the byte offset; parsing is strict RFC 8259.
- A `??T` field keeps a merge patch's three states apart: key absent `None`, `null` `Some(None)`, a value
  `Some(Some(v))`; `std.db.orm` binds it into `SET col = $p.col ?? col`.
- `json.decode_strict` / `decode_text_strict` (and std.http's `req.json_strict`) refuse unknown keys and need every
  `?T` key: for API contract tests.

Previous: [Command-line arguments](31-command-line.md) | [Index](README.md) | Next: [Binary protocols](33-binary-protocols.md)
