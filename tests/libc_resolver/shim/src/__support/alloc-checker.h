#ifndef SHIM_ALLOC_CHECKER_H
#define SHIM_ALLOC_CHECKER_H
#include "src/__support/common.h"
#include <cstddef>
#include <new>

namespace LIBC_NAMESPACE {
struct AllocChecker {
  bool ok = true;
  explicit operator bool() const { return ok; }
};
} // namespace LIBC_NAMESPACE

inline void *operator new(size_t n, LIBC_NAMESPACE::AllocChecker &) { return ::operator new(n); }
inline void *operator new[](size_t n, LIBC_NAMESPACE::AllocChecker &) { return ::operator new[](n); }
#endif
