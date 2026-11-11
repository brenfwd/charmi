# HTTP/1.1 server with a bounded parser

A minimal HTTP/1.1 server: request line, headers, `Content-Length` and chunked bodies, keep-alive and pipelining.
Phase 11z, item 2.  The parser is the point: it reads untrusted text under hard limits and never allocates past them.

```
cd examples/http && charmc run          # a loopback session: pipelined requests, a chunked body, two rejected requests
cd examples/http && charmc test         # every limit at max and max + 1, malformed requests, a fuzz loop, a socket
```

## What it shows

| piece | file | what |
| --- | --- | --- |
| `parse_head`, `parse_chunked` | `src/http/parse.charmi` | incremental, allocation-free parsing: `Incomplete` / `Done` / `Reject(status)`; strings are views of the buffer; the headers are a fixed array |
| limits | `Limits` | request line 414, header count and header bytes 431, body 413 (from the header alone for `Content-Length`; per chunk for chunked), 400 for malformed text; a line that outgrows its limit is rejected before its end arrives |
| `Session` | `src/http/session.charmi` | one connection as bytes in (`feed`), requests answered (`process`), bytes out (`output`): the same code runs in-memory and over a socket, like std.pipe's `Stack` |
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

## Findings against std.wire (docs/backlog.md "std.wire follow-ups")

* std.wire's `Framing` is length-prefix only: HTTP's delimiter (CRLF) and line framing has no std.wire form, so this
  demo's parser is hand-written and shares nothing with std.wire except the idea of `Incomplete` / error with a limit.  A
  `Framing` kind `.Delimiter(bytes, max)` (with the same "None until whole, error past the limit" contract) would let
  std.pipe's `Stack` carry HTTP heads.
* `Session` is std.pipe's idea (own the read-ahead, whole frames out) written again for text; that it fits in 100 lines
  says the idea generalises, and that it is not reusable says the framer interface needs a delimiter implementation.
