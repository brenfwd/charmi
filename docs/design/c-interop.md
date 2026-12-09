# C interoperability

Charmi talks to C directly from source through `@c_import(...)`, evaluated at compile time by charmc's statically linked libclang and cached by header content hash. Library metadata lives once in a checked-in TOML sidecar next to `third_party/deps.toml` (or `[c]` in `charmi.toml`), never repeated at call sites. Packages with C sources declare them under `[c]` in `charmi.toml`, compiled in-process by charmc's embedded clang against LLVM-libc and linked statically through embedded lld. No offline bindgen step, no external C compiler, no dynamic libraries, no musl or glibc.

The bar is **MAGICAL**:

```charmi
const sql = @c_import("sqlite3.h")

pub fn main(env: &Env) !void {
    let db = sql.Db.open(":memory:")?
    defer db.close()
    io.println(&mut env.stdout(), "SQLite {}", sql.libversion())
}
```

One line to import a C library, automatic static linking inferred from the dependency that owns the header, compile-time linear handles that cannot leak, automatic `const char *` string conversion, safe pure getters with no `unsafe` ceremony, full LSP autocomplete and go-to-definition into `.h` files, and pay-only-for-what-you-use static binaries.

## 1. User surface and library sidecars

### Source syntax: headers only

A module imports C headers by binding `@c_import(...)` to a top-level `const`:

```charmi
// Single header (common case):
const sql = @c_import("sqlite3.h")

// Multiple headers (synthesizes an in-memory virtual #include TU, no umbrella .h needed):
const lz4 = @c_import(["lz4.h", "lz4hc.h", "lz4frame.h"])
```

- **Module-level only**: `@c_import(...)` is valid only as the initializer of a top-level `const NAME = @c_import(...)` with no type annotation (using it elsewhere, or with a type annotation, is `F0107` with a `help` showing the module-level form).
- **One consistent parse per header**: Build facts (`define`, `include`, `flags`, `link`) live **only** in `[c]` in `charmi.toml` or the dependency's sidecar TOML — **never** at `@c_import` call sites (passing build flags at a call site is `F0107` with a `help` directing the user to `[c]` or the sidecar). A header therefore parses identically in every module of a build and shares one cached translation unit.
- **Namespace visibility**: `NAME` binds a synthetic module namespace (`SymKind.Import`), private by default (`pub const NAME = ...` re-exports it). Keeping raw C imports private inside a wrapper module replaces checked-in `std/*_raw.charmi` files.
- **Local overrides**: Call sites may pass only non-ABI declaration filters (`allow`, `block`) that never change how clang preprocesses or parses the header.

### Checked-in sidecar schema (Swift API Notes model)

All library-specific knowledge lives once in a checked-in TOML sidecar:
- For vendored dependencies: `third_party/cinterop/<dep>.toml` (beside `third_party/deps.toml`, copied into `<vendored-entry>/cinterop.toml` and embedded in release packs by `vendored_embed`).
- For user packages: `[c]` in `charmi.toml` with `cinterop = "lib.cinterop.toml"` (path inside the package).

No stringly DSL — every rule is a typed TOML table validated with `K0001` spans, formatted cleanly, and understood by LSP hover and completion:

| Table / Key | Type | Meaning |
|---|---|---|
| `[library] link` | string or `[string]` | Static archive(s) to emit as `@link(...)` when any header in `headers` is imported (`F0202` for non-libc, non-vendored system libs). |
| `[library] headers` | `[string]` | Public headers owned by this library; `@c_import("h.h")` matches this sidecar automatically. |
| `[library] defines` / `include` / `flags` | `[string]` | Preprocessor defines, package-relative include dirs, and allowlisted clang flags. |
| `[library] bootstrap_emit` | path (optional) | Checked-in `charmc cimport --emit` file for modules `charmc` itself imports during stage 0 bootstrap (Section 8). |
| `[functions.<name>] safe` | bool | Marks an audited pure/total C function safe to call without `unsafe` (Rust 2024 `unsafe extern { safe fn }` model). |
| `[functions.<name>] alias` | string | Short Charmi name in the imported namespace (e.g. `sqlite3_libversion` -> `libversion`). |
| `[functions.<name>] return_cstr` | bool | Converts a returned `const char *` to `[]u8` (or `?[]u8` if nullable) via `strlen`. |
| `[functions.<name>] cstr_params` | `[string]` | `const char *` parameters accepting Charmi `[]u8` / `[:0]u8` (rejecting interior NULs). |
| `[functions.<name>] noescape` | `[string]` | Pointer parameters C never retains past the call; emitted with `@noescape`. |
| `[functions.<name>] slices` | `[{ ptr, len, mut? }]` | Pairs a C pointer + length parameter into a single Charmi `[]T` / `[]mut T` slice parameter. |
| `[functions.<name>] error` | table | Error-union mapping: `{ kind = "errno", fail = "neg1" \| "null" }`, `{ kind = "ne", ok = ... }`, `{ kind = "nonzero" }`, `{ kind = "negative" }`, `{ kind = "pred", fn = "...", msg = "..." }`. |
| `[functions.<name>] format` | `{ fmt_arg, first_va }` | Enables compile-time `printf`-style format checking (also auto-inferred from clang `__attribute__((format(printf, ...)))`). |
| `[handles.<Name>]` | table | Declares a `@sealed` linear handle type (`kind = "ptr"` or `"pinned"`, `c_type`, `send`, `sync`, `create.*`, `free.*`, `methods.*`). |
| `[handles.<Name>.create.<fn>]` | table | Constructor: `c_fn`, optional `out_param`, `args`, `error`, `err_msg`, `on_error = "free" \| "keep"`. |
| `[handles.<Name>.free.<fn>]` | table | Consuming destructor: `c_fn`, optional `self_param`, optional `error`. |
| `[handles.<Name>.methods.<fn>]` | table | Bound method taking `&self` / `&mut self` (maps `self` to `self_param`), inheriting `error`/`slices`/`cstr_params`/`callback`. |

