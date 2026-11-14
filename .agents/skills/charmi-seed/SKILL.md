---
name: charmi-seed
description: >-
  Refresh the Charmi wasm seed (bootstrap/charmc.wasm.gz) and run phase A / phase B for a feature that charmc or std
  will use: `./x seed-step`, merge rules, chain links. Use when preflight or a gate says stage 1 cannot compile
  charmc/ or std/, when a `*-phaseb` branch is waiting on a seed, or when asked to refresh or cut a seed.
---

# Seed refresh and phase A / phase B

charmc is built from a checked-in wasm seed. `bootstrap/charmc.wasm.txt` names the commit the seed was built from;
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
./x q seed-step            # tools/coord/seed_step.py: refresh .gz + manifest, warm stage 1, commit
```

Run it in the background; it builds the compiler more than once. Then:

- The seed commit sits directly on `A` with no change under `charmc/` or `std/`.
- Merge `--no-ff`. **Never squash, never rebase the seed commit away from `A`:** the manifest's commit must stay in
  master's history (stage 0 takes its source with `git archive`).
- A seed refresh needs the **full** gate (`./x gate full`).
- If `tools/wasm_seed.py` says the outgoing seed's commit comes after the chain's last link, tag that commit as the
  next `charmc-seed-N` (after `scripts/seed_check.sh` on it), push the tag, and append it to `bootstrap/chain.txt`
  in the same commit. Do not cut links for any other reason.

By hand, and the reasons behind each step: `./x doc bootstrap "Refreshing the seed"`. Decisions: `./x d 1951 1953
2482`.

## Pitfalls

- The seed check uses stage 1 (`ls -t ~/.cache/charmi-chain/wasm-stage1/*/charmc | head -n1`), not
  `charmc-O2/latest`: that one is master's compiler and accepts features the seed does not.
- `GATE REFUSED: the wasm seed's commit ... is not in this change's history`: the seed commit was rebased or
  squashed; redo it on `A`.
- `GATE REFUSED: charmc/ or std/ changed between the wasm seed's commit and the seed refresh`: something landed
  between; refresh from the newer master commit instead.
- Cold builds: ~4 min with `wasmtime` on PATH, 11-13 min with the C interpreter (`./x doctor` says which).
