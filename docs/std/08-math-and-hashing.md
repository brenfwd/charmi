## Math and hashing

`import std.math` gives total integer helpers (`math.checked_pow(u8, 2, 8)` is
`None`, `math.isqrt(u64, x)`, `math.gcd`, `math.div_floor`, `math.rotl`,
`math.to_be_bytes`, `math.load_le`, ...); every generic takes its type
explicitly, and a wrong type is a compile-time error that names the right
function.  `math.clamp(T, x, lo, hi)` (constant bounds) returns a `Range`, so with
`T = usize` the result can index a table of `hi + 1` entries without a test; `math.clamp_to` takes bounds known only
at run time and returns a plain `T`.  The float functions are in
`std.math.float` (`float.sqrt`, `float.floor`, `float.fma`, `float.fmod`,
`float.remainder`, `float.frexp`, `float.ldexp`, `float.pow`, `float.sin`,
`float.asinh`, and the rest, each with an `_f32` twin); every one of them
evaluates at compile time by default with results bit-identical to run time,
backed by LLVM-libc's correctly rounded libm.  `x.bit_cast(u64)`,
`i32.try_from(float.floor(x))` and `f32.round_from(n)` convert between numbers
without `unsafe`.

`import std.hash` gives CRC-32, SipHash and FxHash with one shape:
`var h = hash.Crc32.init()`, `h.update(bytes)` any number of times,
`h.finish()` (which does not consume `h`), or the one-shot
`hash.crc32.crc32(bytes)`.  Every hasher is also an `io.Writer`, so it can
be the target of a copy loop, and `hash.to_hex(N, &digest)` prints a digest.
They are plain data (no allocator, nothing to close) and evaluate at compile
time.  SHA-2, SHA-1 and MD5 live only in `std.crypto` (`std.crypto.hash`,
`std.crypto.legacy`: aws-lc, statically linked); `std.hash` has no
cryptographic hashes, and aws-lc's do not run at compile time.

`import std.rand` gives seeded pseudo-random numbers:
`var rng = rand.Rng.seeded(42)` (a `var`: drawing advances it), then
`rng.below(6) +% 1` for a die (`below(n)` is unbiased, in `[0, n)`),
`rng.between(lo, hi)` (half-open, `[lo, hi)`: a jittered timeout is
`rng.between(150, 300)`), `rng.chance(1, 20)` (true one time in 20),
`rng.next_f64()` (in `[0, 1)`), `rng.next_u64()`, and `rng.fork()` for an
independent stream per actor.  It is a value, not a capability: a seed replays
the same stream on every target and version, and a copy of an `Rng` replays
its stream from there, which is what simulations, fuzzers (std.testing's fuzz
cases use it) and randomized tests need to reproduce a failure.  Secrets come from `env.random()`
(std.crypto.random), never from a seed.