### Full sidecar examples

#### 1. LZ4 (`third_party/cinterop/lz4.toml`)

```toml
[library]
link = "lz4"
headers = ["lz4.h", "lz4hc.h", "lz4frame.h"]

[functions.LZ4_compressBound]
safe = true

[functions.LZ4_versionNumber]
safe = true

[functions.LZ4_versionString]
safe = true
return_cstr = true

[functions.LZ4F_isError]
safe = true

[functions.LZ4F_getErrorName]
safe = true
return_cstr = true

[functions.LZ4_compress_default]
noescape = ["src", "dst"]
slices = [{ ptr = "src", len = "srcSize" }, { ptr = "dst", len = "dstCapacity", mut = true }]

[functions.LZ4_compress_HC]
noescape = ["src", "dst"]
slices = [{ ptr = "src", len = "srcSize" }, { ptr = "dst", len = "dstCapacity", mut = true }]

[functions.LZ4_decompress_safe]
noescape = ["src", "dst"]
slices = [{ ptr = "src", len = "compressedSize" }, { ptr = "dst", len = "dstCapacity", mut = true }]

[functions.LZ4F_compressFrame]
noescape = ["dstBuffer", "srcBuffer"]

[functions.LZ4F_decompress]
noescape = ["dstBuffer", "srcBuffer"]

[handles.Stream]
c_type = "LZ4_stream_t"
kind = "ptr"
send = true
sync = false

[handles.Stream.create.new]
c_fn = "LZ4_createStream"
error = { kind = "null" }

[handles.Stream.free.free]
c_fn = "LZ4_freeStream"

[handles.DecompCtx]
c_type = "LZ4F_dctx"
kind = "ptr"
send = true
sync = false

[handles.DecompCtx.create.create]
c_fn = "LZ4F_createDecompressionContext"
out_param = "dctxPtr"
args = ["version"]
error = { kind = "pred", fn = "LZ4F_isError", msg = "LZ4F_getErrorName" }

[handles.DecompCtx.free.free]
c_fn = "LZ4F_freeDecompressionContext"
```

#### 2. SQLite (`third_party/cinterop/sqlite.toml`)

```toml
[library]
link = "sqlite3"
headers = ["sqlite3.h"]

[functions.sqlite3_libversion]
alias = "libversion"
safe = true
return_cstr = true

[functions.sqlite3_libversion_number]
alias = "libversion_number"
safe = true

[handles.Db]
c_type = "sqlite3"
kind = "ptr"
send = true     # compiled with SQLITE_THREADSAFE=1
sync = false

# Default open: frees the partial sqlite3 handle on failure after copying sqlite3_errmsg(db).
[handles.Db.create.open]
c_fn = "sqlite3_open_v2"
out_param = "ppDb"
args = ["filename", "flags", "zVfs"]
cstr_params = ["filename", "zVfs"]
defaults = { flags = "SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE", zVfs = "null" }
error = { kind = "ne", ok = "SQLITE_OK" }
on_error = "free"
err_msg = "sqlite3_errmsg"

# Diagnostic open: keeps the linear Db handle inside Err(OpenError { code, db }) so the caller
# can inspect sqlite3_errmsg(db) / extended error codes and MUST still call db.close().
[handles.Db.create.open_keep_on_error]
c_fn = "sqlite3_open_v2"
out_param = "ppDb"
args = ["filename", "flags", "zVfs"]
cstr_params = ["filename", "zVfs"]
error = { kind = "ne", ok = "SQLITE_OK" }
on_error = "keep"

[handles.Db.free.close]
c_fn = "sqlite3_close_v2"
error = { kind = "ne", ok = "SQLITE_OK" }

[handles.Db.methods.errmsg]
c_fn = "sqlite3_errmsg"
safe = true
return_cstr = true

[handles.Db.methods.exec]
c_fn = "sqlite3_exec"
cstr_params = ["sql"]
callback = { fn_param = "callback", ctx_param = "arg", scoped = true }
error = { kind = "ne", ok = "SQLITE_OK" }
```

#### 3. zlib (`third_party/cinterop/zlib.toml`)

```toml
[library]
link = "z"
headers = ["zlib.h"]
defines = ["HAVE_UNISTD_H"]

[functions.zlibVersion]
safe = true
return_cstr = true

[functions.compressBound]
safe = true

# z_stream is caller-owned and internally stores `state->strm == strm`: moving the struct while
# initialized is UB. `kind = "pinned"` makes DeflateStream a linear view borrowing `&mut place`.
[handles.DeflateStream]
c_type = "z_stream"
kind = "pinned"
send = false
sync = false

# `deflateInit` is a Tier 1 forwarding macro: `deflateInit_(strm, level, ZLIB_VERSION, sizeof(z_stream))`.
[handles.DeflateStream.create.init]
c_fn = "deflateInit"
self_param = "strm"
args = ["level"]
error = { kind = "ne", ok = "Z_OK" }

[handles.DeflateStream.free.end]
c_fn = "deflateEnd"
self_param = "strm"
error = { kind = "ne", ok = "Z_OK" }

[handles.DeflateStream.methods.deflate]
c_fn = "deflate"
self_param = "strm"
args = ["flush"]

[handles.InflateStream]
c_type = "z_stream"
kind = "pinned"
send = false
sync = false

[handles.InflateStream.create.init]
c_fn = "inflateInit"
self_param = "strm"
error = { kind = "ne", ok = "Z_OK" }

[handles.InflateStream.free.end]
c_fn = "inflateEnd"
self_param = "strm"
error = { kind = "ne", ok = "Z_OK" }
```

