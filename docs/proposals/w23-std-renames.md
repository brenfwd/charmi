# w23: the std naming table, its rename list and its lint

Lane `w0-naming-table` (w23 sprint plan, section 4 "Standard library API").  A design for the user's review:
nothing is renamed yet.  The rules are in `docs/style.md` "Naming in the standard library" (C1..E8); the
machine-readable list is `tools/std-renames.tsv`; this file explains it, lists the open questions and designs the
lint.  Lanes std-api-1..4 apply the list.

## 1. What the survey found

Inventory of every public function and enum in `std/` (2,344 functions, 153 enums), excluding the generated or
raw bindings (`awslc`, `awslc/ssl`, `sqlite3`, `llvm/c`, `blake2_raw`) and private test helpers.

| Area | Found | Rule |
|---|---|---|
| Constructors | `init` 61, `new` 30 (+ `try_new` 2, `new_v4`/`new_v6`/`new_root`, `new_like` 7), `with_capacity` 8, `create` 5 (one a file, four allocations), `from` 8 | C1-C3 |
| Release | `deinit` 82, `close` 23 (19 OS-resource `close`s return `void`), `release`, `drop`, `dispose` | D1-D2 |
| Sizes | `len` 28, `is_empty` 17: 12 types have `len` without `is_empty` | A1 |
| `count` | occurrences in `str`, `simd`; a tally in `aead` (2), `metrics.Histogram`, `sync.Shared` | A2 |
| `at` | positional on `embed.Dir`, `JsonRef` (beside a keyed `get`: fine); a level setter on `pipe.Zlib`/`Deflate`; a constructor `wire.Ctx.at`; an error location `IoError.at`, `wire.Error.at` | A3 |
| Verbs | `add` means arithmetic (`metrics`, `event.Interest`, LLVM `add`) and also insert (`x509.Roots.add`, `syntax.Text.add`) | A4 |
| Views | `ListWriter.bytes` (a view), `Nonce.bytes` (a copy), `JsonRef.items` (elements; Python's `items` is pairs) | A5 |
| Copies | `clone` 14, `copy` 3, `duplicate` 1 | A6 |
| Allocator position | first in every constructor; after the other arguments in `cli.try_parse`, `try_with_config`, `crypto.box.seal`/`open`/`_with` | P1 |
| Errors | `Bad*` 19 variants, `Invalid*` 12, `Malformed` 4, `NotUtf8` 2, end of input as `EndOfStream`, `UnexpectedEnd`, `Truncated` (4 enums), `StreamEnd`; `Timeout` beside `TimedOut`; `Alloc` beside `OutOfMemory`; four bare `Error` types (`db`, `pipe`, `rpc`, `wire`) and `syntax.WireError` | E1-E8 |
| Modules | `collections.charmi` 4,170 lines; `std/embed_testdata/`; `std.ct` and `std.crypto.ct`; `collections.Arena` beside the allocator `heap.Arena` | M1-M4 |

`std/hash` (non-cryptographic) and `std/crypto/hash` are different jobs and stay; `std/sqlite3` (raw bindings) and
`std/db/sqlite` (the safe driver) likewise.

## 2. The list

`tools/std-renames.tsv`: 175 rows, columns `module, old, new, kind, note`; the note starts with `file:line` and the
rule.  Kinds and how each is applied:

| Kind | Rows | Applied as |
|---|---|---|
| `rename` (function) | 74 | `.Rename` rule (`charmi rename`) |
| `variant` (error enum variant) | 43 | `.Rename` rule |
| `type` (type name) | 7 | `.Rename` rule |
| `move` (module split or move) | 10 | `.Move` rule |
| `signature` (return type or parameter order) | 24 | by hand; the compiler finds every caller |
| `add` (`is_empty`) | 12 | by hand, one line each |
| `keep` (a documented exception) | 5 | the lint's allowlist |

Call sites in the repository (upper bounds: the patterns also match charmc's own types): `.new(` 793 lines in 315
files; `.new_like(` 435 in 52; error variants renamed by E1/E2 552 in 93; bare `X.Error` 105 in 31; `.close()`
1,163 in 272 (only the 19 changed types matter, and a `void` -> `!void` change makes every unhandled caller a
compile error, which is the point).

Suggested lane split (the list's `module` column): std-api-1 collections, str, mem, sync (C1, C2, A1-A6, M1, M2);
std-api-2 io, fs, net, event, fiber, process, thread (D2 signatures, E2, E7); std-api-3 crypto, pipe, compress,
base64, json (E1-E5, A2, A5); std-api-4 rpc, wire, db, log, metrics, cli, syntax, llvm (E8, P1, rest).  The
`close` signature change (D2) goes first or alone: it touches the most callers.

## 3. Questions for the user (default in brackets; work proceeds on the default)

1. **`with_capacity` -> `init_capacity`?** Zig's spelling; groups every constructor under `init` in completion.
   Rust users expect `with_capacity`.  [rename]
2. **`Allocator.create(T)` -> `alloc_one(T)`?** Frees `create` for "a new file" only.  Zig keeps `create`/`destroy`.
   [rename]
3. **Socket, poller and scheduler `close` return `IoError!void`.**  This reverses D-3352 item 2 (and docs/std.md
   "Conventions"), which made them `void` because nothing useful can be done with the error.  The sprint target
   says "always returns its error".  [return the error; channel ends stay `void`]
4. **`wire.Ctx.at(version)` -> `Ctx.at_version`?**  `at` reads well but is neither a position nor an error
   location.  [rename]
5. **Crypto and pipe error words**: `CryptoError.BadTag` -> `AuthFailed` (as `pipe.Reject.AuthFailed`), and
   `pipe.Reject.Malformed` -> `InvalidField` (an `Invalid(Expect)` variant already exists).  [both]
6. **`IoError.Short`** (a reader or writer reported more bytes than it was given) is a broken implementation, not
   end of input.  [keep]
7. **`syntax.WireError` -> `PluginError`**, so that `wire.Error` can become `WireError`.  [rename]
8. **`collections.Arena` -> `TypedArena`**: it is an id-indexed list, not an allocator, and shares its name with
   `heap.Arena`.  [rename]
9. **`std.crypto.ct` is pure Charmi constant-time code**, which the no-home-made-crypto rule forbids.  Merge into
   `std.ct` over aws-lc's `CRYPTO_memcmp`.  [merge; std-api-3]

## 4. The lint (`./x preflight`, rule `std-names`)

A Python check in `tools/preflight.py` (beside the formatter check) over the public items of `std/**/*.charmi`,
excluding raw bindings (a module whose header says "raw, unsafe bindings" or "generated by charmc bindgen").  It
reads declarations with the same line scanner that produced this list (`pub const X = ... struct|enum`,
`pub fn name(params) ret`), so it costs well under a second.

| Rule | Mechanical check |
|---|---|
| C1 | no `pub fn new` and no `pub fn new_*` |
| C2 | no `pub fn with_*` returning `Self` or the type (the `init_*` form) |
| C3 | `pub fn create` only in `std.fs` |
| D1 | `deinit` returns `void`; no `pub fn` named `release`, `drop`, `free`, `destroy`, `dispose` outside `mem` and the allowlist |
| D2 | `close(self: Self)` returns `E!void`, except the allowlist (channel ends) |
| A1 | a type with `pub fn len(self` has `pub fn is_empty(self` |
| A2 | `pub fn count(self` takes a second parameter |
| A4 | `pub fn add(self` takes a numeric or same-type operand (warn otherwise) |
| A6 | no `pub fn copy(self` (`clone`) |
| P1 | an `Allocator` parameter comes right after `self`, `comptime` and capability (`&Fs`, `&Net`, `&Env`) parameters |
| E1, E2, E6, E7 | variants of a public enum whose name ends in `Error` (or that is an error payload) match none of `Bad[A-Z]*`, `Malformed`, `Not[A-Z]*` (except `NotFound`, `NotConnected`, `NotDirectory`, `NotAtBoundary`), `WrongKind`, `EndOfStream`, `UnexpectedEnd`, `Truncated`, `StreamEnd`, `Alloc`, `Timeout` |
| E3 | no variant `LimitExceeded` or `*TooDeep` other than `TooDeep` |
| E8 | no public enum or struct named `Error` |
| M1 | no file in `std/` over 1,500 lines (generated bindings excepted) |
| M3 | no `testdata` directory under `std/` |

Not mechanical, left to review: A3 (`get` vs `at` meaning), A5 (view vs copy), C2's choice of a noun, and whether
a type is "sized".

**Ratchet.**  The first lint lands with `tools/std-names-baseline.tsv`, the offenders of today (generated from
`tools/std-renames.tsv` minus its `keep` rows).  Preflight fails on an offender not in the baseline (a new
violation) and on a baseline row that no longer offends (so the baseline only shrinks: the lane that fixes an item
deletes its row).  The `keep` rows become the permanent allowlist, `tools/std-names-allow.tsv`, each with its
reason.  When std-api-1..4 land, the baseline is empty and is deleted.  Tests: `tests/unit/test_std_names.py`
with one offending and one clean snippet per rule.
