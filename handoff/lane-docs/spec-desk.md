# Specification desk: the open points of the inventories

Branch `rw-spec` (worktree ~/source/rw-spec), one commit per chapter (e507200e6..0a938c280).
Probes: `probes/` beside this file, run with `~/source/cp-next/build/bin/charmc` through `./x run`.
`L14.n` = charmc2/inventory/language.md section 14 item n; `Lsum` = an UNKNOWN in that file's summary sections;
`S` = std-contract.md UNKNOWN list; `T` = tests.md UNKNOWN list.  Class: a = clear, spec edited; b = compiler
contradicts the spec's intent (no edit); c = decision needed (no edit); n/a = not a fact about the language.

## Class (c): decisions for the design owner

**L14.2 `;`, `&&`, `||`: S0001 or S0202.**  Spec (02:4, 02:147) and compiler say S0001 (with a fix-it); the code table
names S0202 "foreign-syntax: `;`, `()` as a value, `.{..}`, a non-Charmi operator".  Options: (1) keep S0001 and
drop `;`/operators from S0202's summary; (2) report all foreign syntax as S0202 and change the two spec sentences.
Recommend (2): one code for "syntax from another language" is what S0202's name promises, and tools can key on it.
Probes: op02_semicolon, op02_andand, op02_oror.

**S `select` lowering and `@thread_spawn` kinds (compiler-std contract).**  Std documents only its side
(std/sync/channels.charmi `Select`, "the compiler writes these calls"; std/thread.charmi:10-17).  The call sequence a
`select` compiles to, and what `thread` / `scoped` / `fiber` change in the `@thread_spawn` check, are not observable
from outputs.  Options: (1) the owner writes both as a contract in std's doc comments and 7.4 points there;
(2) the new compiler designs its own sequence against `Select`'s public-to-package API.  Recommend (1).

## Class (b): the compiler disagrees with the specification's intent

| id | observed | note |
|---|---|---|
| L14.15 (part) | `@noescape` and `@escapes` are accepted as user annotation names on a field (op15_each/noescape, escapes) | 03:99 reserves "the compiler's attributes"; both are; spec now lists them |
| L14.6 (part) | T0011's table summary still names `@set_eval_quota` (`charmi explain T0011`) | the builtin is gone (N0001, 06:53); table text only |
| test_doc_links | fails at HEAD: charmc2/inventory/std-contract.md:375 mentions `docs/spec/08-...md` | outside this lane's files; change it to the chapter's file name |

## Class (a): specification edited