#### 4. aws-lc digest header (`third_party/cinterop/aws-lc.toml`, excerpt for `openssl/digest.h`)

```toml
[library]
link = ["crypto"]
headers = ["openssl/digest.h"]
# charmc itself imports std.crypto -> std.awslc during stage 0 bootstrap (wasm seed has no libclang),
# so aws-lc uses checked-in `charmc cimport --emit` output verified by `./x preflight`.
bootstrap_emit = "std/awslc.charmi"

[functions.EVP_sha256]
safe = true

[handles.DigestCtx]
c_type = "EVP_MD_CTX"
kind = "ptr"
send = true
sync = false

[handles.DigestCtx.create.new]
c_fn = "EVP_MD_CTX_new"
error = { kind = "null" }

[handles.DigestCtx.free.free]
c_fn = "EVP_MD_CTX_free"

[handles.DigestCtx.methods.init_ex]
c_fn = "EVP_DigestInit_ex"
self_param = "ctx"
args = ["type_", "engine"]
defaults = { engine = "null" }
error = { kind = "ne", ok = 1 }

[handles.DigestCtx.methods.update]
c_fn = "EVP_DigestUpdate"
self_param = "ctx"
noescape = ["data"]
slices = [{ ptr = "data", len = "len" }]
error = { kind = "ne", ok = 1 }

[handles.DigestCtx.methods.final_ex]
c_fn = "EVP_DigestFinal_ex"
self_param = "ctx"
noescape = ["md_out", "out_size"]
error = { kind = "ne", ok = 1 }
```

### Header resolution order

1. Package `[c] include` directories from `charmi.toml` (confined to the package; `..` escape is `K0004`)
2. Directory of the importing `.charmi` file
3. `include/` directory of the vendored dependency whose sidecar owns the header
4. Clang builtin resource headers (`stddef.h`, `stdint.h`, `stdarg.h`, `stdbool.h`)
5. Target LLVM-libc `include/` directory (macOS: LLVM-libc overlay + SDK headers; wasm32: `llvm-libc-wasm/include`)

Host `/usr/include` is **never** added on Linux static builds, guaranteeing cross-compilation purity against LLVM-libc.

### What is translated

| C construct | Charmi translation | Notes |
|---|---|---|
| Functions | `extern "c" fn name(...) Ret` | Callable only inside `unsafe` unless marked `safe = true` in the sidecar (Rust 2024 `unsafe extern { safe fn }` model). Preserves `__asm__` link names. |
| `static inline` functions | Generated companion `.c` shim with out-of-line symbol | Emitted lazily only for `static inline` functions referenced by Charmi code (pay-for-use). |
| Structs | `pub const S = @repr(c) struct { ... }` + `comptime` layout asserts | Anonymous/nested structs get deterministic names; `__attribute__((packed))` -> `@packed`; `_Alignas(N)` / `__attribute__((aligned(N)))` -> `@align(N)`. Generated `comptime` asserts verify `size`, `align`, and every field `offset` against clang's `ASTRecordLayout`. |
| Unions | `pub const U = @repr(c) union { ... }` + layout asserts | Untagged C union; field reads require `unsafe`. |
| Enums | **Open integer enums** (`pub const E = Tag` + typed constants) | Never a closed Charmi `enum`. C enums may hold any bit pattern of their underlying integer type; an exhaustive `match` without `_` is rejected at compile time (preventing UB). |
| Typedefs | `pub const Alias = Target` | Resolves standard fixed-width types (`uint32_t` -> `u32`, `size_t` -> `usize`, `_Bool` -> `bool`). |
| Constants | `pub const NAME = VALUE` | Object-like `#define` integer, float, char, and string literals evaluated via clang. |
| Function-like macros (Tier 1) | Safe `pub fn` (pure exprs) or forwarding `pub fn` (calls into C) | Includes **both** pure arithmetic/cast/bitmask macros (`#define LZ4_COMPRESSBOUND(n) ...`, safe by default) **and** function-forwarding macros (`#define deflateInit(strm, lvl) deflateInit_((strm), (lvl), ZLIB_VERSION, (int)sizeof(z_stream))`, substituting `sizeof(T)` with `T.size`). |
| Function-like macros (Tier 2) | Companion `.c` shim or actionable skip note | Statement expressions, token pasting, or type-generic macros that cannot translate directly are noted clearly. |
| Bitfields | Backing integer storage + generated typed getter/setter methods | Matches clang bit offsets and target endianness. |
| Variadics | `extern "c" fn f(fmt: *u8, ...) i32` | C default argument promotions (`f32` -> `f64`, integers narrower than `c_int` -> `c_int`/`c_uint`) enforced at call sites; `printf`-like functions (`__attribute__((format(printf, ...)))` or sidecar `format`) get compile-time format-string / argument-type checks. |
| Flexible array members | Trailing `[0]T` field + `unsafe fn <field>_ptr(&self) *T` / `_slice(n)` | Struct cannot be copied by value past its header; accessor computes aligned tail pointer. |
| Opaque types | `pub const T = @repr(c) struct {}` (non-constructible) | Incomplete C structs (`struct sqlite3;`, `struct LZ4F_dctx_s;`). Pointer-only (`*T`, `*mut T`, `?*mut T`); constructing or byte-moving by value is rejected. |
| Callbacks | `?extern "c" fn(Args) Ret` (or nonnull `extern "c" fn`) | Closure bridging in Section 5. |
| `extern` & TLS globals | Typed `extern "c"` static pointer accessors (`unsafe`) | Global variables (`extern int optind;`) and `_Thread_local` globals expose `unsafe fn <name>_ptr() *mut T` (and `*T` for `const`). |
| Special C types policy | Explicit handling per type | `_Atomic(T)` -> `std.sync.Atomic(T)` where width/alignment matches (1/2/4/8B), else opaque aligned storage; `__int128` / `unsigned __int128` -> `i128` / `u128` (ABI-checked); `long double` -> skipped with diagnostic (divergent 80-bit/128-bit ABI across targets); `_Complex` -> skipped with diagnostic (never silently mis-passed). |

