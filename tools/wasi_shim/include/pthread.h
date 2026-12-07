// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
#ifndef _CHARMI_WASI_PTHREAD_H
#define _CHARMI_WASI_PTHREAD_H

#include <stddef.h>
#include <stdint.h>

// Sizes match charmc's WASI_C_LAYOUT: pthread_mutex_t = 24, pthread_cond_t = 48.
typedef struct { uint32_t __data[6]; } pthread_mutex_t;
typedef struct { uint32_t __data[12]; } pthread_cond_t;
typedef struct { uint32_t __data[1]; } pthread_mutexattr_t;
typedef struct { uint32_t __data[1]; } pthread_condattr_t;
typedef struct { uint32_t __data[1]; } pthread_attr_t;
typedef int pthread_once_t;
typedef unsigned int pthread_key_t;
typedef unsigned long pthread_t;

#define PTHREAD_MUTEX_INITIALIZER {{0}}
#define PTHREAD_COND_INITIALIZER  {{0}}
#define PTHREAD_ONCE_INIT         0

#endif
