// lld in process: charmc links ELF, Mach-O and wasm programs with the lld of its own static LLVM entry
// (tools/llvm_static_build.py builds liblldELF.a, liblldMachO.a, liblldWasm.a and liblldCommon.a), so a link
// needs no external `ld.lld` / `zig cc`, and `--release`'s LTO reads the bitcode of the LLVM charmc emits.
//
// The C ABI charmc/src/backend/lld.charmi declares.  tools/llvm_config.py compiles this file against the entry's headers
// and puts the object in charmc's link words.

#include "lld/Common/Driver.h"
#include "llvm/Support/raw_ostream.h"

#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

LLD_HAS_DRIVER(elf)
LLD_HAS_DRIVER(macho)
LLD_HAS_DRIVER(wasm)

namespace {

// The flavors charmc asks for (lld.charmi's `Flavor`).
enum CharmiFlavor { CHARMI_LLD_ELF = 0, CHARMI_LLD_MACHO = 1, CHARMI_LLD_WASM = 2 };

lld::Flavor lld_flavor(int flavor) {
  switch (flavor) {
  case CHARMI_LLD_ELF: return lld::Gnu;
  case CHARMI_LLD_MACHO: return lld::Darwin;
  case CHARMI_LLD_WASM: return lld::Wasm;
  default: return lld::Invalid;
  }
}

// `lldMain` picks the driver from argv[0]'s name.
const char *flavor_program(int flavor) {
  switch (flavor) {
  case CHARMI_LLD_MACHO: return "ld64.lld";
  case CHARMI_LLD_WASM: return "wasm-ld";
  default: return "ld.lld";
  }
}

}  // namespace

extern "C" {

// The slots of `charmi_lld_link`'s `result` (lld.charmi's `RESULT_*`).
enum { RESULT_TEXT = 0, RESULT_TEXT_LEN = 1, RESULT_CAN_RUN_AGAIN = 2, RESULT_SLOTS = 3 };

// Links with the `argc` NUL-terminated arguments `argv` (argv[0] is replaced by the flavor's program name).  The
// linker's stdout and stderr go to a malloc'd buffer (`result[RESULT_TEXT]`, `result[RESULT_TEXT_LEN]` bytes; free
// it with `charmi_lld_free`); `result[RESULT_CAN_RUN_AGAIN]` is 0 when lld's state is no longer fit for another
// link in this process.  Returns lld's exit status.
int charmi_lld_link(int flavor, const char *const *argv, size_t argc, uintptr_t *result) {
  lld::Flavor f = lld_flavor(flavor);
  result[RESULT_TEXT] = 0;
  result[RESULT_TEXT_LEN] = 0;
  result[RESULT_CAN_RUN_AGAIN] = 1;
  if (f == lld::Invalid || argc == 0) return 2;
  const lld::DriverDef drivers[] = {
      {lld::Gnu, &lld::elf::link},
      {lld::Darwin, &lld::macho::link},
      {lld::Wasm, &lld::wasm::link},
  };
  std::vector<const char *> args(argv, argv + argc);
  args[0] = flavor_program(flavor);
  std::string text;
  llvm::raw_string_ostream os(text);
  lld::Result r = lld::lldMain(args, os, os, drivers);
  os.flush();
  result[RESULT_CAN_RUN_AGAIN] = r.canRunAgain ? 1 : 0;
  if (!text.empty()) {
    char *buf = static_cast<char *>(std::malloc(text.size()));
    if (buf != nullptr) {
      std::memcpy(buf, text.data(), text.size());
      result[RESULT_TEXT] = reinterpret_cast<uintptr_t>(buf);
      result[RESULT_TEXT_LEN] = text.size();
    }
  }
  return r.retCode;
}

void charmi_lld_free(char *p) { std::free(p); }

}  // extern "C"
