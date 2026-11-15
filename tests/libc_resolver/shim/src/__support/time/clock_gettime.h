#ifndef SHIM_CLOCK_GETTIME_H
#define SHIM_CLOCK_GETTIME_H
#include "src/__support/common.h"
#include <time.h>

namespace LIBC_NAMESPACE::internal {
inline int clock_gettime(clockid_t clock, timespec *ts) { return ::clock_gettime(clock, ts); }
} // namespace LIBC_NAMESPACE::internal
#endif
