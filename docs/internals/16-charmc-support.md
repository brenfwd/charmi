## charmc support

Generic primitives in charmc/src/support/, one module each, that the ported stages build on; each mirrors a
Python behaviour charmi0 relies on and is checked against goldens that were written from charmi0's Python
(charmc/testdata/support/, plain files now).

| module | mirrors |
|---|---|
| `bigint` | Python `int`: exact `comptime_int` folds, floor `//` `%`, `>>`, two's-complement bit ops, `bit_length`, `pow`, `isqrt`, `gcd`, `int(text, base)`, `str()` / `format(x)`, `float(int)` with OverflowError |
| `rational` | `fractions.Fraction`: from decimal text and from a float, `+ - * /`, compare, `float(Fraction)` correctly rounded; exact int == float |
| `fbits` | comptime.py `f32_bits` / `f32_from_bits` / `f64_bits` / `quiet_nan`, `round_f32` (Keep) and macros `f32_round` (Quiet) |
| `floatfmt` | `repr(float)`, `format(v, ".Ne")`, `float(text)` |
| `strrepr` | `repr` of `str` / `bytes` / `bool`, `json.dumps(str)` (`ensure_ascii`); `unitab` is the generated `isprintable` table |
| `numfmt` | `format(int, "08x")` and friends, `hashlib.sha256(..).hexdigest()[:n]` |
| `omap` | `dict` / dict-as-ordered-set insertion order (`OrderedMap`, `OrderedSet`), `BitSet` for `seen` sets |
| `sort` | `sorted` / `list.sort` (stable, keys through a context) |
| `intern` | names to dense ids in first-seen order (FxHash) |
| `golden` | test helper: reading the goldens |

