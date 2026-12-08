// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
#ifndef _CHARMI_WASI_EXT_TIME_H
#define _CHARMI_WASI_EXT_TIME_H

#include <llvm-libc-types/clockid_t.h>
#include <llvm-libc-types/struct_timespec.h>
#include <llvm-libc-types/time_t.h>

#ifdef __cplusplus
extern "C" {
#endif

int clock_gettime(clockid_t clock_id, struct timespec *tp);
time_t time(time_t *tloc);

#ifdef __cplusplus
}
#endif

#endif