## 2. Types, strings, slices, and the unsafe boundary

### Integer and character mapping per target

Widths and signedness are queried directly from libclang for the active `--target` triple (`LP64` on Linux/macOS x86_64 & aarch64, `ILP32` on `wasm32-wasi`):

| C type | x86_64-linux | aarch64-linux / aarch64-macos | wasm32-wasi | `std.ffi.c` alias |
|---|---|---|---|---|
| `char` | `i8` | `u8` (Linux) / `i8` (macOS) | `i8` | `c_char` |
| `signed char` / `unsigned char` | `i8` / `u8` | `i8` / `u8` | `i8` / `u8` | `c_schar` / `c_uchar` |
| `short` / `unsigned short` | `i16` / `u16` | `i16` / `u16` | `i16` / `u16` | `c_short` / `c_ushort` |
| `int` / `unsigned int` | `i32` / `u32` | `i32` / `u32` | `i32` / `u32` | `c_int` / `c_uint` |
| `long` / `unsigned long` | `i64` / `u64` | `i64` / `u64` | `i32` / `u32` | `c_long` / `c_ulong` |
| `long long` / `unsigned long long` | `i64` / `u64` | `i64` / `u64` | `i64` / `u64` | `c_longlong` / `c_ulonglong` |
| `size_t` / `ssize_t` / `ptrdiff_t` | `usize` / `isize` / `isize` | `usize` / `isize` / `isize` | `usize` / `isize` / `isize` | `usize` / `isize` |
| `intN_t` / `uintN_t` | `iN` / `uN` | `iN` / `uN` | `iN` / `uN` | `iN` / `uN` |
| `float` / `double` / `_Bool` | `f32` / `f64` / `bool` | `f32` / `f64` / `bool` | `f32` / `f64` / `bool` | `f32` / `f64` / `bool` |

### Pointers, `const`, nullability, strings, and slice pairing

- **Const & nullability**: `const T *` -> `?*T`, `T *` -> `?*mut T`, `const void *` -> `?*u8`, `void *` -> `?*mut u8`. Clang `_Nonnull` or `__attribute__((nonnull(i)))` narrows to `*T` / `*mut T`.
- **Arrays**: `[N]T` in structs; decays to `?*mut T` / `?*T` in parameters (`T a[static N]` -> non-null `*mut T` / `*T`).
- **Slice pairing (`[*]T + len`)**: Sidecar `slices = [{ ptr = "src", len = "srcSize" }]` projects `(ptr, len)` pairs onto Charmi `[]T` / `[]mut T` parameters in generated wrappers with checked length conversion (`i32.try_from(s.len)`).
- **C strings (`const char *`)**:
  - Sidecar `cstr_params` accept Charmi string literals / `[:0]u8` zero-copy or `[]u8` (stack-copied with trailing NUL for short strings, rejecting interior NUL bytes).
  - Sidecar `return_cstr = true` converts returned `const char *` to `[]u8` (or `?[]u8` if nullable) via `strlen`, so `io.println("{}", sql.libversion())` requires zero `unsafe`.

### Unsafe boundary and `safe` externs

- Raw C functions default to `unsafe` and require `// SAFETY:` comments under `charmc audit --require-safety` (mandatory in `std`).
- Sidecar `safe = true` functions and pure Tier 1 macro-derived functions emit safe `pub fn` wrappers so pure getters (`LZ4_compressBound`, `LZ4F_isError`, `LZ4_versionNumber`, `sqlite3_libversion`) need no `unsafe` or `// SAFETY:` ceremony at call sites.
- `charmc audit` attributes every `@c_import` extern, `@link`, and sidecar `safe = true` promise to the importing module and its sidecar, keeping the trusted computing base explicit and auditable.
- Sidecar `noescape = [...]` emits `@noescape` on the named pointer parameters so Charmi's borrow checker allows passing borrowed slice `.ptr` values safely.

## 3. Linear handles and error-union sugar

Two handle shapes cover every real C library without hand-written wrappers:

### Shape A: Pointer-backed heap handles (`kind = "ptr"`, e.g. `sqlite3`, `LZ4F_dctx`, `EVP_MD_CTX`)

