# Magic plan: where Charmi is still not MAGICAL, and what to do about it

Date: 2026-11-22.  Status: proposal, design only.  Nothing here is scheduled until the user says so.

The bar is the one in `charmi-language-feature` (std.wire is the reference): **M**inimal ceremony, **A**ccurate
errors with the fix as `help`, **G**enerated boilerplate, **I**nescapable safety, **C**omposable from hobby to
Google scale, **A**utocompleted, **L**ean output.

How this was written: the plans below were read first so nothing is proposed twice; then friction was counted in
`examples/`, `docs/by-example/`, `std/` and the agentio port (`~/projects/agentio`, 9,200 lines of Charmi, 13 repro
files in `charmi-gaps/`, about 21 `TODO(charmi-gap)` lines).  Counts are `grep` hits and so are upper bounds.  Every
"after" is a **sketch of proposed syntax**, not code that compiles today; five claims about today's behaviour were
checked with `./x try check` against `build/dev/charmc` (which was older than `charmc/src` at the time) and are
marked *(probed)*.

## 0. What is already planned (not proposed again here)

| Plan | Covers | State |
|---|---|---|
| `docs/proposals/w23-sprint.md` | `charmi fix`, `rename`, `move`, `@deprecated(fix:)`, `[migrations]`, `charmi upgrade`; std naming table; error-code renumbering and `charmi explain`; build and gate speed; modernizing charmc (`.as_slice()`, `defer let`, loops); history rewrite | approved; waves 0 and 1 running; **feature work frozen until the public cut** |
| `docs/proposals/app-packager.md` (branch `app-packager-spec`) | `charmi package`, `@cli.app` (flags + env + config file from one struct), man pages, completions, service units, deb/rpm/brew/OCI, signing | approved; first lanes started |
| `docs/proposals/std-http.md` | `http.serve` and `serve_with`, comptime route tuples, SSE, `http.fetch`, `http_status()` on errors; rung 5 (server TLS, per-core schedulers, middleware, HTTP/2, pooling) | rungs 1 to 4 done, rung 5 planned |
| `docs/proposals/w22-magic-audit.md` | ten ceremony patterns; 2, 3, 4, 6 done or landing; **1, 5, 7, 8, 9, 10 still "needs lane"** | partly landed |
| `docs/proposals/w22-ideas.md` | simulation, compat locks, sealed binaries, fault sweep, free laws, mutation testing, contracts, `std.durable` | decisions pending |
| `docs/backlog.md` | `@compile_error` at the user's span (#6), method macros (#12), closure captures (#15), `@annotation` typos (#20), `std.cli` rest / optional subcommand / repeated options (#39 to #41) | open, unowned |
| the language and `charmi` command checklists | `is`, `let`-`else`, `@from` lifting, `==` on enums, `defer <call>`, std.cli, std.pipe; the `charmi` command (new, run, test, bench, fuzz, watch, doc, add, workspaces, cache) | done |

So the language's small sugar and the build tool are largely there.  What remains is one level up: **the data a
program owns, the frame every program repeats, the tests, and the std pieces a real app reached for and did not
find.**

## 1. Opportunities, ranked by user impact over cost

Sizes: S one lane, M 2 to 4 lanes, L 5 to 8, XL more.  "Seed" means charmc or std will use the feature, so it lands
in two phases (`charmi-seed`).

| # | Opportunity | Size | Seed |
|---|---|---|---|
| 1 | Owned data structs: derived `deinit`, and struct literals that clean up after a failed field | M | yes |
| 2 | The agentio gap burn-down, as one-liners in std | M (8 S lanes) | no |
| 3 | The program frame: `main(env: &Env)`, and a `!void` body that ends without `Ok()` | S | yes |
| 4 | Tests that read like the claim: `expect a == b`, fixtures by type, snapshots, tables, coverage | M | no |
| 5 | Structural `==`, hash and copy for structs | M | yes |
| 6 | JSON at the wire bar: `omit_none`, a literal form, one-call encode, loud private fields | M | no |
| 7 | A std prelude, and missing imports as an automatic fix | S | yes |
| 8 | Typed HTTP handlers: the signature is the contract | L | no |
| 9 | Structured concurrency: a scope that joins | M | no |
| 10 | Error boundaries: `@from` for several sources and inferred sets, `else \|e\|` | M | yes |
| 11 | `std.db`: typed queries and rows by reflection | L | no |
| 12 | Scripts and tools: shebang, inline dependencies, `charmi x`, `charmi install` | M | no |
| 13 | `charmi expand` and generated members in the language server | M | no |

### 1. Owned data structs (M)

The largest single cost in real code.  agentio: 487 `.deinit()`, 397 `defer`, 49 `errdefer`, 55
`json.derive.drop(?String, ..)`.  Repository: about 1,058 bare release statements in 148 files; `examples/minecraft`'s
`Player.deinit` destructures 28 fields to release 3 (`examples/minecraft/src/mc/game/tick.charmi:167`).

