# DNS server on std.wire and std.pipe

A DNS server for a small static zone: UDP datagrams and TCP (a 2-byte big-endian length before each message), one
message codec for both.  Phase 11z, item 4; it is the acceptance test of std.wire's generality: a protocol that is
nothing like Minecraft's.

```
cd examples/dns && charmc run          # a loopback session: UDP and TCP clients and the server, one thread
cd examples/dns && charmc test         # the codecs, the server over in-memory transports, hostile input, a fuzz loop
```

## What it shows

| piece | file | std.wire / std.pipe feature |
| --- | --- | --- |
| `Header`, `Question`, `Record` | `src/dns/msg.charmi` | derived codecs under `Protocol { endian: .Big, prefix: .U16, .. }`; `@wire.field(.Bytes, prefix = .U16)` for RDATA |
| `Flags` (QR, opcode, AA, TC, RD, RA, RCODE) | `src/dns/msg.charmi` | `@wire.bits(n)` fields: one `u16` split into its flags, no codec |
| `Name` | `src/dns/name.charmi` | a custom codec whose decode reads the *whole message* (`data`): compression pointers |
| `Compressor` | `src/dns/msg.charmi` | encode-side compression: a name ends in a pointer to an earlier occurrence of its suffix |
| TCP framing | `src/dns/tcp.charmi` | `pipe.Framed(DNS, Framing { prefix: .U16, min: 12, max: 65535 })`: queries cut across reads and several per read |
| the server | `src/dns/msg.charmi` `answer` | the same function answers a datagram (`udp = true`: over 512 bytes becomes TC with no answers) and a TCP frame |
| the run | `src/dns/server.charmi`, `src/main.charmi` | std.net sockets on 127.0.0.1; every blocking call has its data already queued, so nothing waits for a time |

Hostile input: a decoded name never exceeds 255 bytes (a fixed buffer, no allocation); a compression pointer must
point strictly *before* itself and a read after a jump must stay before that pointer, so loops and forward pointers are
`Error.Invalid` (naming `Question.name` and the byte offset); reserved label types are rejected; a header cut short is
an error and is never answered; a response is never answered (two servers would loop).

## What it leaves out

Only A and AAAA records; no CNAME, NS, SOA, MX, TXT; no authority or additional sections; no EDNS(0) (so the UDP limit
is always 512); no recursion (RD is echoed, RA is 0); no zone transfer; the zone is built in code, not read from a file;
TCP connections are served one at a time to the end of the client's stream.

## Findings against std.wire / std.pipe (docs/backlog.md "std.wire follow-ups")

* A custom codec has no state: `Ctx` holds only the version, so name *compression on encode* (which needs the names
  already written) is a hand-written `Compressor` outside the codec, called by `msg.write_response`.
* Bit fields: done (`@wire.bits(n)`, D-2780); `Flags` was a 35-line custom codec with shifts and masks.
* std.wire and std.pipe are two error types (`wire.Error`, `pipe.Error`), so a function that meets both cannot use an inferred `!T`;
  each demo wraps them in a small enum with `@from` (`DemoError`, `ServeError`).
