// std/llvm/lld.cpp: lld, linked into the program, behind one C function (std.llvm.lld).
//
// lld has only a C++ interface (lld::lldMain).  This file is the whole of its C one, as Zig's
// zig_llvm.cpp and rustc's rustc_llvm wrap the parts of LLVM they use:
//
//   int charmi_std_lld_link(int flavor, const char *args, size_t args_len,
//                           char **out, size_t *out_len, char **err, size_t *err_len);
//
// - flavor: 0 ELF (ld.lld), 1 Mach-O (ld64.lld), 2 WebAssembly (wasm-ld).
// - args, args_len: the arguments after the program name, each ended by a NUL byte.
// - out, err: set to what lld printed on its standard output and error, as buffers from the C
//   library's malloc (the caller frees them with free); NULL when lld printed nothing.
// - The result: 0 when the output was written, 1 when lld reported an error, 2 when lld cannot
//   run again in this process (an earlier run crashed and lld's state is lost), 3 for a flavor
//   or an argument buffer that is not well formed.
//
// lld keeps global state while it links, so calls are serialized by one lock; it runs no other
// thread after it returns.  Built by tools/llvm_config.py against the static LLVM entry's headers
// and linked with its liblld*.a, wherever std.llvm is linked.

#include "lld/Common/Driver.h"

#include "llvm/ADT/SmallVector.h"
#include "llvm/Support/raw_ostream.h"

#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>

LLD_HAS_DRIVER(elf)
LLD_HAS_DRIVER(macho)
LLD_HAS_DRIVER(wasm)

namespace {

enum Status { LINKED = 0, FAILED = 1, CANNOT_RUN_AGAIN = 2, BAD_REQUEST = 3 };

// The program names lld chooses its linker by, indexed by the flavor number.
const char *const PROGRAM_NAMES[] = {"ld.lld", "ld64.lld", "wasm-ld"};

std::mutex lld_lock;
bool lld_lost = false;

// `text` copied into a buffer of the C library's malloc; NULL when it is empty or memory is out.
char *c_copy(const std::string &text, size_t *len) {
  *len = 0;
  if (text.empty()) return nullptr;
  char *copy = static_cast<char *>(std::malloc(text.size()));
  if (copy == nullptr) return nullptr;
  std::memcpy(copy, text.data(), text.size());
  *len = text.size();
  return copy;
}

}  // namespace

extern "C" int charmi_std_lld_link(int flavor, const char *args, size_t args_len, char **out,
                                   size_t *out_len, char **err, size_t *err_len) {
  *out = nullptr;
  *err = nullptr;
  *out_len = 0;
  *err_len = 0;
  if (flavor < 0 || flavor > 2) return BAD_REQUEST;
  if (args_len > 0 && args[args_len - 1] != '\0') return BAD_REQUEST;
  llvm::SmallVector<const char *, 64> argv;
  argv.push_back(PROGRAM_NAMES[flavor]);
  for (size_t at = 0; at < args_len; at += std::strlen(args + at) + 1) argv.push_back(args + at);

  std::lock_guard<std::mutex> hold(lld_lock);
  if (lld_lost) return CANNOT_RUN_AGAIN;
  std::string out_text;
  std::string err_text;
  llvm::raw_string_ostream out_stream(out_text);
  llvm::raw_string_ostream err_stream(err_text);
  const lld::DriverDef drivers[] = {
      {lld::Gnu, &lld::elf::link},
      {lld::Darwin, &lld::macho::link},
      {lld::Wasm, &lld::wasm::link},
  };
  lld::Result result = lld::lldMain(argv, out_stream, err_stream, drivers);
  out_stream.flush();
  err_stream.flush();
  if (!result.canRunAgain) lld_lost = true;
  *out = c_copy(out_text, out_len);
  *err = c_copy(err_text, err_len);
  return result.retCode == 0 ? LINKED : FAILED;
}
