// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
#ifndef _CHARMI_WASI_SYS_TIME_H
#define _CHARMI_WASI_SYS_TIME_H

#include <llvm-libc-types/struct_timeval.h>
#include <sys/types.h>
#include <time.h>

struct timezone {
  int tz_minuteswest;
  int tz_dsttime;
};

#ifdef __cplusplus
extern "C" {
#endif

int gettimeofday(struct timeval *tv, void *tz);

#ifdef __cplusplus
}
#endif

#endif
