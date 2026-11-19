# Local LLVM patches (`[llvm-static]`)

Local-only patches applied to the pinned `llvm-project` commit (`third_party/deps.toml` `[llvm]`)
when building `[llvm-static]`. Edit with `./x deps patch llvm-static [--save]`.
These patches are maintained locally and are not sent upstream.

## Series

1. **`0001-MachO-FatLTO-Support-ffat-lto-objects-on-Mach-O-targ.patch`**
   Allows `-ffat-lto-objects` on Mach-O targets in clang and `EmbedBitcodePass`: embeds LLVM
   bitcode in the `__LLVM,__lto` section alongside native Mach-O machine code, teaches
   `MachOObjectFile::isSectionBitcode` to recognize `__LLVM,__lto`, and forwards
   `--fat-lto-objects` to lld when linking with `-fuse-ld=lld -flto -ffat-lto-objects`.

2. **`0002-lld-MachO-Support-fat-lto-objects-for-Mach-O-fat-LTO.patch`**
   Adds `--fat-lto-objects` / `--no-fat-lto-objects` to `lld/MachO` (`ld64.lld`). When enabled,
   Mach-O object files (direct inputs and archive members) carrying a `__LLVM,__lto` bitcode
   section are loaded as `BitcodeFile`s for LTO instead of native `ObjFile`s. Without the flag,
   native code is linked and `__LLVM` sections are ignored.
