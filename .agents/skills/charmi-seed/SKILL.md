---
name: charmi-seed
description: >-
  Refresh the Charmi wasm seed (a release asset pinned by third_party/deps.toml `seed`) and run phase A / phase B for a feature that charmc or std
  will use: `./x seed-step`, merge rules. Use when preflight or a gate says stage 1 cannot compile
  charmc/ or std/, when a `*-phaseb` branch is waiting on a seed, or when asked to refresh or cut a seed.
---

# Seed refresh and phase A / phase B

charmc is built from the wasm seed, a GitHub release asset (`seed-<short sha>/charmc.wasm.gz`) pinned by url and sha256
in `third_party/deps.toml` `[seed]` and fetched into the deps cache like aws-lc (`./x deps fetch seed`; not in git,
`bootstrap/charmc.wasm.gz` is gitignored). `bootstrap/charmc.wasm.txt` names the commit the seed was built from;
stage 1 is that commit's compiler, and it must be able to compile HEAD's `charmc/` and `std/`. So those two trees use
only what the seed's commit accepts (D-1953) until the seed is refreshed.

## Phases

- **Phase A:** the feature is added to charmc and not used in `charmc/` or `std/`. It lands on master (commit `A`).
- **Seed refresh:** on `A`, after master-ci is GREEN on it (`cat ~/.cache/charmi-tmp/master-ci/latest`): seeds only
  from green commits.
- **Phase B:** the next wave uses the feature inside `charmc/` or `std/` (`*-phaseb` branches; keep them through
  branch cleanup). `./x rebase` then land as usual.

## Refreshing

```
git checkout -b seed-<short sha of A> <A>
./x q seed-step            # tools/coord/seed_step.py: build the seed + manifest, pin it in deps.toml, warm stage 1,
                           # upload the release asset (`gh`, authenticated), commit manifest + deps.toml
```

Run it in the background; it builds the compiler more than once. Then:

- The seed commit sits directly on `A` with no change under `charmc/` or `std/`; it changes only
  `bootstrap/charmc.wasm.txt` and `third_party/deps.toml`. Without `gh` the step stops before committing (it prints
  the upload command); `--no-upload` commits anyway, and the url is dead until someone uploads the asset.
- Merge `--no-ff`. **Never squash, never rebase the seed commit away from `A`:** the manifest's commit must stay in
  master's history (stage 0 takes its source with `git archive`).
- A seed refresh needs the **full** gate (`./x gate full`).
- The wasm seed is the only seed (D-3353): no chain links, no `charmc-seed-N` tags (the old ones are history).

By hand, and the reasons behind each step: `./x doc bootstrap "Refreshing the seed"`. Decisions: `./x d 1951 1953
2482 3353`.

## Pitfalls

- The seed check uses stage 1 (`ls -t ~/.cache/charmi-chain/wasm-stage1/*/charmc | head -n1`), not
  `charmc-O2/latest`: that one is master's compiler and accepts features the seed does not.
- `GATE REFUSED: the wasm seed's commit ... is not in this change's history`: the seed commit was rebased or
  squashed; redo it on `A`.
- `GATE REFUSED: charmc/ or std/ changed between the wasm seed's commit and the seed refresh`: something landed
  between; refresh from the newer master commit instead.
- Cold builds: ~4 min with `wasmtime` on PATH, 11-13 min with the C interpreter (`./x doctor` says which).
- `D005` while building the seed: something the wasm entry point (`charmc/src/main_wasm.charmi`) imports reaches a
  std module WASI cannot back (2026-11-14: `watch` importing `std.fiber`). Native-only commands are handed to `cli`
  from the native entry point, never imported by the wasm one (D-3220). A unit-tier check type-checks the seed
  entry point for wasm32-wasi, so a gate catches this before the refresh does.
- `P007` / a stack overflow in stage 0: charmc's static stack bound outgrew `--main-stack` in `tools/wasm_seed.py`
  (2026-11-14: 584 MiB against 576 MiB; raised to 640 MiB). Raise the limit there, or shrink the frames that grew.
- The refresh is cut from a GREEN commit: it waits for master-ci GREEN on the commit it is cut from (a train's green
  full gate is not enough: master-ci is the backstop); a RED master is fixed first.  master-ci yields to a busy
  integration train for up to 6 hours: `touch ~/.cache/charmi-tmp/master-ci/wanted` makes the next run go now.  A
  seed branch is queued like any lane and rides the next train.