Before (`~/projects/agentio/src/store/inbox.charmi:112`; 27 lines; `Answer` beside it is longer):

```charmi
pub const Message = struct {
    pub thread: String,
    @json.field(name = "from") pub sender: String,
    pub text: String,
    pub at: String,

    pub const DISPOSABLE: bool = true

    pub fn new(alloc: Allocator, thread: Str, sender: Str, text: Str, at: Str) AllocError!Message {
        let t = String.from(alloc, thread)?
        errdefer t.deinit()
        let s = String.from(alloc, sender)?
        errdefer s.deinit()
        let x = String.from(alloc, text)?
        errdefer x.deinit()
        let a = String.from(alloc, at)?
        Ok(Message { thread: t, sender: s, text: x, at: a })
    }

    pub fn deinit(self: Self) void {
        let Message { thread, sender, text, at } = self
        thread.deinit()
        sender.deinit()
        text.deinit()
        at.deinit()
    }
}
```

After:

```charmi
pub const Message = struct {
    pub thread: String,
    @json.field(name = "from") pub sender: String,
    pub text: String,
    pub at: String,
}

// at the one call site that needs it:
let m = Message { thread: thread.dup(alloc)?, sender: sender.dup(alloc)?, text: text.dup(alloc)?, at: at.dup(alloc)? }
```

Two rules:

- **Derived `deinit`.**  A struct (or enum) with no `deinit` of its own, whose linear fields are all disposable
  (`std.mem.disposable`, `std/mem.charmi:368`), gets `deinit(self: Self) void` and `DISPOSABLE = true` generated:
  fields released in reverse declaration order.  The value is still linear and must still be released; only the
  body is written by the compiler.  A hand-written `deinit` wins.  A field that is linear but not disposable (a
  `File`, whose `close` can fail) keeps today's rule, and the error names that field.
- **Literals that clean up.**  Today `M { a: String.from(alloc, "x")?, b: String.from(alloc, "y")? }` is rejected
  with L0001 "linear temporary ... is not consumed on this path" *(probed)*; it is the gap
  `charmi-gaps/literal_fallible_linear_fields.charmi`.  New rule: when a later field's `?` leaves, the fields
  already built are disposed, in reverse order.  This is what the `errdefer` chain spells by hand.

What makes it magical: G (the destructor and the error path are generated), I (linearity is unchanged; a struct
with a `File` in it still refuses), M (a data type is its fields).  Rust derives drop glue and runs it implicitly;
Swift has ARC; Zig writes every `deinit` by hand.  Charmi keeps the release visible at the use (`defer`) and
removes only the part with no decisions in it.

Fits: w22 magic audit item 1 (the `defer` half) and backlog #19 (`build(P, ..)` partial cleanup) are the same
problem from the other side; this closes #19.  Ships a `charmi fix` rule that deletes a hand-written `deinit` equal
to the derived one (typed, verified per site, w23 section 8).

Risks: release order now follows declaration order, so reordering fields changes behaviour (state it in the spec;
only observable through side effects in `deinit`).  A derived `deinit` on a type that wanted to stay
non-disposable: opt out with `@linear(manual)`.  Lowering the literal's cleanup touches the linearity checker and
`lower`.

### 2. The agentio gap burn-down (M: eight S lanes)

A showcase app is the best ergonomics review there is, and its findings are small.  Each is a missing std
one-liner, with a repro file already written:

| Gap (`~/projects/agentio/charmi-gaps/`) | What the app wrote instead | Proposed |
|---|---|---|
| `read_to_end_inferred_error` | a hand read loop, `src/store/files.charmi:70` | `fs.read(path, alloc)` returning the bytes, with a nameable error |
| `json_omit_none`, `json_stringify_subtree`, `json_private_fields_silent` | a whole module, `src/store/sparse.charmi` | item 6 |
| `float_to_int` | a 25-line decimal parser, `src/main.charmi:636` | `f64.to_int(T)` returning `?T`, and `Duration.parse("1.5s")` |
| `current_dir`, `current_exe`, home directory | a PATH walk, `src/cli/service.charmi:98`; `src/store/home.charmi:77` | `env.current_dir()`, `env.current_exe()`, `env.home_dir()` |
| `base64url_nopad` | strip and re-pad, `src/push/b64u.charmi` | `base64.URL_NO_PAD` |
| `cli_optional_value` | `wait --next NAME` always needs NAME | `@cli.arg(optional_value)`; with backlog #39 to #41 as one std.cli lane |
| `manual_clock_wall` (a bug) | a workaround, `src/store/home.charmi:30` | fix now, with a regression test |
| `void_tail_handler_llvm_ir` (a charmc bug) | a trailing `Ok()`, `src/server/app.charmi:102` | fix now; item 3 removes the cause |
| `linear_closure_generic_precheck` | `comptime assert_free(S)`, `src/http/server.charmi:780` | verify against the precheck-coverage lanes landed today; fix what remains |
| no civil time | hand RFC 3339, `src/store/stamp.charmi` | `time.Instant.format_rfc3339()`, `time.Civil` |

