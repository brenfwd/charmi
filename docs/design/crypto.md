# Crypto

Charmi has no cryptography of its own.  Every primitive, protocol, X.509 and TLS piece comes from vendored,
statically linked aws-lc, reached through `std.awslc` (raw bindings) and `std.crypto` (safe wrappers).  Small
non-cryptographic hashes (CRC-32, FxHash, SipHash for hash tables) stay native and are not part of this.

## The rules

- **No home-made crypto.**  No cipher, hash, MAC, KDF, signature, RNG or TLS piece is written in Charmi.  A
  primitive that no vendored library has means vendoring a library.  Safe wrappers, key handling and APIs over a
  library are fine.  aws-lc and BLAKE2's reference code are vendored for this today.
- **Two layers.**  `std.awslc` is generated bindings, every function `unsafe`, and nothing in std re-exports it.
  Only `std/crypto/**` may import it, which a test enforces.  `std.crypto.*` is the API users write against:
  `hash`, `mac`, `kdf`, `password`, `aead`, `box`, `sign`, `kx`, `pke`, `keys`, `x509`, `pem`, `tls`, `random`,
  `ct`, `fips`, plus `legacy` and `unauthenticated` for protocol compatibility.  No user `@link`, no OpenSSL, no
  separate crypto package.
- **Idiomatic, not 1:1.**  Enums for algorithms, comptime parameters for sizes, linear handles for keys and
  contexts, `io.Reader` and `io.Writer` for streams.  The common task is one line (`crypto.sha256(data)`,
  `crypto.hmac(.Sha256, &key, msg)`, `crypto.tls.connect(env, "host:443")`), and the secure choice is the default
  (system roots, hostname check, TLS 1.2 or later).
- **Key material is a `Secret(N)`.**  It is a linear value: it cannot be copied implicitly, must be released, and
  its release wipes it with a store the optimizer keeps.  It is compared in constant time and never printed;
  formatting one is a compile error at the call, not a redacted line at run time.  The bytes are reachable only
  through `expose()`, a word to grep for in a review.
- **Misuse fails to compile where it can.**  Comparing tags or secrets with `==` is an error; so is reusing a nonce
  (a linear `Nonce` is consumed by use), a random 96-bit nonce for AEAD (the help names `key.sealer()` and
  XChaCha20-Poly1305), and a handle left unreleased.  Under `[crypto] fips = true`, a non-approved algorithm is a
  compile error at the call.
- **Constant-time comparison is the library's.**  `ct.eq` calls aws-lc's `CRYPTO_memcmp` at run time.  A Charmi
  loop is kept only for compile-time evaluation, selected with `@in_comptime()`; the program contains only the
  library call.
- **Legacy is spelled out.**  SHA-1, MD5 and RSA PKCS#1 v1.5 encryption live in `legacy`, unauthenticated modes
  (CFB8, CTR) in `unauthenticated`, so that using them reads as a decision.

## Why

**Why never write our own.**  Cryptographic code has two failure modes that tests do not find: timing and memory
side channels, and subtle algebra errors that pass every test vector.  Vendored libraries have the audits, the
fuzzing, the hardware paths and the FIPS validation; our job is the type system around them.

**Why one library.**  Charmi first had its own AES (a portable constant-time core, then AES-NI and ARMv8 paths),
ChaCha20-Poly1305, SHA-1, SHA-256 and MD5, with RSA and TLS on OpenSSL.  That was two crypto stacks with different
conventions and a large piece of hand-written cryptography to audit; RSA was the clearest case, since a
constant-time big-number core (Montgomery multiplication, blinding, fault checks, padding checks) is a large
audit surface and TLS needs a library anyway.  Moving everything to one library removed the duplication and
the native code, and later became the explicit no-home-made-crypto rule.

**Why aws-lc and not OpenSSL.**  One vendored, statically linkable library covering primitives, X.509 and TLS,
with a FIPS build.  It was a direct choice, not a ranking of alternatives.  The two libraries cannot coexist in
one program: their symbols overlap with different types (`ERR_get_error` is `u32` in one, `u64` in the other), so
the separate OpenSSL package was dropped.

**Why raw bindings are unsafe and confined.**  The C API's contracts (pointer lifetimes, error queues, who frees
what) cannot be checked by the compiler.  Confining them to one directory puts the review of every contract in one
place and lets the safe layer encode them: linear handles for objects that must be freed, `@noescape` on buffers a
call does not retain, errors mapped from the error queue into one `CryptoError`.

**Why `Secret` is linear and not heap-held.**  Linear gives wipe-on-release for free and makes forgetting a
compile error.  A heap-held secret, as in Rust's `secrecy`, would force an allocator onto every key.  The residue is
documented: a move is a bitwise copy, so the place a secret was moved out of keeps its bytes until reused.

**Why printing a key is an error instead of a redaction.**  A log line that silently drops the key hides a bug the
compile error shows.

## Alternatives rejected

- **Native crypto with a portable constant-time core.**  Tried and removed (above).
- **A trimmed OpenSSL to save size.**  A trim makes a program's own `@link` calls to the removed algorithms fail
  in static builds only; native crypto, and later one library, was the size lever instead.
- **A separate `crypto` package.**  Two import names and two sets of C symbols for one concern.
- **Exposing the raw bindings as a documented API.**  Every user would rediscover each contract.
- **`==` on tags plus a lint.**  A lint is optional; the type refuses `==`, so there is nothing to forget.
- **Redacting secrets in format output.**  See above.
- **Native RSA.**  Written anew it is an L-sized piece with a large audit surface.  Go and Rust carry one; Swift,
  Python and Node wrap a library, as Charmi does.

## Consequences

- aws-lc is part of every program that links `std.crypto`; its TLS layer is C++, which is why the static linking
  design builds libc++ against LLVM-libc.
  linking design follows from this.
- `std.pipe` has `tls` and `cipher` layers on top of `std.crypto`, and `std.rpc` builds mutual TLS from it.
- A new algorithm needs the library to export it.  Where it exports none (a constant-time select), the helper is a
  small masked-integer function, not a primitive.
- FIPS mode is a build setting, not a separate API.

## What would change the answer

- A platform aws-lc does not support.
- A need the library cannot meet and no other vendored library covers: vendor a second one, do not write the
  primitive.
