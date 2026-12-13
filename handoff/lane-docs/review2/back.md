## charmc2 back-end and driver review

This was read-only; nothing was edited. Paths without a root are under `rw-review2/charmc2/src/`. Paths under `llvm/` are in `rw-llvm/charmc2/src/backend`, and paths under `session/` and `cache/` are in `rw-session/charmc2/src/driver`. The session and cache areas I reviewed myself. Four sub-reviewers covered the other areas; I re-read the code behind 9 of their findings (#1, #3, #5, #8, #10, the crossrun fallback in the smells, and three of mine). The others are their reading only. Proof run: `encode.py` against llvm-mc 21.1.8 gave 0 differences on 683 rows; no other probes were run.

### Grades (correctness / design / readability / tests / performance)
| Area | Grades | Note |
|---|---|---|
| lir | C+ / B+ / B+ / C+ / B | Cranelift-CLIF-like with a verifier. `eval` and the expansions share `ops`, so they agree by construction. |
| native | B+ / C+ / B / B- / B | Allocation looked sound. Values never cross blocks, so every loop-carried value goes through memory: no global allocation, no VCode layer (regalloc2 gap). |
| x86_64 | A- / B+ / A- / A- / B | Encodings match LLVM MC. But `encode.py` is run by nothing in CI or tools. |
| crossrun | B / B / B / C+ / – | A real oracle (CIR interpreter against `lir.eval`), but it never runs native code. Generated programs only cover int/bool add/sub/mul/bitwise. |
| obj | B+ / B+ / A- / C+ / B | Close to the `object` crate. Data, debug and eh_frame relocations are never checked by `llvm-readobj -r`. |
| abi | A / A- / A- / A / A | Expectations are regenerated from clang 21's assembly on 4 targets: the strongest tests here. |
| targets | B+ / A- / A / C+ / A- | Close to rustc's target spec. Its tests can pass vacuously. |
| llvm | B- / B / B+ / B- / B- | Bitcode encodings are right. Every record is unabbreviated, there is no VST and no metadata, and runs cover x86_64 only. |
| session | B- / B+ / A- / B / C+ | Red-green reuse in the style of salsa and rustc's incremental. Its 100-random-edit test against a fresh session is strong. |
| cache | B / B- / A- / B- / C | Like Go's GOCACHE, but it trims after every command and never refreshes an entry's time on a hit. |

### Findings (most severe first)
1. `backend/lir/lower_ops.charmi:500-514` -- unsigned u8/u16 targets do `FtouiSat` at I32, then clamp with signed `Slt`/`Sgt` -- `3.0e9 as u8` gives 0 (0xB2D05E00 is negative as i32); `f64.INF as u16` gives 0 -- use `FtosiSat` at I32 for every narrow target, or unsigned clamps.
2. `backend/lir/lower_ops.charmi:374` -- int/float, bool and enum casts with a 128-bit side fall into `_ => same_bits` -- `(1 as u128) as f64` gives 4.9e-324; `true as u128` leaves 15 bytes of garbage -- use runtime calls (the floattidf family), or zero-extend, or refuse as unimplemented.
3. `llvm/lower/intrinsics.charmi:107-110` -- `MathValueBarrier` lowers to the identity; spec 10:291 requires an opaque barrier -- at -O2 a constant-time select in std can become a branch (a timing leak) -- emit inline asm, or a volatile slot round-trip.
4. `backend/lir/lower_wide.charmi:120-138` -- `resize` ignores the RangeFit obligation of signed-to-u128 widening -- `(-1i64) as u128` gives 2^128-1 instead of trapping -- check the sign word, or refuse.
5. `llvm/lower/state.charmi:308` + `llvm/ir/module.charmi:540-544` -- `"llvm.vector.reduce.or"` has no type suffix, and `Module.global` reuses a same-named global whatever its kind -- checked ops on u32x4 and u16x8 in one shard give an "incompatible signature" verifier error -- use the suffix helper; call `bug()` on a kind mismatch.
6. `session/program.charmi:470-480,494-515` -- a cancel inside `waves`/`run_batch` returns with `batch` and `owners` still full and the modules taken stuck in `Loading` (`index/graph.charmi:458`) -- when the language server cancels an `update`, the next update never loads those modules (bogus unresolved imports) and re-feeds stale files -- reset batch and owners, and put taken modules back to `Wanted` on any error; add a cancel-during-update test.
7. `backend/lir/lower_vec.charmi:240-243` -- the shift amount is truncated to the lane class before `check_shift` -- u8 lanes shifted by 256 with ShiftAmount=Traps shift by 0 and do not trap -- check before resizing.
8. `backend/obj/elf.charmi:135-151` -- REX_GOTPCRELX vs GOTPCRELX is guessed from whether `site[off-3]` looks like a REX byte -- for a REX-less `ff 15` GOT call, the previous instruction's byte can match, and the linker's relaxation then rewrites the wrong byte -- the encoder should emit a distinct reloc kind, as LLVM MC fixups do.
9. `backend/obj/macho_read.charmi:408-421,449-466` -- `ARM64_RELOC_SUBTRACTOR` pairs are not decoded; the UNSIGNED half is read as a standalone Abs64 -- any clang object with `__eh_frame` is misread; the fixture hides this with `-fno-asynchronous-unwind-tables` -- decode the pair; add an unwind-table fixture.
10. `backend/x86_64/frame.charmi:70-75` -- `and rsp,-align` when `align > 16` adds 0..align-16 bytes that the returned frame size omits -- 32-aligned frames get debug slot offsets wrong by 16 and stack-bound sums that are too small -- address slots off rbp after realigning, and count `align-16`.
11. `llvm/lower/trap.charmi:119` -- `write` is declared `i64(i32, ptr, i64)`; on wasm32 `size_t` is i32 -- wasm-ld replaces the call with a trap stub, so the panic message is lost and exit is not 101 -- size the types from the target's pointer width.
12. `llvm/lower/sig.charmi:311` -- `align.truncate(u8)`: an alignment of 256 or more becomes 0 -- an `@align(256)` byval argument is under-aligned -- compare as u32.
13. `backend/lir/lower_intrinsic.charmi:406` -- `reverse_bits` emits the 64-bit mask uncut at I8/I16/I32 -- `u8.reverse_bits()` fails the verifier (`verify.charmi:472`) while `eval` masks silently -- cut the mask; add a test.
14. `cache/store.charmi:342-357,494` -- `trim` lists and stats every entry after every command that stored, and `.tmp` files are skipped by listing, trim and `clear` -- O(cache) syscalls per compile, and a crash's orphaned temp files are never reclaimed -- trim at most daily, as Go's `trim.txt` does; reclaim `.tmp` files older than an hour.
15. `session/roots.charmi:126-128` -- claims the stop reported "does not depend on which job stopped first in time", but a cancel turns a lower root's later real stop into `Cancelled` -- Bug vs Exhausted is reported depending on scheduling -- reword the claim, or re-run the stopped roots serially.

### Slop smells
- **Silent fallbacks:**
  - lir: `lower_checked.charmi:69` (`_ => Mul`); `lower_ops.charmi:343,352`; `lower_call.charmi:159,175` (`?? iconst(class,0)`, even for a float class); `lower_mem.charmi:536` (overflow becomes `i32.MAX`).
  - native/x86/crossrun: `crossrun/runs.charmi:509` (`?? 0` hides a dropped result part; verified); `x86_64/out.charmi:51,54` (wrong-bank register becomes rax/xmm0); `native/emit.charmi:124,129`; `x86_64/isel.charmi:145` (float conditions become `.E`); `x86_64/encode.charmi:422-427` (bytes past 15 dropped).
  - llvm and obj: `llvm/bc/function.charmi:142`; `llvm/bc/writer.charmi:128,145,287,316`; `llvm/ir/module.charmi:336,457,554`; `obj/macho.charmi:365`; `obj/kinds.charmi:58`.
  - cache: `cache/table.charmi:187`; `cache/store.charmi:292,581`.
- **Tests that pass vacuously:** `targets/cpu.charmi:112,119-125`; `targets/target.charmi:510,513,561`; `llvm/suite.charmi:675-677`; `llvm/speed.charmi:193` (a failed compile benches as 0).
- **Test code in production modules:** `native/alloc.charmi:52-61,1125-1206`; `native/compile.charmi:35,226-261`; `obj/builder.charmi:19` (TestCtx); `x86_64/asm.charmi` and `harness.charmi`; `obj/testctx.charmi` and `samples.charmi`; `lir/lower_gen`, `lower_suite`, `fixture`.
- **Stale "measured" prose:** `x86_64/speed_test.charmi:8-16`; `llvm/speed.charmi:11-14`; `lir/TODO.md:122-126`.
- **Dead code:**
  - `x86_64/constrain.charmi:41` (`features` param); `obj/macho.charmi:659` (`ctx`).
  - `abi/registers.charmi:78-92` (fields overwritten in `init`; `APPLE` copies `AAPCS64`).
  - `llvm/bc/numbering.charmi:160,163`; `llvm/ir/builder.charmi:229`; `llvm/ir/words.charmi:81`.
- **Duplication:** SysV register tables in both `x86_64/registers.charmi:261` and `machine.charmi:92-106`, and `ALLOCATABLE` includes the scratch r11; the session setup is copied 3 times in `llvm/speed.charmi`; `cache/store_test.charmi:37-46` re-implements `entry_path`.
- **Magic numbers:** `obj/elf_read.charmi:338` (9/41/42); `obj/macho.charmi:137,157` (`length: 2`) and `:666` (`ncmds` 4); `cache/cache.charmi:35` (a hand-kept `[6]Kind`); `x86_64/encode_test.charmi:123` (`> 600`).
- **Other test gaps:**
  - `cache/store.charmi:219` skips spec 8.7's owner check.
  - The `store_test.charmi:99` trim test orders entries by wall-clock mtime.
  - The `Settings` and `Lost` explain paths are untested.
  - `llvm` emits no metadata, so `-g` silently gives no DWARF.
  - `tools/gen_std_llvm.sh` patches `$out` in place, so a failure leaves a half-patched `std/llvm/c.charmi`; its header is stale.
