// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
#ifndef _CHARMI_WASI_SYS_TYPES_H
#define _CHARMI_WASI_SYS_TYPES_H

#include <stddef.h>
#include <stdint.h>
#include <llvm-libc-types/clockid_t.h>
#include <llvm-libc-types/off_t.h>
#include <llvm-libc-types/ssize_t.h>
#include <llvm-libc-types/suseconds_t.h>

typedef uint64_t dev_t;
typedef uint64_t ino_t;
typedef uint64_t nlink_t;
typedef uint32_t mode_t;
typedef uint32_t uid_t;
typedef uint32_t gid_t;
typedef int32_t pid_t;
typedef int32_t blksize_t;
typedef int64_t blkcnt_t;
typedef uint32_t useconds_t;

#endif