Before (`docs/by-example/29-files.charmi:21`), reading a file is three steps:

```charmi
defer var text = String.init(env.allocator())
let n = fs.read_to_string("notes.txt", &mut text)?
for line in text.lines() { out.println("> {}", line)? }
```

After:

```charmi
defer let text = fs.read_string("notes.txt", env.allocator())?
for line in text.lines() { out.println("> {}", line)? }
```

What makes it magical: M.  Bun's pitch is exactly this list (`Bun.file(p).text()`, `Bun.serve`, `Bun.env`): the
common task is one call on something you already hold.  Charmi already has the better half, capabilities from
`Env`; it lacks the one-call forms.  Deliverable beside the lanes: a **one-liner table** in the docs (read a file,
fetch a URL, parse JSON into a struct, run a command, format a time, parse a duration), each row a tested
`docs/by-example` snippet, so a missing one-liner is a visible hole.

Fits: the two bugs are not feature work and go now, under "bugs are fixed immediately".  The rest follows the w23
naming table (`std-api-*` lanes) so new names are born conforming.  Risk: low; API growth without a table gets
inconsistent, hence the table.

### 3. The program frame (S)

Every program and many tests open and close the same way: `defer env.finish()` is in essentially every `main`
(about 228 `pub fn main` sites), and `Ok()` closes every `!void` body.

Before (`docs/by-example/01-hello-world.charmi`, `~/projects/agentio/src/server/app.charmi:102`):

```charmi
pub fn main(env: Env) !void {
    defer env.finish()
    env.stdout().println("Hello, {}!", "world")
}

fn page(req: &http.Request, res: &mut http.Response) !void {
    res.file(req, WEB.entry("index.html"))
    Ok()
}
```

After:

```charmi
pub fn main(env: &Env) !void {
    env.stdout().println("Hello, {}!", "world")?
}

fn page(req: &http.Request, res: &mut http.Response) !void {
    res.file(req, WEB.entry("index.html"))
}
```

- **`main(env: &Env)`** (and `test "..." (env: &Env)`): the runtime owns the `Env` and finishes it after `main`
  returns.  No special linearity rule: a borrow is not consumed.  `main(env: Env)` stays for a program that hands
  the `Env` on.  Today leaving out `finish` is L0001 *(probed)*; its help gains "or take `env: &Env`".
- **A `!void` body may end in a statement.**  Today that is T0001 "expected `main.Error!void`, found `void`", with a
  help that says to add `Ok()` *(probed)*.  The compiler knows the only possible answer; Zig and Swift do not ask
  for it either.  Rust does, and it is a well-known papercut there.  `Ok()` remains valid; a `fmt` rule with an
  autofix removes it.

What makes it magical: M, and it removes the charmc bug of item 2 at the root.  Fits: w22 magic audit item 6 fixed
`errdefer env.finish()` to `defer`; this removes the line.  Risks: the tail rule must not apply to `!T` for any
other `T`, and must not hide a dropped `Result` (a body ending in an unused `E!void` call is still an error, with
the help "add `?`").  Seed: yes if charmc adopts it; the codemod is one `charmi fix` rule on a quiet train.

### 4. Tests that read like the claim (M)

774 `test` blocks; every assertion line ends in `)?`, and `expect_eq` sometimes needs the type.

Before (`~/projects/agentio/src/push/ece.charmi:201`):

```charmi
test "fresh messages differ and have the header layout" (env: Env) {
    defer env.finish()
    let alloc = env.allocator()
    let keys = ClientKeys { p256dh: *PY_UA_PUBLIC, auth: *PY_AUTH }
    let a = encrypt(alloc, env.random(), &keys, "hi")?
    defer a.deinit()
    let b = encrypt(alloc, env.random(), &keys, "hi")?
    defer b.deinit()
    testing.expect_eq(usize, HEADER_LEN + 2 + 1 + TAG_LEN, a.len())?
    testing.expect(a.as_slice() != b.as_slice())?
}
```

After:

```charmi
test "fresh messages differ and have the header layout" (alloc: Allocator, rng: Random) {
    let keys = ClientKeys { p256dh: *PY_UA_PUBLIC, auth: *PY_AUTH }
    defer let a = encrypt(alloc, rng, &keys, "hi")?
    defer let b = encrypt(alloc, rng, &keys, "hi")?
    expect a.len() == HEADER_LEN + 2 + 1 + TAG_LEN
    expect a != b
}
```

