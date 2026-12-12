# Proposals

Designs of what is not implemented yet.  Each document says so on its first line and describes a feature as it
would be built; none of it can be used today.  When a proposal is built it becomes a note in
[docs/design](../design/README.md).

| Proposal | What it describes |
|---|---|
| [c-interop.md](c-interop.md) | Importing C headers directly (`@c_import`), a per-library sidecar of ownership facts, and C handles as linear values.  What exists today is `extern "c"`, `@repr(c)`, `@link` and `charmi bindgen` ([spec 7](../spec/07-unsafe-ffi-modules-standard-library.md)). |
| [pkg-replay.md](pkg-replay.md) | A first-party `replay` package: session replay for `web` apps, recorded in the browser and played back on an operator page. |