- Emits `pub const Db = @sealed @not_send @not_sync linear struct { raw: *mut sqlite3 }` (`send`/`sync` set from sidecar).
- **Never byte-moved**: the C object stays at its heap address behind `raw: *mut T`. Moving `Db` moves only the pointer; forgetting `db.close()` on any path is `L0001`; double-closing is `L0002`.
- **Error-path handle semantics (`sqlite3_open_v2`)**:
  - `on_error = "free"`: when `sqlite3_open_v2` fails but populates `*ppDb`, the generated wrapper copies `sqlite3_errmsg(*ppDb)` into the error value, calls `sqlite3_close_v2(*ppDb)` immediately, and returns `Err(err)`.
  - `on_error = "keep"`: returns `Err(OpenError { code, db: ?Db })` where `OpenError` is itself **linear**, forcing the caller to inspect and `close()` the failed handle (discarding it is `L0001`).

### Shape B: Caller-owned in-place pinned handles (`kind = "pinned"`, e.g. `z_stream`)

Libraries like zlib (`z_stream`) store internal self-pointers (`state->strm == strm`) into caller-allocated storage: moving the struct while live is silent memory corruption.

```charmi
var place = z.z_stream.zeroed()
let strm = z.DeflateStream.init(&mut place, z.Z_DEFAULT_COMPRESSION)?
defer strm.end()   // consumes linear view `strm`, releasing the borrow on `place`
```

- `DeflateStream` is a **linear view** holding `raw: &mut z_stream`.
- While `strm` is live, Charmi's borrow checker forbids moving, overwriting, aliasing, or returning `place` (`B0001`/`B0101`), and linearity forbids skipping `strm.end()` (`L0001`).
- Zero heap allocation, zero relocation bugs, and the exact same invariant needed for non-trivially-relocatable C++ types.

### `errno` and return-code to error-union mapping

- **`errno` (no-yield rule)**: `error = { kind = "errno", fail = "neg1" | "null" }` reads target `errno` **immediately** after the C call with **no yield point** in between. Because Charmi fibers can migrate across OS threads at yield points, any suspension between a C call and reading `errno` would read the wrong thread's `errno` (normative rule in spec 7.2; a wrapper yielding before reading `errno` is rejected).
- **Return codes and predicates**: `{ kind = "ne", ok = ... }`, `{ kind = "nonzero" }`, `{ kind = "negative" }`, and `{ kind = "pred", fn = "LZ4F_isError", msg = "LZ4F_getErrorName" }` map C status codes to typed error unions (`CError!T`) with `Format` support.

### Before / after on real code (`std/compress/lz4.charmi`)

**Before** (938-line generated `std/lz4_raw.charmi` + `third_party/patches/lz4/lz4_all.h` + `unsafe` on pure functions + manual `LZ4F_dctx` free):

```charmi
import std.lz4_raw as raw

pub fn compress_bound(n: usize) ?usize {
    let m = i32.try_from(n) ?? return None
    // SAFETY: `m` is a valid i32; LZ4_compressBound reads no memory.
    let b = unsafe { raw.LZ4_compressBound(m) }
    if b <= 0 { return None }
    usize.try_from(b)
}
```

**After** (0 lines of `std/lz4_raw.charmi`, 1-line import, safe pure getters, linear `DecompCtx`):

```charmi
const raw = @c_import(["lz4.h", "lz4hc.h", "lz4frame.h"])

pub fn compress_bound(n: usize) ?usize {
    let m = i32.try_from(n) ?? return None
    let b = raw.LZ4_compressBound(m)
    if b <= 0 { return None }
    usize.try_from(b)
}

pub fn decompress_frame(src: []u8, limit: usize, out: &mut List(u8)) Lz4Error!void {
    let ctx = raw.DecompCtx.create(raw.LZ4F_VERSION as u32).map_err(|_| Lz4Error.OutOfMemory)?
    defer ctx.free()
    let start = out.len()
    errdefer out.truncate(start)
    frames(ctx.as_ptr(), src, limit, out)
}
```

## 4. Building C sources and `charmi cc`

Packages with C sources declare a `[c]` table in `charmi.toml` (replacing `[build] c_sources`, `c_include`, `c_flags`; all in-repo manifests migrate when `[c]` lands):

```toml
[c]
sources = ["csrc/*.c"]
include = ["csrc/include"]
defines = ["SQLITE_THREADSAFE=1", "NDEBUG"]
flags = ["-std=c11", "-Wno-unused-parameter"]
cinterop = "csrc/lib.cinterop.toml"

[targets."aarch64-linux".c]
sources = ["csrc/arch/aarch64.c"]
defines = ["ARCH_ARM64=1"]
```

### In-process embedded clang against LLVM-libc

charmc already statically links `libclang*.a`, LLVM codegen, and `lld`.

1. **In-process compilation**: A thin C++ shim (`charmc/native/clang_cc_shim.cpp`, modeled on `charmc/native/lld_shim.cpp`) invokes clang's `CompilerInstance` / `EmitObjAction` in-process for the target triple — no shelling out to a host `cc`/`clang`.
2. **Headers and libc**: Always `-nostdinc -isystem <clang-resource>/include -isystem <llvm-libc>/include` (macOS: libSystem SDK + LLVM-libc overlay; wasm32: `llvm-libc-wasm/include`). Zero host libc leakage, zero external cross-toolchain needed.
3. **Incremental caching**: `buildcache`'s `obj` namespace caches compiled `.o` files keyed by `(source_sha256, flags, target, opt_level, clang_commit)` + SHA-256 of every transitively included header (`DependencyOutputOptions`).
4. **Companion generated shims**: Any `.c` (or future `.cc`) shim generated by charmc — for `static inline` C functions, Tier 2 macros, or C++ `extern "C"` bridges — flows through this exact same compile + cache + static-`lld` link pipeline.
5. **`charmi cc` (zig-cc-style drop-in)**: Exposing the embedded clang + LLVM-libc + embedded `lld` driver as `charmi cc [--target TRIPLE] ...` gives build scripts, vendored C deps (`tools/cdep_build.py`), and external projects a zero-dependency static C cross-compiler out of the box.