- **`expect EXPR`**, valid in `test` blocks and doc examples: on failure it prints the expression and the value of
  each operand (`a.len()` was 23, the right side 24), at the token.  It is Swift Testing's `#expect` and
  power-assert; Rust's `assert_eq!` and Zig's `expectEqual` both make the user pick the comparison function.
  Built on the existing macros, so no new evaluation rule.  `testing.expect_eq` stays as the function form.
- **Fixtures by parameter type.**  `(alloc: Allocator)` and `(env: Env)` exist.  Add `Random` (seeded, the seed
  printed on failure), `TempDir` (removed afterwards), `ManualClock` (wall and monotonic; this is the
  `manual_clock_wall` gap) and `&Env`.  A user type joins by declaring `pub fn test_fixture(t: &mut testing.Context)
  !Self`: the same seam scales to a database or a server under test.
- **Tables**: `test "digit accepts {}" for (c, want) in [(b'0', 0), (b'9', 9)] { expect digit(c)? == want }`, one
  reported case per row.
- **Snapshots**: `expect_snapshot(render(page))` beside the test, `charmi test --update` rewrites them (insta,
  Jest and Bun).  **Coverage**: `charmi test --coverage` (Go, Deno and Bun ship it in the box; charmc links LLVM,
  which has the instrumentation).

What makes it magical: M, A.  Fits: w22 ideas 1, 4 and 6 (simulation, fault sweep, free laws) are test *modes*;
this is the test *surface* they all print through, so it goes first.  Risks: `expect` as a statement keyword is a
new reserved word in test scope only; snapshots need a no-wall-clock, no-path discipline in output.

### 5. Structural `==`, hash and copy for structs (M)

`a == b` on two plain structs is T0006 "`==` does not compare structs", help "give the struct a `fn eql`" *(probed)*.
Hand-written `eq` bodies exist in `std/net.charmi:80`, `:157`, `:240`, `std/str.charmi:327`, `charmc/src/ast.charmi:60`
and the language server even has a quick fix that writes the stub (`charmc/src/lsp/actions.charmi:3913`): a quick
fix that generates boilerplate is a sign the compiler should have.

Before (the help's advice): `if a.x == b.x and a.y == b.y { .. }`, or six lines of `eql`.
After: `if a == b { .. }`; `Map(Point, V)` and `Set(Point)` work with no `hash` function; `p.dup(alloc)?` copies a
struct of disposable fields.

Rule: `==` is defined for a struct or payload enum when it is defined for every field (the enum `==` work already did
enums, `?T` and slices; this is its last step).  A type opts out or customizes with its own `eql`.  Hashing and
`dup` are derived the same way, by reflection in std (`std.meta`), not in the compiler.

Compared: Kotlin `data class` and Swift's synthesized `Equatable`/`Hashable` are the bar; Rust needs
`#[derive(PartialEq, Eq, Hash, Clone)]` on every type; Zig has `std.meta.eql`, a function call.  Fits item 1 (one
"data struct" story: fields in, `deinit`, `==`, hash, `dup` out) and item 4 (`expect a == b`).  Risks: floats (`==`
is not an equivalence: derive `==` but refuse derived hashing with an f64 field, with a help); pointer fields
compare by address, said in the diagnostic.

### 6. JSON at the wire bar (M)

std.wire's lesson has not reached `std.json` use.  agentio hand-writes JSON in six files (`w.key(` /
`begin_object`: 52 in `src/server/mcp.charmi`, 28 in `src/server/state.charmi`) and carries a module,
`src/store/sparse.charmi`, only to leave out `None` fields.

Before (`~/projects/agentio/src/server/mcp.charmi:180`):

```charmi
w.key("result")?
w.begin_object()?
w.key("content")?
w.begin_array()?
w.begin_object()?
w.key("type")?
w.string("text")?
w.key("text")?
w.string(text.as_slice())?
w.end_object()?
w.end_array()?
w.key("isError")?
w.bool_value(failed)?
w.end_object()?
```

After:

```charmi
w.value(json.obj!({ result: { content: [{ type: "text", text: text }], isError: failed } }))?
```

- `json.obj!` is a comptime macro: keys checked, values any encodable expression, no allocation, the same writer
  calls generated.  (Elixir's `~s` and Kotlin's `buildJsonObject` are weaker: neither is checked or free.)
- A protocol value as in wire: `const API = json.Protocol { omit_none: true, rename: .CamelCase }`, overridden per
  field with `@json.field(omit_none)`.  Closes `json_omit_none` and deletes `sparse.charmi`.
- `json.to_string(&x, alloc)?` and `json.from_str(T, alloc, text)?`: `docs/by-example/32-json.charmi:47` takes five
  lines to get bytes out of a struct.
- A struct with a non-`pub` field is a compile error at the field with the two fixes as help (`pub`, or
  `@json.field(skip)`), not silence (`json_private_fields_silent`).

