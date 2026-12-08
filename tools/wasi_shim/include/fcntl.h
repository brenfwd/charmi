// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
#ifndef _CHARMI_WASI_FCNTL_H
#define _CHARMI_WASI_FCNTL_H

#include <sys/types.h>

#define O_APPEND    0x00000001
#define O_DSYNC     0x00000002
#define O_NONBLOCK  0x00000004
#define O_RSYNC     0x00000008
#define O_SYNC      0x00000010
#define O_CREAT     0x00001000
#define O_DIRECTORY 0x00002000
#define O_EXCL      0x00004000
#define O_TRUNC     0x00008000
#define O_NOFOLLOW  0x01000000
#define O_RDONLY    0x04000000
#define O_WRONLY    0x10000000
#define O_RDWR      0x14000000
#define O_ACCMODE   0x14000000
#define O_CLOEXEC   0

#define F_GETFD 1
#define F_SETFD 2
#define F_GETFL 3
#define F_SETFL 4
#define FD_CLOEXEC 1

#define AT_FDCWD (-2)
#define AT_SYMLINK_NOFOLLOW 0x100
#define AT_REMOVEDIR 0x200

#ifdef __cplusplus
extern "C" {
#endif

int open(const char *path, int flags, ...);
int openat(int dirfd, const char *path, int flags, ...);
int fcntl(int fd, int cmd, ...);

#ifdef __cplusplus
}
#endif

#endif
