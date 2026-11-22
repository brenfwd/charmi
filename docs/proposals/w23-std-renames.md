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

`tools/std-renames.tsv`: 178 rows, columns `module, old, new, kind, note`; the note starts with `file:line` and the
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
3. **Socket, poller and scheduler `close` return `IoError!void`** (see "Open questions" below for the alternative).  This reverses item 2 of the std conventions decision (close vs deinit) (and docs/std/index.md
   "Conventions"), which made them `void` because nothing useful can be done with the error.  The sprint target
   says "always returns its error".  [return the error; channel ends stay `void`]
4. **`wire.Ctx.at(version)` -> `Ctx.for_version(version)`?**  `at` reads well but is neither a position nor an error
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

## Open questions

**Q3 in full: does `close` on a socket, poller or scheduler return `IoError!void`?**  A user decision; the rows in
`std-renames.tsv` keep the current proposal (return the error) until it is made.  1,163 `.close()` call sites.

| | Option A: `close` returns `IoError!void` (the rows) | Option B: `close` stays `void` (the std conventions decision, item 2) |
|---|---|---|
| For | one rule (D2) for every release that can fail; matches Go's `Close() error` and the sprint target | the reviewer's argument: Zig (`close` is `void`) and Rust (`Drop` ignores it) drop close errors, because nothing useful can be done with one: the descriptor is gone either way, retrying `close(2)` is wrong (EINTR/EIO leave it closed on Linux) |
| Where the real error is | `close()?` | `shutdown()?` for a socket (the peer sees it), `flush()?` / `sync()?` for a writer: the calls that can report data loss; `close` is then only the release |
| Cost | every caller handles or discards an error nobody acts on | none; files and streams whose last write can fail keep `close(self) E!void` (D2 narrowed to those) |

Probe (`./x try check`): `defer x.close()?` does **not** compile: `T024: the ? operator cannot leave a defer`, with the
help "write `defer f.close()`".  So under option A the idiom for a cleanup is `defer x.close()` with the error
silently discarded, or an explicit `x.close()?` on the success path plus `errdefer x.close()`; option A therefore
buys little where it matters most.  Reviewer's recommendation: option B for sockets, pollers, schedulers and
listeners; D2 keeps `E!void` for file-like streams and finalizers.  Not applied: the user decides.

## 4. The lint: an implementable spec

Style for `std/` and `charmc/src/` is enforced by lint rules, not only described.  Implemented by lane style-lint (`./x style-lint`; decision style-lint records where it differs from this design: the rules the plugin matchers cannot say are checked by tools/style_lint.py, the baseline is tools/style-lint-baseline.tsv and the allowlist tools/style-lint-allow.tsv).  Two vehicles:

* **Plugin rule** (preferred; dogfoods the tool): a `std.syntax.Rule` (std/syntax.charmi:132) in a project fmt
  plugin, run by `charmc fmt --check` and so by `./x preflight`.  Fits what is decided from one file's syntax tree:
  declarations, names, parameter lists, enum variants.
* **Ratchet check** (`tools/ratchet.py` from lane w0-ratchet, baseline `tools/ratchet.json`): a count that may only
  fall; fits cross-file or textual measures.  Do not add a second oversize counter: M1 *is* the ratchet's
  "files over 1500 lines" (82 today, covering `std/` and `charmc/src/`), so the std files over the limit (wire 4370,
  rpc 3936, cli 3795, pipe 3564, collections 4170, testing 2733, sync 2666, fiber 2254, heap 2251, net 1758, str/format
  1570) need no baseline file: splitting one lowers the count and `--update` records it.

Ratchet for plugin rules: a rule's offenders today are `tools/style-lint-baseline.tsv` (`rule, file, item`, generated
from `tools/std-renames.tsv` minus its `keep` rows).  A new offender fails; a baseline row that no longer offends
fails too (the baseline only shrinks; the lane that fixes an item deletes its row; when the last lane lands the
file is deleted).  Permanent exceptions are `tools/style-lint-allow.tsv` (`rule, file glob, item glob, reason`), seeded from the
`keep` rows and: `heap/cexport.charmi:48 free` (the C `free` export), sqlite `Savepoint.release`
(sqlite.charmi:894, a SQL verb), `mem.Allocator.destroy` (the allocator's own verb), `tls.types.release` (refcount
pair with `retain`), and the test helper `tls.charmi:674 close` (excluded, not public API).  Tests:
`tests/unit/test_std_names.py`, one offending and one clean snippet per rule.