| id | observed (probe) | edit |
|---|---|---|
| L14.1 | `\r \' \{ \}` accepted; `\x` above 7f S0004 in strings and chars, allowed in `b'..'`; other escapes S0004 (op01_*) | 02 strings/chars: full escape set and errors |
| L14.3 | `import ./util` is N0201 "relative imports were removed" (op03_relimport) | 02 EBNF: `rel_path` "parsed only to report N0201" |
| L14.4 | `E.A == E.B`, `P.X(1) == P.X(1)`, `target.arch == .X86_64` compile (op04_enum_eq) | 03 target: TargetArch/Os compare with `==` |
| L14.5 | `for i in 0..5` gives `i: i32` (T0001 as u32); `i * 7` is a valid proven shift amount (op05_*) | 09:162 comment `i: i32 (5.3), proven in 0..5` |
| L14.6 | `@set_eval_quota` is N0001 (op06_quota) | 07 generators: "nothing in the code raises it" |
| L14.7 | the extra coercions of 2/3/4/5 exist | 03 3.4: the list plus named context-typed coercions |
| L14.8 | `as` accepts only exact conversions: widening ints, `f32 as f64`, int to float with enough mantissa (`i32 as f64`, `u16 as f32`), `bool as u8`; rejects `i64 as f64`, `u64 as f32`, `f64 as f32`, float to int, `u32 as i32` (T0402) (op08_*); unit `.to` rounds (op08_unit_to_float) | 03 3.4 `as` rule; 03:75 "rounded to the nearest" |
| L14.9 | struct `+` T0006 even with `add`; distinct ops by option set (T1102); derived `==` (op09_*) | 01:15 names the fixed set |
| L14.10, Lsum 229/708 | tag u8 up to 256 variants, u16 at 257 (op10_enum_tag); internal convention not observable | 03 enums: default tag; 07 7.2: internal convention unspecified |
| L14.11, Lsum 417 | `S { b: f(), a: g() }` calls f first (op11_struct_order) | 03 structs: source order |
| L14.12 | `destructure`, `error`, `self`, `Self` usable as locals; a local `error` hides `error.Name` (op12_*) | 02 keywords: names, `destructure` contextual |
| L14.13 | `null` only for `?*T`: `?i32 = null` T0001, `let n = null` T0002 (op13_*) | 02 keywords: null's meaning |
| L14.14, S | `@field` is a place, N0003 unknown; `@tag_of(&x)`; `@payload_of(&x, tag)` `?&P`; `@comptime_alloc`/`@comptime_slice` comptime only, C0003 (op14_*) | 06 6.1 "Reflection builtins" |
| L14.15 | reserved: the 03:99 list plus cold, no_trap, release, sealed, result_below, unit_symbol; builtin names (`field`, `type_of`) are free (op15_each) | 03:99 list completed (see b) |
| L14.16, Lsum 823 | standalone `@link` anywhere at module level links the library (op16_link_*); `@stack_hint` only before an extern `fn` (I0002) | 07 7.2 bullet; 05:72 syntax |
| L14.17, Lsum 429 | `outer: for` S0001, `'outer` S0003; guards `n if ..` S0001 (op17_*) | 02 EBNF comments |
| L14.18, Lsum 201 | last expression arm's `,` optional; block arm with or without `,` (op18_lastcomma) | 02 `match_expr` EBNF |
| L14.19 | `t.1.0` fields; `1.5e-3`, `1E+3`, `3f32`, `1__0`, `10_`, `0x_1` ok; `1.` is int then `.`; `0x1p3` S0005 (op19_*) | 02 integer/float literals |
| L14.20 | `**pp` two derefs; `**pp = 7` at line start; `[1,2] ** 2` (op20_*) | 02:6 |
| L14.21 | `e is .A \| .B and y` = `(e is .A\|.B) and y` (op21_is_or) | 02 after precedence table |
| L14.22 | L0006 on a pub generic never instantiated; L0001 per instance (op22_*) | 04 4.3 first sentence |
| L14.23 | sizes: `?&T`, `?&mut T`, `?*T` 8; `?Id` (.niche) 4; `?bool` 2, `?E2` 2, `?[]u8` 24, `?Box(u8)` 40, `??&u8` 16, `?fn` 16, `?S{&u8}` 16 (op23_*) | 08 8.3 niche list |
| L14.24 | reference fix | 08:54 "(3, Primitive types)" |
| L14.25 | `Box(T).init` works, `Box.new` does not exist (op25_box) | 05:60 |
| L14.26, Lsum 390 | `Option`/`Result` N0001; `Box` needs `import std.mem.Box`; a module `const Some` hides the variant (op26_*) | 07 7.5 prelude |
| L14.27 | accepted: `(env: &Env\|Env)` with `void`/`!void`/`E!void`, `() void`, `() i32`; T0501 for `() !void`, `&mut Env`, `!i32`, no `pub` (op27_main) | 07:49 main forms |
| L14.28, Lsum 577 | abort: no output, SIGABRT, shell status 134; F0001 outside unsafe (op28_*) | 05 5.6; 03:14 never row |
| L14.29 | `x << (b: i64)` with a proven value accepted (op29_*) | 05:28 any integer type |
| L14.30 | `-3.0 in m` = -(3.0 in m) (op30_in_neg) | 02 after precedence table |
| L14.31, Lsum 357 | grammar is std.str's `fmt` (std/str.charmi:54; C0005 from std); `{{`/`}}` braces (op31_*) | 07 7.5 "Formatting" |
| L14.32, Lsum 397 | locals > items > imports > prelude; item+named import N0203; item hides glob, glob hides prelude; `const i32` N0002, `let u8` ok; `let x = 2` under module `const x` is T0201 (op32_lookup/*) | 07 7.3 "Name lookup" |
| L14.33 | `inline for` = `comptime for`; both C0003 over run-time values (op33_*) | 06:10 |
| L14.34, Lsum 433 | `for` is `void`; a drain (`next(self: Self)` -> `{Item(X, Self), Done(D)}`, names fixed) gives `D`; early exit L0001 (op34_*) | 05 5.3 new bullet |
| L14.35 | `+=` is P0101 under `@no_trap`; callee's `+` allowed (op35_*) | 05:24 |
| L14.36 | two `@from(Q)` sources: Q joins by name, no error (op36_*) | 05:11 parenthesis |
| L14.37 | main Err: AllocError or documented inferred set prints the doc; mixed set or own enum prints name or doc (op37_*) | 05:60 defers to 7.3 |
| Lsum 622 | `assert_free(T)` needs no import (inv622_assert_free) | 06 6.2 |

## Not language facts (n/a): observations for the tool contracts, no spec edit

| id | observation |
|---|---|
| S overflow trap location | the spec fixes only message and status 101 (5.2); where the routine lives is the implementation's |
| S colour | no escape sequences on a tty (`script`) with or without NO_COLOR (tools_color) |
| S `test result: ok.` | `test result: ok. 1 passed; 0 failed; 0 filtered out` (tools_test_ok) |
| S explain without a file | `charmi explain T0402`: header and summary lines only |
| S `charmi help help` | `error: no command `help`` |
| S rest (fuzz events, plugin protocol, service keys, install layout, lock rev/branch, label rendering, cross-stage order) | not probed: docs/tooling.md and the driver contracts own them |
| T 1-5 | CI composition, chain_hash inputs, perf oracle, dump formats: tooling, not the language; T3 (std on disk for a no-import program): the prelude is std's (7.5), so std is loaded |
