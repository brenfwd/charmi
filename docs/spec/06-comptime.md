## 6. Comptime

Types are values of type `type`, and generics are functions with `comptime` parameters. The compiler contains an interpreter that evaluates comptime code over the typed IR before codegen.

### 6.1 Rules

- A `comptime` parameter must be known at compile time at every call site. Each distinct tuple of comptime arguments produces one monomorphized instance (memoized by value equality; types compare by identity).
- `comptime { ... }` blocks and `const` initializers at module level are evaluated at compile time.  A `return` inside a function's `comptime { }` block returns from the function, with the value computed at compile time.
- Any expression whose operands are all comptime-known **may** be folded; an expression in a comptime position **must** be comptime: a type, an array length, the count of `[x] ** N`, a `Range` bound, an attribute argument, a comptime argument. A run-time value there is `C0003` ("`n` is a run-time value; it is not known at compile time").
- `comptime if`, `comptime for` (also spelled `inline for`, the same loop; over a comptime slice, e.g. `T.fields`, C0003 over a run-time value) unroll at compile time; only the taken branch is type-checked; an untaken branch is still name-resolved, so an unknown or inaccessible name in it is an error, while what depends on types (member access and method names, a struct literal's field names, a `.Variant` shorthand) and a name that a macro call earlier in its block may declare (macro calls are not expanded there) are not checked there. Nothing in an untaken branch is evaluated or instantiated, and it adds no build input. Linearity still sees the code that remains: a linear value consumed only in an untaken branch (`comptime if false { t.redeem() }`) is still live after it (`L0001` if nothing else consumes it).
- `comptime match T { A => .., B | C => .., _ => .. }` picks an arm by type: `T` is a type, each arm names one or more types joined by `|` (any type expression: `[]u8`, `?u16`, `List(u8)`) or is `_`. The arms are tried in order, each meaning `comptime if T == A or T == B`, and only the first that holds (or `_`) is checked, exactly as a `comptime if` chain; an arm that needs a test other than equality goes under `_` (`_ => comptime if T.kind_of == .Struct { .. } else { .. }`). When no arm holds and there is no `_`, the match is `C0103` at `T`, naming the type. A `,` between an arm's types is `S0001` with the fix `|`.

  ```charmi
  fn wire_size(comptime T: type) usize {
      comptime match T {
          bool | u8 | i8 => 1,
          u16 | i16 => 2,
          []u8 => @compile_error("a byte string has no fixed size"),
          _ => T.size,
      }
  }
  ```
- **Comptime-only values and their methods.** A struct holding a comptime-only field (a `type`, `[]type`) is itself comptime-only: a run-time `let` of it is C0003, and a function taking or returning one is comptime-only, so its arguments must be known at compile time (C0003 otherwise); its methods take `comptime self: Self` and are called with method syntax wherever the receiver is comptime-known (`seen.has(T)`, also in run-time code: the call is evaluated at compile time). `std.meta.TypeSet` is the set of visited types of a generator walking nested types: `TypeSet.EMPTY`, `has(T)`, `with(T)` (a new set; the receiver is unchanged), `len()`, `is_empty()`, and `types: []type` to iterate:

  ```charmi
  import std.meta.TypeSet

  fn shape(comptime T: type, comptime seen: TypeSet) []u8 {
      comptime if seen.has(T) { "..." } else { fields(T, seen.with(T), 0) }
  }
  const SHAPE = shape(Tree, TypeSet.EMPTY)
  ```
- Functions that return `type` are type constructors. Calling `List(u8)` twice yields the same type (memoization).
- Comptime code may not perform I/O or call `extern` functions (`C0001`). Every `std.math.float` function — including the LLVM-libc-backed transcendentals and IEEE operations (`pow`, `exp`, `ln`, `sin`, `cos`, `atan2`, `fmod`, `remainder`, `ldexp`, `asinh`, `acosh`, `atanh`, `frexp`, and their `_f32` twins) — evaluates at compile time by default with no opt-in, producing results bit-identical to run time. It may create and consume linear values, but the result of an evaluation may not be linear (`C0001`). It allocates through an ordinary `Allocator`: at compile time `std.heap.page()` is the comptime heap, so code that takes an allocator (`List`, `std.compress`, `std.compress.zip`) runs unchanged; freed blocks are reused within the evaluation so looped allocations stay bounded, remaining memory is released when the evaluation ends, and what the result refers to becomes static data. `std.compress.{inflate,gzip,zlib}` decompress natively at compile time with results bit-identical to run time. A `dyn` view, an `Allocator` included, cannot be the result.
- `@in_comptime()` is a `bool`: `true` while the compiler evaluates the code at compile time, `false` in the program. A function whose program path calls an `extern` takes a pure path in comptime code: in `if @in_comptime() { a } else { b }` the interpreter reaches only `a`, so a call of an `extern` in `b` is no `C0001` (only a reached call is), and the program contains only `b` (no branch, no code for `a`, at every optimization level). Both branches are checked as ordinary code and must agree. It is `true` wherever the interpreter runs the code (a `const` initializer, a `comptime` block, a comptime argument, a function or generic instance called from those) and `false` in every function the program runs; only the plain condition `if @in_comptime()` drops a branch, while `not @in_comptime()` or `@in_comptime() and x` is the constant `false` that the optimizer folds. `comptime if @in_comptime()` is `C0009` (always true); write a plain `if`:

  ```charmi
  pub fn eq(a: []u8, b: []u8) bool {
      if a.len != b.len { return false }
      if @in_comptime() { loop_eq(a, b) } else { unsafe { CRYPTO_memcmp(a.ptr, b.ptr, a.len) == 0 } }
  }
  ```
- `@embed_file("path")` is the only way to bring file contents into a build. The compiler, not comptime code, reads the file, so C0001 still holds; the call is a comptime-known constant of type `&[N]u8` (N = file size, raw bytes, no NUL) usable at runtime and in comptime code, e.g. to parse a data table. The path must be a string literal, resolved relative to the calling file's directory and confined to its package (7.6: the directory holding `charmi.toml`, so a `data/` directory beside `src/` works; for a dependency's file the dependency's own directory, the checkout for a git one; the input file's directory outside a package); a missing, unreadable or escaping path is `C0201`.  An input a tool stages (a file that cannot be checked in) says how to make it: `@embed_file("staged/data.bin", missing = "run the staging script first")` shows the string as the `help` of a missing file's `C0201`.  `@embed_file(fetch = "name")` embeds a `[[build.fetch]]` input declared in `charmi.toml` from `$XDG_CACHE_HOME/charmi/fetch/<sha256>`.  There is no size cap: the file is streamed into memory once, and only past what charmi's text pool addresses (4 GiB in all) is `I0102`. Embedded files are build inputs: the compiler records them for dependency tracking and the build cache (8.7), and only their bytes affect the output, so builds stay deterministic (8.6).
- **JSON at compile time.** `json.parse_const(text)` parses JSON at compile time into a `json.Document` whose nodes and bytes live in read-only static data (`.rodata`), usable at run time without allocation or `deinit` (`DOC.deinit()` on a `const` is `L0106`) through the identical `Document` / `JsonRef` / `decode` / `write.stringify` / `DecodeError.explain` API. Invalid JSON at compile time is `C0005`, naming the line and column. `json.decode_const(T, text)` decodes directly into a constant `T` with no allocator (`bool`, integers, floats, `[]u8`, slices, `?T`, structs with `@json.field`, structs that hold themselves through a slice, tuples from arrays, `[]([]u8, V)` from an object's members in order (a map whose keys only the data knows), `void` from any object (a `{}` marker; a struct without fields is C0005, a capability token), and enums: `"Name"` / `{"Name": payload}` as `json.decode` reads them, or, with `@json.untagged` on the enum, the payload alone, read by the variant whose payload accepts the value's JSON kind (string, number, boolean, null, array, object); a payload-free variant of an untagged enum is the string of its name, tried first, and two payload variants that accept one JSON kind are C0005 at the enum). Both are plain functions (macros are not expanded in a `const` initializer):

  ```charmi
  const DATA: []u8 = @embed_file("blocks.json")   // bind first: indexing the embed directly copies it
  const DOC: json.Document = json.parse_const(DATA)
  const BLOCKS: []Block = json.decode_const([]Block, DATA)
  ```
