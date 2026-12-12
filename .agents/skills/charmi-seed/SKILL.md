---
name: charmi-seed
description: >-
  Refresh the Charmi bootstrap seed (a WebAssembly build of charmc, a release asset pinned in
  third_party/deps.toml) and land a feature that charmc or std will use in two phases: `./x seed-step` and the
  merge rules.  Use when preflight or CI says stage 1 cannot compile charmc/ or std/, when a change wants to use a
  new language feature inside charmc/ or std/, or when asked to refresh or cut a seed.
---

# Seed refresh and the two phases

charmc is built from the wasm seed: a GitHub release asset (`seed-<key>/charmc.wasm.gz`, the key being the first
12 hex digits of the hash of `charmc/` and `std/` at the seed's commit) pinned by url and
sha256 in `third_party/deps.toml` `[seed]` and fetched into the deps cache like every vendored source (`./x deps
fetch seed`; it is not in git).  `bootstrap/charmc.wasm.txt`, the manifest, names the commit the seed was built
from.  Stage 1 is that commit's compiler, and it must be able to compile the current `charmc/` and `std/`.  So
those two trees use only what the seed's commit accepts, until the seed is refreshed.

## Phases

- **Phase A:** the feature is added to charmc and not used in `charmc/` or `std/`.  It lands on the trunk (commit
  `A`).
- **Seed refresh:** on `A`, after the full test tier (`./ci.sh`) passed on it.
- **Phase B:** a later change uses the feature inside `charmc/` or `std/`.  Rebase it onto the trunk that has the
  new seed, then land it as usual.

Tests, examples and docs may use the feature from phase A on.

## Refreshing

```
git checkout -b seed-<short sha of A> <A>
./x q seed-step            # tools/coord/seed_step.py: builds the seed and its manifest, pins it in deps.toml,
                           # warms stage 1, uploads the release asset (an authenticated `gh`), commits
```

Run it in the background: it builds the compiler more than once.  Then:

- The seed commit sits directly on `A` and changes only `bootstrap/charmc.wasm.txt` and
  `third_party/deps.toml`: nothing under `charmc/` or `std/`.  Without `gh` the step stops before committing and
  prints the upload command; `--no-upload` commits anyway, and the url is dead until someone uploads the asset.
  Uploading a release needs write access to the repository: a contributor without it asks a maintainer to cut the
  seed.
- Merge with `--no-ff`.  **Never squash, never rebase the seed commit away from `A`:** the manifest's commit must
  stay in the trunk's history, because stage 0 takes its source with `git archive`.
- A seed refresh needs the **full** tier: `./ci.sh` and `./ci.sh --bootstrap`.
- The wasm seed is the only seed: there is no chain of older compilers to keep working.

The steps by hand, and the reason for each: `./x doc bootstrap "Refreshing the seed"`.

## Pitfalls

- The seed check uses stage 1 (`ls -t ~/.cache/charmi-chain/wasm-stage1/*/charmc | head -n1`), not the current
  tree's compiler, which accepts features the seed does not.
- "The seed's commit is not in this branch's history": the seed commit was rebased or squashed; redo it on `A`.
- `charmc/` or `std/` changed between the seed's commit and the refresh: something landed in between; refresh from
  the newer trunk commit instead.
- A cold build takes about 6 minutes with `wasmtime` on `PATH`, and several more with the bundled C interpreter
  (`./x doctor` says which you have).
- `F0204` while building the seed: something the wasm entry point (`charmc/src/main_wasm.charmi`) imports reaches
  a std module that WASI cannot back (fibers, sockets).  Native-only commands are handed to `cli` from the native
  entry point, never imported by the wasm one.  A unit-tier test type-checks the seed entry point for wasm32-wasi,
  so `./ci.sh --quick` finds this before the refresh does.
- `P0202`, or a stack overflow in stage 0: charmc's static stack bound outgrew `--main-stack` in
  `tools/wasm_seed.py`.  Raise the limit there, or shrink the frames that grew.
- `seed-step` pushes a branch named like the release tag before `gh release create` (the release targets the seed's
  commit).  Where pushing is not allowed, run it with `--no-upload` and create the release by hand with `--target`
  a commit that is already on the remote; the asset is what deps.toml pins.
- Cut the seed only from a green commit: a red trunk is fixed first.
