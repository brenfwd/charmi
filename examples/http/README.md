# HTTP/1.1 server with a bounded parser

A minimal HTTP/1.1 server: request line, headers, `Content-Length` and chunked bodies, keep-alive and pipelining.
The parser is the point: it reads untrusted text under hard limits and never allocates past them.

```
cd examples/http
charmi run      # a loopback session: pipelined requests, a chunked body, two rejected requests
charmi test     # every limit at max and max + 1, malformed requests, a fuzz loop, a socket
```

Read `src/http/session.charmi` first (the connection as a state machine over bytes), then `src/http/app.charmi`
(the handler) and `src/http/server.charmi` (the loopback run `main` prints).  The request parser itself is
`std.http.parse`; the framing of whole messages is std.pipe's `Http` layer.

## What it shows

| piece | file | what |
| --- | --- | --- |
| `parse_head`, `ChunkScan` | `std.http.parse` | incremental, allocation-free parsing: `Incomplete` / `Done` / `Reject(status)`; strings are views of the buffer; the headers are a fixed array |
| limits | `Limits` | request line 414, header count and header bytes 431, body 413 (from the header alone for `Content-Length`; per chunk for chunked), 400 for malformed text; a line that outgrows its limit is rejected before its end arrives |
| `Session` | `src/http/session.charmi` | one connection as bytes in (`feed`), requests answered (`process`), bytes out (`output`): the same code runs in-memory and over a socket; std.pipe's `Stack` cuts the messages |
| keep-alive, pipelining | `Session.process` | HTTP/1.1 stays open, `Connection: close` and HTTP/1.0 close; many requests in one read are answered in order |
| the handler | `src/http/app.charmi` | `fn(&Request, &mut Response)`; `req.header("user-agent")` ignores case |
| the run | `src/http/server.charmi`, `src/main.charmi` | std.net on 127.0.0.1, one thread; every blocking call has its data already queued, so nothing waits for a time |

Strictness that matters for security: bare LF or CR is 400 (no request smuggling through lenient line ends);
whitespace before the colon and obsolete line folding are 400; `Content-Length` with `Transfer-Encoding` is 400;
differing duplicate `Content-Length` is 400; a body length that does not fit 18 digits is 400.

## What it leaves out

HTTP/1.1 only (no TLS, no HTTP/2); no `Expect: 100-continue`; no trailers (read and dropped); no routing beyond three
fixed pages; a request is handled whole (a body is buffered up to `Limits.body`, not streamed); `Transfer-Encoding`
other than `chunked` is 501; the responses always carry `Content-Length`.

## Why the framing is std.pipe, not std.wire

std.wire's `Framing` is length-prefix only, and HTTP is delimited by CRLF: the session cuts messages with std.pipe's
`Http` framing layer and parses each head with `std.http.parse`, which share the contract "nothing until whole, an
error past the limit".