Public items of `std/**/*.charmi`, excluding raw bindings (`awslc`, `awslc/ssl`, `sqlite3`, `llvm/c`,
`blake2_raw`: header says "raw, unsafe bindings" or "generated by charmc bindgen").

| Rule | Vehicle | Check | Baseline / allowlist | Also `charmc/src` |
|---|---|---|---|---|
| C1 | plugin | no `pub fn new` / `new_*` | baseline (rename rows) | yes (its types follow the same names) |
| C2 | plugin | no `pub fn with_*` returning `Self` or the type **unless it has a `self` parameter**; `init_*` otherwise (the 4.d false positives net.charmi:115/219, rpc/scope.charmi:373, `fiber.with_lock` take `self`); `Histogram.with_bounds`, `Stack.with_each` take an allocator, so they are `init_*` rows | baseline | yes |
| C3 | plugin | `pub fn create` only in `std.fs` | baseline | no |
| D1 | plugin | `deinit` returns `void`; no `pub fn` named `release`, `drop`, `free`, `destroy`, `dispose` outside `mem` | allowlist | yes |
| D2 | plugin | `close(self)` returns `E!void` except the allowlist (channel ends; or `void` if Q3 is decided B) | allowlist | yes |
| A1 | plugin | `len(self` implies `is_empty(self` | baseline (`add` rows) | yes |
| A2 | plugin | `count(self` takes a second parameter | baseline | no |
| A4 | plugin | `add(self` takes a numeric or same-type operand (warn otherwise); no `append_str`/`add_str` | baseline | no |
| A6 | plugin | no `pub fn copy(self` | baseline | no |
| P1 | plugin | a parameter whose type name ends in `Allocator` comes right after `self`, `comptime` and capability (`&Fs`, `&Net`, `&Env`) parameters | baseline | yes |
| E1, E2, E6, E7 | plugin | variants of **every** public enum (not only `*Error`: `Reject`, `FaultCode`, `CallStatus`, `cli.Kind`, `ErrorKind`) match none of the regex `^Bad[A-Z]`, `^Malformed$`, `^Not[A-Z]` (except `NotFound`, `NotConnected`, `NotDirectory`, `NotAtBoundary`), `^WrongKind$`, `^EndOfStream$`, `^UnexpectedEnd$`, `^Truncated$`, `^StreamEnd$`, `^Alloc$`, `^Timeout$` | baseline | `charmc/src` error enums too |
| E3 | plugin | no variant `LimitExceeded` or `*TooDeep` other than `TooDeep` | baseline | yes |
| E8 | plugin | no public enum or struct named `Error`; no `pub const Error = ...` alias (sqlite.charmi:30) | baseline | yes |
| M1 | ratchet | files over 1,500 lines (existing counter) | `tools/ratchet.json` | yes |
| M1b | ratchet | functions over 150 lines (existing counter) | `tools/ratchet.json` | yes |
| M3 | plugin | no `testdata` directory under `std/` | baseline | no |
| N1 | plugin | no throwaway names: a binding or parameter matching `^[a-z]{1,2}[0-9]+$` (`s3`, `z5`) | baseline | yes (the main one: charmc/src) |
| N2 | plugin | no magic indices: an integer literal used as an index or field slot (`x[3]`, `.slot(7)`) outside a `const`; name it | baseline | yes |
| H1 | plugin | a repeated two-line pattern is not checkable; flag two functions in a file whose bodies are identical after renaming locals (copy-paste variants) | baseline | yes |
| X1 | ratchet | decision citations (a `D-` number) and history wording (phase and slice numbers, the Python bootstrap's name) in source comments | `tools/ratchet.json` (existing counters) | yes (area `charmc/src`) |

Not mechanical, left to review: A3 (`get` vs `at` meaning), A5 (view vs copy), C2's choice of a noun, whether a
type is "sized", whether an extracted helper is readable.  A separate lane implements the table; the plugin rules
live in one project plugin (`tools/lint-plugin/`) so a single `charmc fmt --check` runs them, and N1/N2/H1 run on
`charmc/src` from day one with their own baselines (the offenders today), so the code that is written next must be
clean.
