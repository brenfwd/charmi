// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
#ifndef _CHARMI_WASI_EXT_STDLIB_H
#define _CHARMI_WASI_EXT_STDLIB_H

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

void *malloc(size_t size);
void free(void *ptr);
void *calloc(size_t nmemb, size_t size);
void *realloc(void *ptr, size_t size);
void *aligned_alloc(size_t alignment, size_t size);
int posix_memalign(void **memptr, size_t alignment, size_t size);
int atexit(void (*fn)(void));
__attribute__((noreturn)) void exit(int status);
__attribute__((noreturn)) void _Exit(int status);
__attribute__((noreturn)) void abort(void);
char *getenv(const char *name);

#ifdef __cplusplus
}
#endif

#endif
