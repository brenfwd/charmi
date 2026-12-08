// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
#ifndef _CHARMI_WASI_SYS_RANDOM_H
#define _CHARMI_WASI_SYS_RANDOM_H

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

int getentropy(void *buf, size_t len);

#ifdef __cplusplus
}
#endif

#endif
