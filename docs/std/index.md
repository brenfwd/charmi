# The Charmi standard library: a user's guide

The language is specified in docs/spec/index.md; this guide shows how the standard library fits together, chapter
by topic.  [Modules](04-modules.md) lists every module of `std/` with a line on what it is.

<!-- split-docs:toc -->
## Chapters

- [The `Env` capability](01-the-env-capability.md)
- [Owning values and `?`: `errdefer`](02-owning-values-and.md)
- [Strings and printing](03-strings-and-printing.md)
- [Modules](04-modules.md)
- [Tests](05-tests.md)
- [From Rust](06-from-rust.md)
- [Embedded directories: `std.embed`](07-embedded-directories.md)
- [Math and hashing](08-math-and-hashing.md)
- [Vectors and SIMD](09-vectors-and-simd.md)
- [Threads and synchronization](10-threads-and-synchronization.md)
- [Fibers](11-fibers.md)
- [Signals: `std.os.signal`](12-signals.md)
- [Compression](13-compression.md)
- [Cryptography](14-cryptography.md)
- [Databases: `std.db` and `std.sqlite3`](15-databases.md)
- [Base64: `std.base64`](16-base64.md)
- [JSON](17-json.md)
- [Binary protocols: `std.wire`](18-binary-protocols.md)
- [Compatibility locks: `std.compat`](19-compatibility-locks.md)
- [Remote calls: `std.rpc`](20-remote-calls.md)
- [Stream pipelines: `std.pipe`](21-stream-pipelines.md)
- [Command lines: `std.cli`](22-command-lines.md)
- [Portability](23-portability.md)
- [Static builds](24-static-builds.md)
- [Collections and formatting conveniences](25-collections-and-formatting-conveniences.md)
- [Everyday helpers](26-everyday-helpers.md)
- [UUIDs: `std.uuid`](27-uuid.md)
- Web front ends and the Web Push hub (`web.spa`, `web.Live`, `web.Push`, `web.pwa`) are the first-party package
  `web` (`charmi add web`): [front ends](../../pkg/web/docs/front-ends.md), [Web Push](../../pkg/web/docs/push.md).
  std keeps the protocol layer: `std.web.push` (RFC 8030/8291/8292, VAPID) and `std.web.ts` (TypeScript declarations).
- [HTTP: `std.http`](29-http.md)
- [Typed SQL: `std.db.orm`](30-typed-sql.md)
- [Database migrations: `std.db.migrate`](31-database-migrations.md)
- [URLs: `std.url`](32-urls.md)
- [Bluetooth serial links: `net.RfcommStream`](33-bluetooth-serial.md)
- [File watching: `std.fs.watch`](34-file-watching.md)
- [Line differences: `std.diff`](35-diff.md)
<!-- /split-docs:toc -->
