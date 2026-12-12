# DNS server on std.wire and std.pipe

A DNS server for a small static zone: UDP datagrams and TCP (a 2-byte big-endian length before each message), one
message codec for both, declared on std.wire.  DNS is a good test of a binary-protocol library: bit fields in the
header, big-endian integers, and names compressed by pointers back into the whole message.

```
cd examples/dns
charmi run      # a loopback session: UDP and TCP clients and the server, one thread
charmi test     # the codecs, the server over in-memory transports, hostile input, a fuzz loop
```

Read `src/dns/msg.charmi` first (the message types and `answer`, the whole server logic), then `src/dns/name.charmi`
(the name codec and its bounds) and `src/dns/tcp.charmi` (TCP framing).  `src/dns/server.charmi` is the loopback run
`main` prints.

## What it shows

| piece | file | std.wire / std.pipe feature |
| --- | --- | --- |
| `Header`, `Question`, `Record` | `src/dns/msg.charmi` | derived codecs under `Protocol { endian: .Big, prefix: .U16, .. }`; `@wire.field(.Bytes, prefix = .U16)` for RDATA |
| `Flags` (QR, opcode, AA, TC, RD, RA, RCODE) | `src/dns/msg.charmi` | `@wire.bits(n)` fields: one `u16` split into its flags, no codec |
| `Name` | `src/dns/name.charmi` | a custom codec whose decode reads the *whole message* (`data`): compression pointers |
| `Name.wire_encode` | `src/dns/name.charmi` | encode-side compression: a name ends in a pointer to an earlier occurrence of its suffix, found through the encoder's back-reference table (`Out.remember` / `Out.recall`) |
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

## Errors

std.wire and std.pipe have separate error types (`wire.Error`, `pipe.Error`) with overlapping variant names, so a
function that meets both cannot use an inferred `!T`: `tcp.ServeError` and `server.DemoError` wrap them as `@from`
variants, and every call site stays a plain `?`.