Fits: backlog #27 (std.wire / json renames) and the naming table.  Risks: macro diagnostics must land at the
user's token, which needs backlog #6 (section 2 below).

### 7. A std prelude, and imports as a fix (S)

10,104 `import` lines in the tree; `std.collections.List` is imported by 363 files, `std.testing` by 256,
`std.io` by 190, `std.mem.Allocator` by 105.  `~/projects/agentio/src/store/files.charmi` opens with 15 imports.

Before: `import std.collections.List`, `import std.mem.Allocator`, `import std.mem.AllocError`,
`import std.str.String`, `import std.io.IoError`, `import std.testing`, then the file.
After: none of those lines.

- **Prelude**: `List`, `Map`, `Set`, `String`, `Str`, `Allocator`, `AllocError`, `IoError`, and `testing` inside
  tests.  A fixed, short, documented list (Rust's prelude and Kotlin's default imports; Go and Zig have none and
  pay for it in every file).  A local declaration shadows a prelude name with no warning.
- **`charmi fix --imports`** and the editor's on-save action: N0001 already knows the answer ("add `import
  std.collections.List`" *(probed)*), so applying it is the autofix the lint rule says every diagnostic with one
  answer should have; unused imports are removed by the same pass.

Risks: a prelude is forever, so it is small and decided once by the user (question 3).  Seed: phase B is one
`charmi fix` rule deleting the now-redundant lines, on a quiet train.

### 8. Typed HTTP handlers (L)

std.http's routing is already good (`http.get("/api/state", api_state)`, comptime tuples).  The handler body is
where the ceremony is: check, parse, map errors, serialize.

Before (`~/projects/agentio/src/server/app.charmi:90` and `:112`):

```charmi
fn status_of(e: StoreError) http.HttpError {
    match e {
        StoreError.NotFound => http.HttpError.NotFound,
        StoreError.Empty | StoreError.BadName | StoreError.BadStage | StoreError.BadText => http.HttpError.BadRequest,
        _ => http.HttpError.Internal,
    }
}
fn internal_alloc(_: AllocError) http.HttpError { http.HttpError.Internal }

fn api_state(app: &App, req: &http.Request, res: &mut http.Response) http.HttpError!void {
    app.check(req)?
    let now = app.store.now().map_err(internal_alloc)?
    defer now.deinit()
    let body = state.render(app.store, Some(now.as_bytes())).map_err(status_of)?
    defer body.deinit()
    res.header("Cache-Control", "no-store").bytes("application/json", body.as_slice())
    Ok()
}
```

After:

```charmi
pub const StoreError = enum {
    @http.status(404) NotFound,
    @http.status(400) Empty, @http.status(400) BadName, @http.status(400) BadStage, @http.status(400) BadText,
    ..                                              // anything unmarked is 500
}

@http.no_store
fn api_state(app: &App, _: Authed) StoreError!Json(State) { state.snapshot(app.store) }

fn thread_project(app: &App, _: Authed, id: Path(ThreadId), body: Json(SetProject)) StoreError!void { .. }
```

The signature is the contract, read at comptime: `Path(T)` and `Query(T)` parse and answer 400 themselves,
`Json(T)` decodes the body, a `Json(T)` result is encoded, the error enum's annotations choose the status, and a
user type becomes an extractor by declaring `from_request` (`Authed` replaces `app.check(req)?`).  A handler
parameter that no route supplies is a compile error at the parameter.  The raw `(req, res)` form stays: that is
the progressive disclosure.  From the same table, `http.openapi(ROUTES)` and a typed client are generated.

Compared: axum's extractors and FastAPI's signatures are the bar; `Bun.serve` and Go's `net/http` stop at the raw
form.  Fits: std-http's `http_status()` method becomes the hand-written form of `@http.status`; std-http rung 5
(middleware tuples) uses the same extractor seam; `std.rpc` already has `@rpc.requires(role)`.  First step, S: the
agentio port deletes its vendored copy (`src/http*`, 2,064 lines) and takes `serve_with_task`, which replaces the
22-line `serve` at `src/server/app.charmi:581`.  Risks: comptime signature reflection must produce errors at the
user's parameter (backlog #6 again); the generated code must stay lean (L).

### 9. Structured concurrency (M)

Before (`docs/by-example/27-threads.charmi:15` and `:28`, shortened):

```charmi
fn join_all(hs: List(thread.ScopedHandle(void))) void {
    let rest = for h in hs.drain() { h.join() }
    rest.free_empty()
}
    var scope = thread.Scope.init(env.allocator())
    var hs = List(thread.ScopedHandle(void)).init(env.allocator())
    for q in 0usize..4 {
        ..
        match scope.spawn(STACK, job) {
            Ok(h) => { _ = hs.try_push(h).or_else_back(fn (h) { h.join() }) },
            Err((_, f)) => f(),
        }
    }
    join_all(hs)
    scope.close()