- `@embed_dir("path", include = [..], exclude = [..], hidden = true)` embeds a directory tree the same way: the compiler lists and reads it while it checks the call, and the value is a comptime-known `std.embed.Dir` (a read-only file tree, usable at runtime and in comptime code, no allocator): its files sorted bytewise by their `/`-separated path, each an `Entry { path, bytes, size, hash }` whose `hash` is the sha256 of the bytes, computed by the compiler (an ETag for free; there are no modification times, so builds stay deterministic, 8.6). `get(path) ?[]u8`, `entry(path) ?Entry`, `contains(path)`, `entries()` (a run-time iterator), `at(i)`, `dir("sub")` (the files below `sub` as a `Dir` of their own) and `len()` are lookups in that constant, and `embed.file(SITE, "index.html")` is `get` for a literal path with a compile-time error (naming the closest path) when there is no such file; a path with `..`, a leading `/` or a `\` is `None`, never a panic. The path is a string literal, resolved and confined exactly as `@embed_file`'s (`C0201`, symbolic links followed only inside the package, and a link that leaves it or loops is `C0201`). Dot-files and dot-directories, `*~` and `#*#` backups and `Thumbs.db` are left out unless `hidden = true`; `include` and `exclude` take string-literal glob lists (`*`, `**`, `**/`, `?`, `{a,b}`, matched against the path below the directory, so `*.html` is the top level and `**/*.html` every level; an `include` pattern that matches no file is `C0201`). There is no size cap: only past what charmi's text pool addresses (4 GiB in all, embedded files and source text together) is `I0102`, naming the largest files. The tree's files and directories are build inputs like `@embed_file`'s. Nothing in it is specific to a kind of program: MIME types, compression and live reload from disk are the program's business or future work.
- `@embed_dir("../web/dist", build = "bun run build")` also says how the directory is made: a *build step* (7.6 "Build steps") runs the command, with `sh -c` in the directory's parent, before the compile checks the program, whenever its inputs changed or the directory is missing or empty. `inputs = [..]` (paths and globs below that parent; default: its files git tracks or would track; never the output, `node_modules` or `target/`) and `env = [..]` (variable names whose values the output depends on) are optional; all three are string literals (`C0201`). A failed command, a missing program and a missing or empty output are `K0206` at the call.
- Comptime evaluation has no step quota: it runs until it finishes, however many branches and calls it takes, so no compile fails by an instruction count. What stops a runaway evaluation is deterministic: its memory cap (128 MiB per top-level evaluation, the bound the test suite pins: the bytes of the live blocks of the evaluator's heap plus those of every local that holds an aggregate value, from its first write to the end of its scope; an element of a zero-sized type counts one byte), which is `C0002` with the comptime call stack (each call site's file and line). An evaluation still running after about 10 seconds prints a note on stderr naming where it runs and its comptime call stack, again every 30 seconds (information only, never an error); from then on Ctrl-C prints that stack before the compiler stops. A generator's `limit_steps` (7.6) is the only step limit. `@set_eval_quota` no longer exists (`N0001`, help: delete the line). Comptime calls nest at most 1,000 frames deep (`C0002`), which bounds the recursion of a function only called at compile time (5.5). An operation that would fail at run time fails the evaluation instead, at compile time: an overflow of plain arithmetic, a division by zero, an index out of range is `C0004` at the expression, with the values (`a + 100` overflows `u8`: 200 + 100).
- `@compile_error(msg)` fails compilation when evaluated: in comptime code (a `comptime` block, a constant's initializer, a comptime-only function) one in an untaken `??` fallback, `if` branch or `match` arm never fires, and a taken one reports `C0005` at its token. It has type `never`: the branch it ends needs no value and no use of a linear value. When it is in the standard library and user code reached it, the error is reported at the user's call that did (the innermost call outside std in the chain of instances, or the use of the member), with a note naming the library function and its line; `@compile_error_at(f, msg)` with a `T.fields` row or a type reports at that declaration instead (rule below).
- `@compile_warning(msg)` is warning `C0006` with `msg` when evaluated (a taken `comptime if` branch of a checked function or instance); it has type `void` and changes nothing in the program. When it is in the standard library, the warning is reported at the user's call that reached it (the innermost call outside std in the chain of instances), with a label where it was evaluated.
- **Reflection builtins.** `@field(x, name)` with a comptime `name` is the field of struct `x` so named, a place like `x.f` (`@field(s, "a") = 5`, `&@field(s, "a")`; an unknown name is `N0003`).  `@tag_of(&x)` is the variant number of enum `x` (T0001 without the `&`).  `@payload_of(&x, tag)`, with a comptime `tag` naming a variant with a payload (T0001 otherwise), is `Some` of a reference to that payload when `x` is that variant, else `None`.  `@comptime_alloc(T, n)` is a `*mut T` to `n` uninitialized `T`s of the evaluator's heap and `@comptime_slice(p, n)` the `[]T` over them; both exist only in comptime code (C0003 elsewhere), and the slice reaches run time as a constant.
- **Comptime strings.** `std.meta.text.concat(a, b)` and `std.meta.text.fmt(f, args)` build a `[]u8` at compile time, for generated messages and names, without `@comptime_alloc` or `unsafe`; `std.meta.text.name(T)` is `T`'s reflected name. A call is evaluated at compile time wherever it is written (its arguments must be comptime values, C0003 otherwise), and the result reaches run time as a constant string. `fmt`'s `args` is a tuple or one value; each `{}` shows the next value: a byte string as its bytes, an integer in decimal, a `bool`, a `type` by its name, a unit enum variant as `.Red`; `{{` / `}}` are braces. `{:spec}` shapes the value with run-time `fmt`'s integer and text specs, `[[fill]<|>|^][+][0][width]` and `x` `X` `o` `b` (`text.fmt("reg_{:02x}", n)`). Another value, a count that does not match, a lone brace or another spec (a precision, `name$`) is `C0101`, at the value it cannot show (the tuple element) or at the placeholder or brace it cannot read when the format is a plain string literal, else at the call. A builder may recurse through its own comptime loop (`shape(f.ty)` for each `f` in `T.fields`; next rule):

  ```charmi
  fn no_wire(comptime F: type, comptime path: []u8) []u8 {
      text.fmt("the field `{}` has type `{}`, which has no wire form", (path, F))
  }
  ```
- **Comptime type arguments from arguments.** A `comptime T: type` parameter may be left out of a call when a later run-time parameter's type is `T`, `&T`, `&mut T`, `[]T` / `[]mut T` or `*T` / `*mut T`: `T` is the type of that argument, read through the same shape (`&[N]T` gives `T` for `[]T`). A call leaves out all such parameters or none (`mem.swap(&mut a, &mut b)` or `mem.swap(i32, &mut a, &mut b)`). Several sources must agree, and an untyped literal (`1`, `2.0`, `null`) gives no type but follows a typed source (`larger(n, 3)`); otherwise T0004. An element of a tuple type in one of those shapes is a source too, and so is a comptime parameter's type (`fn first_key(comptime K: type, comptime V: type, entries: [](K, V))` called as `first_key(&[("a", 1)])`; a string literal's `&[N]u8` there gives `[]u8`).  So is a `T` in the parameter or result types of a `fn(..)` parameter given a function (`apply(3, dbl)` takes `T` from `dbl: fn(u32) u32`). A type constructor applied to `T` is a source too (`xs: &mut List(T)`, `p: &Pair(u8, T)`): `T` is that argument of the constructor call that made the argument's type, read through a forwarder whose whole body is another constructor's call with that parameter as an argument (`pub fn Deque(comptime T: type) type { seq.Deque(T) }`, the std re-exports). An interface-constrained `comptime S: Iface` is left out the same way when a later run-time parameter's type is `S` in one of those shapes without a constructor (`fn wait_readable(comptime S: Source, src: &S)` called as `wait_readable(&sock)`): such a parameter is a type, the inferred type must satisfy `Iface` (T0301 at the argument), and it counts toward the all-or-none rule with the `comptime T: type` parameters.
- **Comptime arguments that comptime code computes.** A comptime argument is normally evaluated when its call is checked, so it cannot be a value the enclosing comptime code computes (C0003 "`t` is not known when this call is checked"). The exception: in comptime code, a call of a free function whose signature is fixed (no parameter type and not the result type names a parameter, and the result is not an inferred error set `!T`), with every argument written, is made when the call runs. So is such a call of a function whose signature names some comptime parameters, when every argument the enclosing comptime code computes goes to a comptime parameter the signature does not name: the named ones are evaluated when the call is checked and fix the signature (`json.decode_const(Table, f.data)` in `for f in input.files`: the result type names `T`, given `Table`; `text`, named nowhere, is `f.data`). The checker types it from the signature; when it runs, its comptime arguments are frozen and pick the instance, made and checked then if new (one instance per argument tuple, as for a written call), and its run-time arguments (values of the comptime code too, such as its locals) are passed to it. A linear result is a new value the comptime code consumes (`defer var doc = json.parse_const(f.data)`); a linear run-time argument keeps the call eager. So a builder recurses through a comptime loop, and a run-time parameter may sit beside the computed one:

  ```charmi
  fn shape(comptime T: type) []u8 {
      comptime if T.kind_of == .Struct {
          comptime {
              var s: []u8 = text.concat(text.name(T), "{")
              for (i, f) in T.fields.enumerate() {
                  let sep = if i == 0 { "" } else { " " }
                  s = text.concat(s, text.concat(sep, shape(f.ty)))  // `f` is computed: made when it runs
              }
              text.concat(s, "}")
          }
      } else {
          text.name(T)
      }
  }
  ```

  A callee whose signature names a parameter that gets a computed argument (`fn same(comptime T: type, x: T) T` called as `same(t, v)` for a computed `t`) stays eager; there the builder recurses over the index (`fn each(comptime T: type, comptime i: usize) []u8 { comptime if i == T.fields.len { "" } else { text.concat(one(T.fields[i].ty), each(T, i + 1)) } }`).

### 6.2 Generic checking model

Generic function bodies are fully checked **after instantiation**, on concrete types. For `pub` generic functions, the compiler additionally performs a **linear pre-check**: the body is checked once with each `comptime T: type` parameter treated as an opaque linear type, unless the function begins with `comptime assert_free(T)` (a built-in, in scope everywhere with no import). Failure produces `L0006` at the definition, so library authors find linearity bugs before users do. A function with an interface-constrained type parameter (next paragraph) is pre-checked the same way whether or not it is `pub`.

During the pre-check, a `comptime if T.linear { @compile_error(...) }` branch is not an error: it marks that function as unavailable for linear `T`, and the pre-check skips the rest of its body for the linear case.

A parameter constrained by an interface (`comptime W: Writer`, 3.5) is checked in full at the definition: the body may use exactly the interface's members, so method calls on `W` are type-checked once, before any instantiation (`T0302` for anything else). An unconstrained `comptime T: type` keeps duck typing: during the pre-check, member access and method calls on `T` are only checked for linearity and are fully type-checked at each instantiation.

### 6.3 Example

Every container stores the allocator it was made with: `init(alloc)` keeps it in the read-only `pub alloc` field, and no other method takes one. `xs.init_like()` is an empty container of `xs`'s type on `xs.alloc`. The plain `push` exists only for disposable elements (`std.mem.disposable`, 4.8) and destroys an element it cannot store; `try_push` hands it back for every `T`. A list of linear elements that are not disposable is released in one call with `drain_into(f)` (passing each element to `f` and freeing the container) or through `drain()`, whose last step yields an `Empty` marker that `free_empty()` frees.

```
pub fn List(comptime T: type) type {
    return linear struct {          // owns heap memory, so always linear
        items: *mut T,
        len: usize,
        cap: usize,
        pub alloc: Allocator,       // stored at init; read-only outside std

        const Self = @This()
        pub const DISPOSABLE = mem.disposable(T)   // a list of disposable elements is disposable

        pub fn init(alloc: Allocator) Self { Self { items: null_ptr(T), len: 0, cap: 0, alloc: alloc } }

        pub fn try_push(self: &mut Self, x: T) (AllocError, T)!void {
            if self.len == self.cap {
                match self.grow() {                 // grows through self.alloc
                    Ok(_) => {},
                    Err(e) => return Err((e, x)),   // give x back: it may be linear
                }
            }
            unsafe { self.items.add(self.len).write(x) }
            self.len += 1                         // proven: len < cap <= isize.MAX
            Ok()
        }

        pub fn push(self: &mut Self, x: T) AllocError!void {
            comptime if not mem.disposable(T) {
                @compile_error("push() cannot destroy a T it fails to store; use try_push(), which hands it back")
            }
            match self.try_push(x) {
                Ok(_) => Ok(),
                Err((e, back)) => {
                    mem.dispose(T, back)          // destroyed by the callee, never dropped (4.8)
                    Err(e)
                },
            }
        }

        pub fn clear(self: &mut Self) void {
            comptime if not mem.disposable(T) {
                @compile_error("clear() would discard linear elements; pop() them or drain() the list")
            }
            while self.len > 0 {
                self.len -= 1
                mem.dispose(T, unsafe { self.items.add(self.len).read() })
            }
        }

        pub fn deinit(self: Self) void {
            comptime if not mem.disposable(T) {
                @compile_error("deinit() would discard linear elements; give the element type deinit(self: Self) void and DISPOSABLE = true, or drain() the list, then free_empty() the marker it ends with")
            }
            var i: usize = 0
            while i < self.len {
                mem.dispose(T, unsafe { self.items.add(i).read() })   // front to back
                i += 1
            }
            let Self { items, len: _, cap, alloc } = self
            alloc.free(items, cap)
        }
    }
}
```

### 6.4 Macros: tokens and AST as comptime values

Comptime functions can take and return code. There is no separate macro language: a macro is a comptime function whose parameters or return type are `Tokens` or `Ast(K)`.

**Types (comptime-only, free):**

- `Tokens`: a token tree. Each element is a `Token` (kind, text, span, hygiene context) or a `Group` (delimiter `{}`/`()`/`[]` + nested `Tokens`). Methods: `len`, iteration, `get(i)`, `slice`, `concat`, `push`, `parse(K) !Ast(K)`, `span`.
- `Ast(K)` where `K` is one of the comptime enum `AstKind { Expr, Stmt, Block, Item, Type, Pattern }`. Read via `node.kind_of`, `node.children`, typed accessors (`node.as_call() ?CallNode`, etc.). Build with constructors in `std.meta.ast` or by `quote`. `node.to_tokens() Tokens`.
- `quote { ... }`: a comptime expression producing `Tokens` from literal source. Inside, `$x` splices a comptime value (a `Tokens`, an `Ast`, an identifier, or a literal converted with `std.meta.lit`), and `$( ... )*` repeats over a comptime slice. `$$` is a literal `$`. A doc for emitted code is the attribute `@doc($d)` with `let d = meta.lit(text)`.

**Passing code in: brace arguments.** At a call site, an argument written as a bare `{ ... }` group is lexed as a **raw token tree**, not parsed. During semantic analysis the parameter type decides what it becomes:

| Parameter type | The `{ ... }` argument becomes |
| --- | --- |
| `comptime Tokens` | the token tree between the braces, unparsed |
| `comptime Ast(K)` | the tokens parsed as `K` (parse error reported at the argument's span, code `M0001`) |
| anything else | the tokens parsed as an ordinary block expression, exactly as if no macro feature existed |

So `f({ a + b })` with a normal parameter is still an ordinary block argument; only comptime `Tokens`/`Ast` parameters capture it raw. A trailing brace argument may also follow the closing paren: `html() { <div>...</div> }` is sugar for `html({ <div>...</div> })`.

**Variadic parameters.** A macro's last parameter may be written `comptime args: ..Ast(.Expr)` or `comptime args: ..Tokens`. It takes all of the remaining call arguments, zero or more, and in the body `args` is a comptime slice (`[]Ast(.Expr)` or `[]Tokens`) with one element per argument, in order. Each argument is passed as code, never evaluated by the call: an ordinary argument as the expression it is written as (so a run-time value is fine), and a bare `{ ... }` argument as that block expression. A tuple `(a, b)` is one argument. The macro repeats over them with `$( ... )*` and can forward them to another variadic macro: `let s = meta.lit(f)` then `quote { fmt($s, $( $args, )*) }` (a `[]u8` is a value, not code, so it is spliced as a literal). A trailing `,` in a call, as that repetition leaves, is accepted, also after the last fixed argument (`fmt("x",)`). The parameter must be the last one, comptime, of one of those two types, in a function returning `Tokens` or `Ast(K)`, and the call may not have a trailing brace argument (`M0006` otherwise).

**Method macros**. An associated function of a struct or enum whose first parameter is `comptime self: Ast(.Expr)` (or `comptime self: Tokens`) and which returns code is called as a method: `x.m(a, b)`, where the type of `x` (through references, as for any method) has `m`, expands `m` with the receiver `x` as `self` -- the code it is written as, so a local, a field path or a call -- then `a`, `b` by the rules above (a variadic tail takes plain expressions; a fixed `Ast` parameter a `{ .. }` argument). `T.m(x, a, b)` is the same macro called as a plain one. In a `quote`, `$self.f` is a path splice: call a method on the receiver as `($self).f(..)`, and when the macro uses it more than once and it may have effects, bind a reference to it once (`let w = &mut $self`; `let w = $self` would copy or move it). A method macro is how a type offers a call with a compile-time-checked format, `out.println("x = {}", x)` (Rust writes `writeln!(out, "x = {}", x)`; Zig `out.print("x = {}\n", .{x})`). A method macro declared in an interface applies to every type that satisfies it, with `self` borrowed (3.5 "Members"). The receiver's type may be inferred (`let d = g.get_mut()`) or a call chain (`g.get_mut().first_as(Row, { .. })`): the macro is chosen once the receiver is type-checked, and the brace arguments stay tokens until then. A single brace argument may drop the parentheses on the call's line, `db.exec { DELETE FROM t }` (`M0007` when `m` is no method macro). In an `if`, `while`, `match` or `for` head the group is the head's block unless the head goes on after its `}` on that line (`?`, `.`, a binary operator, `is`, `as`, `{`) and its block opens on that line: `if d.exec { DELETE FROM t WHERE id = $id }? == 0 { .. }` calls the macro, then runs the block.

**Brace matching and escaping (lexer rules):**

1. The lexer tracks a depth counter starting at 1 after the opening `{`. Each unescaped `{` increments, each unescaped `}` decrements; the group ends when depth returns to 0. Nested balanced pairs `{ { } }` therefore need no escaping.
2. Braces inside string literals, char literals, and comments are not counted, because the lexer tokenizes them normally first (a raw group is still a sequence of real tokens; it is just not parsed). Comments start at `//`, except that inside a group a `//` right after a non-space byte (`https://x.org`) is text, so a DSL's URLs do not hide the rest of the line.
3. An unbalanced literal brace is written `\{` or `\}`. These lex as ordinary `{`/`}` punctuation tokens marked `escaped: true`, and do not change the depth. The macro sees them as plain brace tokens (it can check `tok.escaped`).
4. `\\` inside a raw group is a literal backslash token. A backslash before anything else is an ordinary token.
5. Unterminated group: error `M0002` pointing at the opening brace, with a note at end of file.
6. Tokens that are not valid Charmi tokens (e.g. `<div>` is fine, but a stray `@#` is not) are lexed as `Token.Punct` single characters so DSLs can use them. An unterminated string or char (`Don't`, a lone `"`) is one `Punct` token of one byte (two for `b'`) plus an `S0003` that is kept like the other errors in a group: it is reported only when the group is read as code, so a DSL's apostrophes and quotes never end or break the group.

**Two kinds of brace group.**  Each is one token.  A *raw group* is lexed with rules 1 to 6: a call argument that
starts with `{`, and the braces directly after a call's `)` that are no struct literal.  A *code group* is ordinary
tokens with braces matched, `\{` and `\}` as text: the body of `quote`, the braces after a name or a method path that
are no struct literal (2, "Braces after an operand"), and a method macro's braces in a head.  In a code group the
lexer's errors are reported at once (S0003, S0005, S0006), a `//` is always a comment, and the file ending inside it is
S0002 at its `{`; in a raw group they are kept until the group is read as code, and the file ending inside it is M0002.
In a `quote` body `(` and `[` must balance too (S0002 at the opener, S0001 at a stray closer).

Observed (`tok` takes `Tokens`, `d.m` is a method macro, `P` is a struct):

| Input | Result |
| --- | --- |
| `if d.m { x } == 0 { .. }`, `while d.m { x }? == 0 { .. }` | the macro call, then the body |
| `if tok() { x } == 0 { .. }`, `if tok { x } == 0 { .. }` | `{ x }` is the body (S0001 at what follows) |
| `if match s.kind { .. } { .. }` | read as the macro call `s.kind { .. }` (S0001): write `match (s.kind) { .. }` |
| `tok { a: 1 b: 2 }`, `d.m { a: 1 + }`, `P { 1 }`, `tok { color: red; }`, `tok() { a b c }` | no syntax error: a brace group |
| `P { a: 1 + }`, `P { a: 1; }`, `P { a: 1 b: 2 }` | S0001 at the bad token, once `P` is known to be no macro |
| `tok { é }` | S0006 at once: a code group |
| `tok { a: 1, 'x }` | S0003 at once: a code group |
| `tok { see https://x.org/{id} \} done }` | the `//` is a comment: S0002 at the `{` |

**Getting code out: splicing.** A call to a comptime function returning `Tokens` or `Ast(K)` in a position that expects code is expanded in place:

- In expression position, the result is parsed as `Expr`; in statement position as `Stmt`(s); at module level as `Item`(s); in type position as `Type`.
- A position expects code unless its expected type is `Tokens` or `Ast(K)`, or it is compile-time code (a constant's initializer, a `comptime` region) with no expected type and the call passes no brace argument. There the call's value is the code itself: `const X = must(quote { x })`, `build().to_text()`. A brace call (`rec({ 1 })`, `m { .. }`) is a macro use and is expanded in compile-time code too.
- Expanded code is then name-resolved, type-checked, linearity-checked, and no-panic-checked like handwritten code. Macros cannot bypass any safety rule; `unsafe` in expanded code is attributed to the macro definition for audit (`charmi audit` lists it at the call and counts it for the package that defines the macro; 7.1).
- A diagnostic in expanded code is reported at the caller's own tokens where they came from the call; code the macro made is reported at the outermost call, with a label at the macro's token that made it and the note "in this expansion of `m`".
- A macro whose parameters are all code (`Tokens`, `Ast(K)`) has its body checked once where it is written, whether or not anything calls it.
- At module level, macro calls are expanded before constants, signatures and bodies are checked. Their code cannot contain an `import` (`I0002`: imports are resolved before macros run, so the caller writes it), and a module-level call of a function that is not a macro is `S0101`.
- Expansion is recursive with a depth limit of 128 nested expansions (`M0003`).

**Hygiene:** identifiers created by `quote` carry the macro definition's hygiene context, so they cannot capture or be captured by caller variables. Identifiers that came in through the argument keep the caller's context. `std.meta.ident("name")` creates an unhygienic identifier when capture is intended; `std.meta.gensym("tmp")` makes a fresh one. A free name in code a `quote` made resolves in the macro's module, not the caller's (a caller's `twice` does not replace the macro module's `twice`), and expanded code has the rights of code written at the call: a name it uses that is not visible there is `N0101` at the call, labelled at the `quote` token.

**Errors from macros:** `@compile_error_at(at, msg)` reports at a token's or node's span so users see errors in their own code; an optional third argument, `@compile_error_at(at, msg, help)`, is the error's `help` line. `at` may also be a `T.fields` row (the field's declaration) or a type (its declaration), so comptime library code that rejects a user's field reports at that field: `for f in T.fields { if bad(f.ty) { @compile_error_at(f, "`" ++ T.name ++ "." ++ f.name ++ "` cannot be encoded") } }`; a `T.variants` row reports at the variant; a reference to an element of a comptime slice built from an array literal reports at the element that wrote it, so a check over a comptime table points at the bad entry: `comptime { if xs[i] == xs[j] { @compile_error_at(&xs[i], "given twice") } }` (where no literal wrote the element, at the place `@caller_span()` names). `@caller_span()` (comptime code only; C0003 elsewhere) is the `Span` of the call that reached the function being checked -- in the standard library, the user's innermost call into it -- so a plain function or type constructor whose comptime arguments are wrong reports at its caller: `comptime if i >= 4 { comptime @compile_error_at(@caller_span(), "only 4 slots") }`. The error carries a label at the `@compile_error_at` call.

**Errors in library instances:** a borrow or linearity error found in an instance of standard-library code is reported at the user's code that made the instance (the call, or the `Map(K, V)`-like type it constructed), with the library's line as a secondary label; a recursion (P0201) inside the standard library that a user's `dyn I(&mut x)` closes is reported once at that conversion, with a note naming the method the view may reach. Instance notes show a long struct or tuple comptime argument as `Dir { .. }` / `(..)`.

```
import std.meta

// Tokens in, tokens out: a tiny assertion-free check that returns an error
pub fn ensure(comptime cond: Ast(.Expr), comptime err: Ast(.Expr)) Tokens {
    return quote { if not ($cond) { return Err($err) } }
}

// Usage (statement position, inside a fn returning !T):
ensure({ len <= 4096 }, { error.TooLong })

// Raw tokens for a DSL; nested braces and an escaped brace
pub fn packet(comptime body: Tokens) Tokens {
    var fields = parse_fields(body)    // a comptime helper written in Charmi (not part of std)
    return quote {
        struct {
            $( $fields.name : $fields.ty, )*
            pub fn label() []u8 { "$$\{packet\}" }
        }
    }
}

const Handshake = packet {
    protocol: VarInt,
    address: String { max: 255 },     // nested pair: no escaping needed
    port: u16,
    note: Doc { \} is a lone brace },   // escaped, does not end the group
}
```

**Implementation notes:** the lexer makes a raw group only for a brace group in argument position (after `(` or `,` in a call, or directly after a call's `)`) and a code group only where the paragraph above says; everywhere else braces are parsed normally. The parser stores either as one `RawGroup` node of one token, which says how it was lexed; the checker converts them per the table above once the callee's signature is known. The comptime interpreter needs `Tokens`, `Ast`, and `quote` as built-in value kinds.

