# compiler-rt patches

`tools/asan_rt_build.py` (the hook of `third_party/deps.toml` `[asan-rt]`, whose `patches` names this directory)
applies these patches, in name order, to compiler-rt of the pinned llvm-project commit (`LLVM_COMMIT`) before
building AddressSanitizer's runtime for `charmc build --sanitize=address` (decision sanitizers).  A patch that does
not apply stops the build; the patches' names and contents are part of the recipe hash.

- `0001-compiler-rt-asan-Static-runtime-over-LLVM-libc.patch`: everything behind `SANITIZER_LLVM_LIBC` (the
  build defines it): interceptors as link-time wraps (`__wrap_f`, the real function `__real_f`, bound by the
  link's `--wrap=f`) instead of `dlsym(RTLD_NEXT)`; only the string, memory, allocation and thread interceptors;
  `statx` for LLVM-libc's own `struct stat`; no static-TLS range, LSan (0002 adds both) or UBSan plugin; a weak libunwind; the
  kernel's `struct ucontext` on AArch64.
- `0002-compiler-rt-asan-Static-PIE-over-LLVM-libc-modules-s.patch`: the executable's real load bias (LLVM-libc's
  `dl_iterate_phdr` reports 0 for a static PIE), so report frames name `prog+0xoffset`; an in-process symbolizer
  (`sanitizer_symbolizer_elf.cpp`: ELF symbol table, DWARF 2-5 line table); LeakSanitizer (stop-the-world with
  `<linux/ptrace.h>` on AArch64, the static TLS block from `PT_TLS`); the POSIX I/O interceptors that take a
  caller's buffer.

Upstream status: **local only, never submitted** (the wrap scheme and the reduced interceptor set are specific to
a static, LLVM-libc-only runtime).  A pin bump rebases it with `./x deps patch asan-rt`.