```

After:

```charmi
    thread.scope(env.allocator(), fn |s| {
        for part in data.chunks(25) {
            s.spawn(fn |part, &total, &log| { .. })      // cannot start a thread: runs here
        }
    })                                                    // every thread is joined here
```

The scope owns the handles, joins at its end, and has one stated policy for "could not spawn" (run inline, the
example's own choice).  `fiber.scope` is the same shape; a fallible form returns the first error and cancels the
rest (Go's `errgroup`, Kotlin's `coroutineScope`, Swift's `TaskGroup`, Rust's `thread::scope`).  The default stack
size comes from the scope, not from a `STACK` constant at each call.

What makes it magical: I (a thread cannot outlive what it borrows, and cannot be forgotten) with M.  Fits: the
scoped handles exist; this is a std wrapper plus whatever closure rule it needs (backlog #15).  Risk: linear
captures moved into a closure that may run inline or on a thread; the agentio port hit two pre-check problems
here (`src/http/server.charmi:779`, `:798`), so the first lane is those repros.

### 10. Error boundaries (M)

`@from` lifting works and is used well (`StoreError` in `src/store/files.charmi:26`).  What is left is the
boundary where sets meet: 53 mapping sites in agentio, 32 `map_err` and 25 `Err(e) => return Err(e)` arms here.

Before (`~/projects/agentio/src/store/files.charmi:9`, `src/push/webpush.charmi:470`):

```charmi
var f = match File.open(self.fs, p) {
    Ok(f) => f,
    Err(e) => return if e.is(.NotFound) { Ok(None) } else { Err(StoreError.Io(e)) },
}
fn fetch_tls(e: ..) PushError { .. }      // one adapter per source error, used with .map_err(..) at each call
```

After:

```charmi
var f = File.open(self.fs, p) else |e| { if e.is(.NotFound) { return Ok(None) }; return Err(e) }

const PushError = enum { @from(FetchError, CryptoError) Tls, .. }     // several sources, one variant
```

- `else |e|` on a fallible `let`: the error is bound, and `return Err(e)` lifts as `?` does.  (Zig's `catch |e|`;
  Swift's `do`/`catch` is heavier; Rust needs the `match`.)  Whether `let`-`else` already binds the failure was
  not checked: verify first.
- `@from` with several source types on one variant, and on an **inferred** set (`!T`), which today cannot be named
  and so cannot be lifted (`read_to_end_inferred_error`).
- A lint with an autofix for the forwarding arms (w22 magic audit item 10, still "needs lane"): fold it in.

Fits: w22 `std-error-context` items 4 to 7 (wave 3 `std-errors`).  Risk: more implicit conversion at `?` makes
"where did this error come from" harder; the language server's hover on `?` should list the lift it applied.

### 11. `std.db`: typed queries (L)

Before (the module's own header, `std/db/sqlite.charmi:10`): `ins.bind_text(1, "Ada")?` per parameter and
`row.column_int(0)`, `row.column_text(1)?` per column.  `examples/orm` has a reflective reader
(`examples/orm/orm/src/sql.charmi:311`) that std lacks.

After:

```charmi
const User = struct { pub id: i64, pub name: String, pub email: ?String }

for try u in db.query(User, &mut conn, "select id, name, email from users where name = ?", name) { .. }
let n = db.one(i64, &mut conn, "select count(*) from users")?
```

Columns map to fields by name through reflection; a missing or mistyped column is one error naming the field.
The ladder: (1) `db.query(T, ..)`; (2) `@db.table` and generated insert/update, promoted from `examples/orm`;
(3) `[db] schema = "schema.sql"` in `charmi.toml`, so query text is checked against the schema at comptime with
the error at the string (sqlx's best idea, without its live database); (4) migrations; a second driver behind the
existing `db.Conn` interface.  Risks: a view of a row escaping its statement is an open soundness item
(`tests/backlog/review_sqlite_view_escape.charmi`); that is fixed first.  License check for any new driver.

### 12. Scripts and tools (M)

`charmi run FILE.charmi` exists.  What uv, Deno and Bun add around it, each small:

| Need | Today | Proposed |
|---|---|---|
| a script that runs itself | none | `#!/usr/bin/env charmi run` accepted as line 1; the binary cached by content, so the second start is instant |
| a script with dependencies | a package directory | `//! dep: github.com/foo/http@v1.4.2` lines at the top (uv's inline metadata, Deno's URL imports), locked beside the file |
| run a tool once | none | `charmi x github.com/foo/tool@v1 ARGS` (`uvx`, `bunx`) |
| install a tool | none | `charmi install PKG` into `~/.charmi/bin`, static binary, sha-pinned |
| project tasks | shell scripts | `[tasks] gen = "charmi run tools/gen.charmi"`, `charmi task gen`, shown in `charmi help` |

