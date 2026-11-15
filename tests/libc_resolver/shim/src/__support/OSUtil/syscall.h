#ifndef SHIM_SYSCALL_H
#define SHIM_SYSCALL_H
#include "src/__support/common.h"
#include <cerrno>
#include <unistd.h>
#include <sys/syscall.h>

namespace LIBC_NAMESPACE {
// The libc's syscall_impl returns the negated errno on failure.
template <typename R, typename... Args> R syscall_impl(long number, Args... args) {
  long r = ::syscall(number, args...);
  return static_cast<R>(r < 0 ? -errno : r);
}
} // namespace LIBC_NAMESPACE
#endif
