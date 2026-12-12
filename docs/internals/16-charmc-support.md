## charmc support

Generic primitives in charmc/src/support/, one module each, that the compiler's stages build on.  The numeric and
text modules define exact behaviour (arbitrary-size integers, shortest round-trip floats, Python-style `repr`) and
are checked against golden files in charmc/testdata/support/ (plain text, read by the module `golden` in `test`
blocks; tests/unit/test_charmc_support.py keeps them small).

| module | what it provides |
|---|---|
| `bigint` | exact integers of any size for `comptime_int` folds: floor `/` and `%`, `>>`, two's-complement bit ops, `bit_length`, `pow`, `isqrt`, `gcd`, parsing in a base, decimal text, conversion to float with overflow reported |
| `rational` | exact fractions: from decimal text and from a float, `+ - * /`, compare, correctly rounded conversion to a float; exact integer-versus-float comparison |
| `fbits` | f32 / f64 bit patterns (`f32_bits`, `f64_bits`, `quiet_nan`), and `f32_round` with a `NanPolicy` (an f32 constant is held as the f64 of its value) |
| `floatfmt` | shortest round-trip float text with `1e+16` exponent forms, fixed-digit exponent form, and float parsing |
| `strrepr` | quoted forms of strings, byte strings and bools, and JSON string escaping (`ensure_ascii`); `unitab` is the generated table of printable code points |
| `numfmt` | zero-padded hex and decimal forms (`fmt_int`, `fmt_i64`, `push_hex`) and `sha256_hex` prefixes |
| `omap` | insertion-ordered `OrderedMap` and `OrderedSet` (a removal leaves a tombstone, squeezed out by `compact`), and `BitSet` for `seen` sets |
| `intern` | `Interner`: names to dense `u32` ids in first-seen order (unseeded fxhash; no hash value reaches output) |
| `hash` | the one FNV-1a of charmc: cache keys, interning tables and fuzz seeds depend on its exact values |
| `ids` | the `u32` ids that name things across the stages' arenas (see charmc/CONVENTIONS.md) |
| `paths` | the two path joins the build and tool code share (`join_plain`; `join`, where an absolute right side wins) |
| `sys` | the working directory, the one C call charmc makes that std does not wrap |
| `unicode_width` | sorted ranges of the code points whose terminal width is not 1, for diagnostics |
| `testhooks` | seams that tests use to force an outcome without timing, behind the `CHARMI_TEST_HOOKS` environment variable |
| `golden` | test helper: reading the goldens |
| `bigint_golden`, `numfmt_golden` | the differential tests of `bigint` and `numfmt` against charmc/testdata/support (own modules: importing `bigint` or `numfmt` from a `-I charmc/src` build embeds no file outside that root) |
| `toml_golden` | the differential test of std.toml against recorded parses (charmc/testdata/toml/cases.txt) |
