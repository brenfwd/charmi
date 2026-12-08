# LLVM-libc wasm32-wasi patches

Applied on top of `third_party/patches/llvm-libc/` by `tools/llvm_libc_wasm_build.py` (hook of
`third_party/deps.toml` `[llvm-libc-wasm]`) when building LLVM-libc for `wasm32-unknown-wasip1`.
Kept separate from `third_party/patches/llvm-libc/` so changes to the WASI target do not invalidate
the Linux or macOS LLVM-libc cache recipes.

| # | Scope | Status | Summary |
|---|---|---|---|
| 0001 | Target config | local until upstream WASI port lands | Recognizes `wasm32` / `wasi*` triples in `LLVMLibCArchitectures.cmake`, skips `libc-startup` for WASI, and adds `libc/config/wasi/` with single-threaded shared errno and correctly-rounded f32/f64 math entrypoints (including `erf` from `0007`). |