With item 3 a script is its statements inside a three-line `main`.  Fits: `charmi package` (app-packager) makes
the artifact `install` consumes, and its `[[bin]]` (12o-11) is what `charmi x` runs.  Risk: name clash,
`charmi upgrade` in w23 means "raise a dependency and migrate"; a toolchain self-update should be
`charmi toolchain update`.  Top-level statements (Swift, C#, Kotlin scripts) are **not** proposed: one way to
start a program.

### 13. `charmi expand` and generated members in the language server (M)

The "A for autocompleted" of the bar, and the answer to "what did that annotation generate?":

- `charmi expand TYPE|FN` prints what comptime generated for it (wire codec, cli parser, derived `deinit`, HTTP
  extractor glue) as formatted Charmi (`cargo expand`); the editor shows the same on hover and as a peek.
- Every generated member (item 1's `deinit`, item 5's `==`, item 8's routes) completes and has hover text saying
  which rule or annotation produced it.
- An annotation argument completes from the annotation type's fields (`@cli.arg(` lists `short`, `default`,
  `env`, ..), and an unknown one is an error at the token: that is backlog #20.

Fits: the language-server work and `charmi explain` (wave 3).  Risk: comptime output can be large; expand
one declaration at a time.

## 2. Already planned: raise to the magical bar

| Planned item | Gap against the bar | How |
|---|---|---|
| Backlog #6 (`@compile_error` at the user's span) and #20 (annotation typos) | A.  Every comptime-generated API (wire, cli, json, items 6, 8, 11) is only as good as these two; both are open and unowned | Schedule them **first**: they are the precondition of everything generated.  Add `@compile_error(at: FIELD, help: "..", fix: "..")` so a std author can attach a fix |
| `charmi fix` (w23 section 8) | The ladder is right.  Missing: discovery | `charmi fix --list` shows pending rewrites grouped by rule with one example each; `charmi check` ends with "3 automatic fixes available: `charmi fix`" (cargo's line).  Every feature in this plan ships its migration rule |
| `charmi explain` (wave 3) | Explains a code.  Could explain *this* error | `charmi explain` with no argument explains the last diagnostic of the last build, with the user's own types and spans filled into the example |
| `@cli.app` (app-packager 12o-6b) | Good.  Config errors must be at the token of the config file | A bad value in `NAME.toml` is reported as `file:line:col` with the flag's doc and the nearest valid value; `--print-config` shows where each value came from (flag, env, file, default) |
| `charmi package` | `--format deb,rpm,brew,oci` is a menu | Zero-config: `charmi package` alone reads `[package.dist]`, and with none builds the host tarball and says what else it could build |
| std-http rung 5 (middleware tuples) | Middleware as a second mechanism | One seam: an extractor (item 8).  Logging, metrics and CORS are extractors or wrappers over the same tuple, so the hobby form and the fleet form are one API |
| w22 magic audit 1, 5, 7, 8, 9, 10 | Still "needs lane" | 1 is superseded by `defer let` plus item 1 here.  7 (`defer? f.close()`, the fallible close) is the remaining linear ceremony in `docs/by-example/29-files.charmi` (two `errdefer` + `close()?` pairs): give it a lane.  5, 9, 10 are S `charmi fix` rules in wave 4's `mod-small`.  8 (never-taken `?? ""`) stays M and is worth it: 106 / 254 / 154 hits |
| std naming table (w23 section 4) | Names only | Add the **shape** rules to the same table and lint: a reader has a one-call form; a constructor that allocates takes the allocator first; a type that owns memory relies on derived `deinit` (item 1) |
| w22 ideas 1, 4, 6 (simulation, fault sweep, free laws) | Need a test surface | Item 4 first; then `charmi test --faults` is the cheapest "magic" in the list (S) and should be the first idea built, as that proposal already recommends |
| `charmi doc` (12k, backlog #11) | Docs are generated; examples are tested | Every std item shows its one-liner (item 2's table) first, and its `docs/by-example` page is linked from hover |

## 3. Sequencing

Constraints: w23 freezes feature work from wave 0 to the public cut; charmc and std stay in the seed's language,
so a feature they will use is phase A, seed, phase B; codemods land on quiet trains; about 8 lanes per train.

**During w23 (no freeze break):**

| When | Lanes | Why it is allowed |
|---|---|---|
| now | `gap-clock` (`manual_clock_wall`), `gap-void-tail` (`void_tail_handler_llvm_ir`), `gap-precheck` (re-run the two linear-closure repros) | bugs, fixed on discovery |
| wave 1, beside `fx-*` | design notes only, one Opus lane each: items 1, 3, 5 (the language changes), with their before/after, diagnostics and decision | design is not feature work; the rules are ready the day the freeze ends |
| wave 3 | fold item 2's names into `w0-naming-table` / `std-api-*`; fold audit 5, 9, 10 into `fx-port` as rules | same lanes, no new ones |
| wave 3 | backlog #6 and #20 (section 2, first row) | diagnostics, not features; `hygiene-diag` touches the same strings, so they go before it |

**After the cut, on `main`:**

| Train | Lanes (about 8) | Notes |
|---|---|---|
| M1: the frame and the data | item 3 phase A (2 lanes: `&Env` main, `!void` tail); item 1 phase A (3: derived `deinit`, literal cleanup, diagnostics + LSP); item 7 phase A (prelude; import fix); item 2 lanes `gap-fs`, `gap-env` | all phase A: tests, examples and docs use them, charmc and std do not |
| seed S4 | | cut on M1's commit |
| M2: std one-liners and tests | item 2 remainder (`gap-num-time`, `gap-base64`, `gap-cli` with backlog #39 to #41); item 4 (4 lanes: `expect`, fixtures, tables + snapshots, coverage); item 6 (2 lanes) | no compiler change except `expect`; parallel, disjoint by module |
| M2q: quiet train | phase B codemods by `charmi fix`: delete redundant `deinit`, `Ok()`, `defer env.finish()`, prelude imports, in `examples/`, `tests/`, `std/`, `charmc/` | one rule per lane, re-run on base, as w23 wave 4 does; the rules ship as std's migration (`charmi upgrade --toolchain`) |
| M3: derive and errors | item 5 phase A (3 lanes); item 10 (3 lanes); item 9 (2 lanes) | item 5 after item 1 (shared "data struct" spec chapter) |
| seed S5, M3q | | phase B: `eql` stubs deleted by rule; `expect a == b` in std's tests |
| M4: the big std pieces | item 8 (6 lanes: extractors, `@http.status`, `Json`/`Path`/`Query`, OpenAPI, typed client, agentio migration); item 13 (2 lanes) | item 8 needs #6 landed and item 6's `Json` |
| M5 | item 11 (6 lanes, the view-escape fix first); item 12 (3 lanes, after `charmi package` 12o-11) | |

Each item's first lane writes its checklist (`docs/checklists/magic-<item>.md`) with the six gate rows of
`charmi-language-feature`; the last lane of each is the ergonomics review, and for items 1 to 7 the reviewer's
program is the **agentio port itself**: the item is done when the cited "before" in `~/projects/agentio/src` is
gone.  Expected effect on that port, from the counts above: about 2,064 lines of vendored http, about 500 of
`deinit` / `errdefer` / `drop`, the `sparse` module and most of about 100 hand JSON calls.

## 4. Open questions, with the default taken

1. **Derived `deinit`: implicit or `@derive`?**  Default: **implicit** for a struct with no `deinit` whose linear
   fields are all disposable, `@linear(manual)` to opt out.  The explicit form is safer against surprise, but is
   the Rust `#[derive]` line on every type that the bar says not to write.
2. **`!void` tail without `Ok()`: all functions or only `main` and tests?**  Default: **all `!void` functions**.
   One rule, no special cases; the agentio handler case needs it.
3. **The prelude's contents.**  Default: `List`, `Map`, `Set`, `String`, `Str`, `Allocator`, `AllocError`,
   `IoError`; `testing` in test blocks.  Nothing else without a count showing over 100 importing files.
4. **`expect` as a keyword or `testing.expect!` as a macro?**  Default: **keyword in test and doc-example scope**
   (it reads best and cannot collide in normal code); the macro is the fallback if a reserved word is unwanted.
5. **Structural `==`: on by default or opt-in?**  Default: **on** when every field has `==`, as the enum `==` work did for
   enums; a float field allows `==` and refuses derived hashing.
6. **Typed handlers: in `std.http`, or a layer (`std.http.api`)?**  Default: **in `std.http`**, same `ROUTES`
   tuple, raw and typed handlers mixed; a second module would be a second way.
7. **Does any of this break the w23 freeze?**  Default: **no**.  Only bugs, design notes and the two diagnostics
   prerequisites run during the sprint; everything else waits for `main`.  If the user wants one feature early,
   item 3 is the candidate: S, and it removes a live charmc bug's trigger.
8. **Top-level statements and an ambient allocator** were considered and are **not** proposed: the first makes two
   ways to start a program; the second hides the cost Charmi exists to show.  Items 1 and 2 remove most of the
   allocator noise at the use sites without it.
9. **Bun-style "everything in one binary".**  Charmi already is one static binary with build, test, bench, fuzz,
   fmt, doc, lsp and packages.  The remaining Bun lessons are item 2 (one-call std), item 12 (`x`, `install`,
   scripts) and speed of the first run, which w23 wave 1 owns.  No separate "runtime" is proposed.