## 5. Callbacks, exports, and C header generation

### Exporting Charmi functions and generating `.h` headers

- `@export("sym_name") pub fn f(...)` exports C-ABI functions; C enum inputs must take the tag integer and convert via `TryFrom` (preventing invalid-discriminant UB).
- `charmi build --emit-header=out.h` emits a clean C11 header declaring every `@export` function and reachable `@repr(c)` struct/union/enum in the package so C callers get exact prototypes without hand-maintaining a `.h` file.

### Closures via context pointer (`std.ffi.trampoline`)

C callback APIs (`sqlite3_exec`, `qsort_r`, `SSL_CTX_set_verify`) take `(fn_ptr, void *ctx)`. `std.ffi` provides safe, zero-cost trampolines:

- **Panic / unwind safety**: Exported callbacks and trampolines are `nounwind` — an unrecoverable panic aborts at the C boundary and **never unwinds across C frames**.
- **Re-entrancy protection**: A synchronous trampoline `ffi.trampoline(&mut state, cb)` borrows `&mut state` for the duration of the C call. If a callback attempts to borrow `&mut db` while `db` is already mutably borrowed by the enclosing `db.exec(...)`, Charmi's borrow checker rejects the re-entrant `&mut` aliasing at compile time (`B0002`).
- **Retained callbacks**: `ffi.BoxedCallback(Sig).init(alloc, closure)` produces a **linear** handle holding `(fn_ptr, ctx, destroy_fn)`. Handing it to a C registration function consumes the handle (transferring ownership to C's destroy hook); forgetting to hand it off or free it is `L0001`.

## 6. Tooling, caching, and `charmc cimport --emit`

### Caching and lazy translation (shared between `build` and `lsp`)

- **Cache namespace**: `buildcache` gains a `cimport` namespace shared by `charmc build`, `charmc check`, `charmc test`, and `charmc lsp`.
- **Cache key**: `(TRANSLATOR_VERSION, clang_commit, target_triple, header_list, sidecar_sha256, [c]_defines_flags_includes)`.
- **Dependency validation**: Each entry stores the translated Charmi source, the `COrigin` location table (`symbol -> header_path:line:col`), and every transitively included header (from `clang_getInclusions`) with its SHA-256. Warm builds and LSP re-analyses hit cache in <2 ms without invoking libclang.
- **Lazy translation**: Headers are translated only when a module containing `@c_import` is actually loaded and referenced; unused declarations are dead-code eliminated by LLVM and `--gc-sections`.
- **Targets for LSP and `charmc doc`**: Both default to the host target triple (or the configured `--target` / workspace target in LSP settings) so hover sizes, integer types, and `#ifdef` branches match what `charmc build` compiles.

### Editor, formatter, docs, and diagnostics

- **LSP**:
  - **Autocomplete**: `c.` lists every imported C function, struct, union, open enum constant, Tier 1 macro fn, and linear handle with Charmi signatures and C docs.
  - **Hover**: hovering `c.LZ4_compressBound` shows the Charmi signature, original C spelling, doc comment, and `from lz4.h:158`. Hovering `@c_import("lz4.h")` shows resolved header paths, sidecar path, target, and declaration count.
  - **Go-to-definition**: jumping on `c.LZ4_compressBound` opens `lz4.h` at the exact `line:col` reported by libclang (`clang_getExpansionLocation`). Jumping on `"lz4.h"` inside `@c_import` opens the header file directly.
- **Formatter (`charmc fmt`)**: `@c_import(...)` uses standard builtin-call syntax — formatted idempotently with zero special grammar rules.
- **Inspecting generated bindings (`charmc cimport --emit`)**: `charmc cimport --emit HEADER [--target TRIPLE] [-o OUT.charmi]` prints the exact Charmi module `@c_import` synthesizes (sidecar wrappers, layout asserts, C origins). This doubles as a `translate-c` inspection tool **and** produces checked-in bootstrap bindings for `charmc`-imported std modules (Section 8).
- **Diagnostics**:
  - `F0101`: C header parse error — primary span at the exact `file:line:col` inside the `.h` file, secondary label at `@c_import(...)`, and `help` pointing to `[c]` in `charmi.toml` or the sidecar.
  - `F0107`: invalid `@c_import` usage (not a top-level `const`, type annotation present, missing header, or build flags like `define`/`include`/`flags` passed at the call site instead of `[c]`/sidecar) with exact span and `help`.
  - `F0202`: non-libc, non-vendored system library refused.

## 7. Soundness rules and rejection matrix

Every soundness hazard at the C boundary is enforced at compile time and requires a dedicated `tests/reject/` case:

| Hazard | Rule | Compile error / test |
|---|---|---|
| Open C enums | C enums map to open integer types + typed constants; never closed Charmi `enum`. | Exhaustive `match` without `_` rejected (`tests/reject/`). |
| `sqlite3_open_v2` error handle | `on_error = "keep"` returns a linear error carrying `?Db`; `on_error = "free"` closes it automatically. | Discarding kept `OpenError` without closing `db` is `L0001` (`tests/reject/`). |
| Moving a pinned handle (`z_stream`) | `kind = "pinned"` holds a linear view borrowing `&mut place`. | Moving, overwriting, or returning `place` while handle is live is `B0001`/`B0101` (`tests/reject/`). |
| Fiber migration before `errno` | `errno` must be read immediately after the C call with no yield point. | Yielding between C call and `errno` read is rejected (`tests/reject/`). |
| C varargs promotions & format strings | Narrow ints promote to `c_int`/`c_uint`, `f32` promotes to `f64`; `printf`-style format strings checked against argument types. | Unpromoted vararg or format-string / type mismatch rejected (`tests/reject/`). |
| Re-entrant `&mut` callback | Synchronous trampoline holds `&mut` borrow across the C call; callbacks are `nounwind` (abort on panic). | Re-borrowing `&mut db` inside `db.exec` callback is `B0002` (`tests/reject/`). |
| Retained callback leak | `BoxedCallback` is linear until handed to C's destroy hook or freed. | Dropping a `BoxedCallback` without registering/freeing is `L0001` (`tests/reject/`). |
| Divergent header parses | Build flags (`define`, `include`, `flags`) forbidden at `@c_import` call sites. | Call-site build flag is `F0107` (`tests/reject/`). |
| Opaque value construction / move | Incomplete C structs (`struct sqlite3;`) are pointer-only. | Constructing or taking size/value of opaque C type rejected (`tests/reject/`). |
| Host shared libraries & libc leakage | Static-only linking (`F0202`), `-nostdinc` on Linux (LLVM-libc only). | Non-vendored `@link` is `F0202` (`tests/reject/`). |

## 8. Comparison with other languages

| Capability | Charmi (`@c_import` + sidecar + `[c]`) | Zig (`@cImport` + `zig cc`) | Rust (`bindgen` + `cc`) | Swift (Clang importer) | Odin (`foreign`) | Nim (`importc`) |
|---|---|---|---|---|---|---|
| Header import in source | `const c = @c_import("h.h")`, sidecar-driven, cached | `@cImport` (moving to `translate-c` build steps) | `build.rs` + `OUT_DIR` + `include!` | Module map + API Notes | Manual or external bindgen | Pragma (C backend only) |
| Embedded C compiler & libc | Embedded clang + LLVM-libc + lld (`charmi cc`) | Embedded clang + musl/glibc/mingw | External `cc` + host libc | Clang + Apple SDK | External C compiler | External C compiler |
| C resource ownership | **Linear handles** (ptr-backed & in-place pinned; `on_error = keep/free`) | Raw nullable pointers (manual `defer`) | Hand-written `Drop` wrappers | ARC / `~Copyable` | Manual `defer` | Manual destructors |
| Pure getters & strings | Sidecar `safe = true` + auto `const char*` -> `[]u8` | Raw `[*c]const u8`, no `unsafe` | Rust 2024 `unsafe extern { safe fn }`, manual `CStr` | Automatic `String` bridging | Manual `cstring` | C string conversion |
| C enum safety | **Open integer enums** (non-exhaustive, no UB) | `c_int` / non-exhaustive enum | `c_int` or unsound `repr(C)` enum | `NS_ENUM` / `@unknown default` | `enum` | `enum` |
| Error mapping | Declarative `errno` (no-yield) / predicate -> `E!T` | Manual `if (rc < 0)` | Hand-written `Result` | `NSError**` / `swift_error` | Manual | Manual |
| Unsafe & auditability | Explicit `unsafe` + `// SAFETY:` + `charmc audit` + `@noescape` | None | Explicit `unsafe`, no built-in audit | Implicit | Implicit | Implicit |
| IDE jump to C header | Built-in LSP go-to-def to `.h:line` | Partial (zls generated file) | Generated `.rs` only | Full (SourceKit) | Manual | Manual |

**Where Charmi is nicer:** (1) Zero-cost linear C handles — both heap pointer handles (including `sqlite3_open_v2` error-path handles) and caller-owned in-place pinned handles (`z_stream`), (2) Swift API Notes-style sidecars keeping call sites to one line while guaranteeing one consistent parse per header, (3) single-binary embedded clang + LLVM-libc + lld (`charmi cc`) with zero host toolchain dependencies, (4) explicit `unsafe` + `charmc audit` + `@noescape`.

## 9. Migration plan, seed policy, and C++ later

### Dogfood order across vendored dependencies

1. **`lz4`** (`std/compress/lz4.charmi`) — leaf dep, not imported by `charmc`. Migrated in Unit 1 (Phase A) with `third_party/cinterop/lz4.toml`; deletes `std/lz4_raw.charmi` and `tools/lz4_raw_doc.txt`.
2. **`xxhash` / `zlib`** — exercises Tier 1 forwarding macros (`deflateInit` -> `deflateInit_`) and caller-owned in-place pinned handles (`z_stream`).
3. **`libjpeg-turbo`** (`pkg/image`) and **`wamr`** (`pkg/wasm`) — deletes `std/turbojpeg_raw.charmi` and `std/wamr_raw.charmi`.
4. **`sqlite`** (`std/sqlite3.charmi`, ~13k-line header) — validates cache speed, `sqlite3_open_v2` `on_error` handle semantics, `sqlite3_exec` re-entrancy-checked trampolines, and the hello-world bar (`sql.Db.open`, `sql.libversion()`).
5. **`blake2`** and **`aws-lc`** (imported by `charmc` itself via `std.crypto`) — **last**, using checked-in `charmc cimport --emit` output (below).

### Seed policy (plain statement)

`charmc.wasm` (the wasm32 bootstrap seed) does **not** link libclang (`--unresolved-symbols=ignore-all`). Modules that `charmc` itself imports during stage 0 (`std.awslc`, `std.blake2_raw`) therefore **cannot** run libclang inside `charmc.wasm`. They stay **checked-in bindings generated by `charmc cimport --emit`** from their headers and sidecars, with a `./x preflight` drift check verifying the committed file matches `charmc cimport --emit` byte-for-byte. Every other module (user code, `pkg/*`, leaf `std` modules like `std.compress.lz4` and `std.sqlite3`) uses live `@c_import(...)` directly.

### Delivery units

- **Unit 1 (Phase A)**: Core `@c_import(headers)` (headers-only at call site; build facts rejected with `F0107`); checked-in sidecar TOML (`third_party/cinterop/<dep>.toml`: `link`, `headers`, `noescape`, `safe`, `return_cstr`); functions, structs (with layout asserts), unions, **open integer enums**, typedefs, constants, simple object-like macros, and Tier 1 function-like macros (pure exprs safe by default + function-forwarding macros); shared `buildcache` `cimport` cache keyed by `TRANSLATOR_VERSION`, clang commit, target, sidecar, and `clang_getInclusions` header hashes; `F0101` pointing at `.h:line:col`; LSP hover, completion, and go-to-def into `.h` files; `std/compress/lz4.charmi` migrated off `std/lz4_raw.charmi`.
- **Unit 2**: Bitfields, flexible array members, `extern`/TLS globals, `_Alignas`, special C type policy (`_Atomic`, `__int128`, `long double`, `_Complex`), C default vararg promotions + `printf` format checking, `std.ffi.c` aliases, `charmc cimport --emit` (translate-c + bootstrap emitter), companion `.c` shim for `static inline` functions, `xxhash` dogfooding.
- **Unit 3** *(design gates G1–G4 first)*: Pointer-backed linear handles (`on_error = free | keep`), caller-owned in-place pinned handles (`z_stream`), `errno` (no-yield) and return-code error unions, `[*]T + len` slice pairing, `cstr_params`, `std.ffi.trampoline` (abort-on-panic, no re-entrant `&mut`, linear retained callbacks). Dogfood on `lz4`, `zlib`, `sqlite`, `wamr`, `libjpeg-turbo`.
- **Unit 4**: `[c]` table in `charmi.toml`, in-process embedded clang compilation (`clang_cc_shim.cpp`) against LLVM-libc for `[c] sources` and companion shims, `charmi cc` drop-in driver, `--emit-header` C header generation for `@export`.
- **Seed refresh + Unit 5 (Phase B)**: Refresh wasm seed on green trunk; switch `blake2` and `aws-lc` to `charmc cimport --emit` + preflight drift check; retire offline `./x deps bind`.

### C++ later

C++ interoperability (coordinator's C++ research) is intentionally out of scope for the units above, but this design preserves clean extension seams for C++ stage (a) — auto-generated `extern "C"` `.cc` shims fed through `@c_import`:

- **Companion shim compilation**: Unit 4's in-process clang pipeline compiles generated `.cc` shims against Charmi's existing static `libc++` / `libc++abi` / `libunwind` over LLVM-libc (`tools/libcxx_build.py`).
- **Linear & pinned handles as RAII destructors**: Both `kind = "ptr"` and `kind = "pinned"` handles never byte-move the underlying foreign object; C++ non-trivially-relocatable classes map directly onto pinned/boxed linear handles whose consuming `deinit`/`close` calls the generated `~T()` shim.
- **Exception boundary**: Unit 3's error-union return mapping extends to C++ shims that wrap throwing calls in `try { ... } catch (...)` and return a Charmi `!T` error union (C++ exceptions never unwind across Charmi frames).

## 10. Risks and mitigations

- **LLVM / Clang tip-of-tree API churn**: `[llvm]` tracks `main`. *Mitigation*: Header translation uses **libclang's stable C API** (`clang-c/Index.h`), already wrapped in `charmc/src/tools/bindgen/clang.charmi`; in-process C compilation isolates C++ API usage inside a tiny `charmc/native/clang_cc_shim.cpp`.
- **Compile-time cost on large headers**: Parsing `sqlite3.h` or `aws-lc` takes 150–500 ms uncached. *Mitigation*: Shared `cimport` cache in `buildcache` keyed by `TRANSLATOR_VERSION`, clang commit, target, sidecar hash, and `clang_getInclusions` header hashes; warm hits take <2 ms.
- **wasm32 target vs wasm32 bootstrap seed**:
  - Cross-compiling *to* `--target wasm32-wasi` from native `charmc` works natively (`-target wasm32-unknown-wasip1 -nostdinc -isystem <llvm-libc-wasm>/include`).
  - Running inside `charmc.wasm` (stage 0 bootstrap) has no libclang (`comptime if std.target.is_wasm32()` returns `F0101`); `charmc`-imported std modules use checked-in `charmc cimport --emit` output with preflight drift checks.
- **Host header leakage**: *Mitigation*: Linux static builds always pass `-nostdinc` plus only clang resource headers, LLVM-libc `include/`, and package/vendored includes — never `/usr/include`.
- **Soundness traps at the C boundary**: Each hazard in Section 7 is prevented structurally by the type system and gated by a dedicated `tests/reject/` test.
