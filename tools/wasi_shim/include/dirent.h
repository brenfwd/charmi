// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
#ifndef _CHARMI_WASI_DIRENT_H
#define _CHARMI_WASI_DIRENT_H

#include <sys/types.h>

#define DT_UNKNOWN 0
#define DT_BLK     1
#define DT_CHR     2
#define DT_DIR     3
#define DT_REG     4
#define DT_LNK     7

// Layout matches std/sys/wasi.charmi: DIRENT_TYPE=8, DIRENT_NAME=9.
struct dirent {
  ino_t d_ino;
  unsigned char d_type;
  char d_name[];
};

typedef struct __dirstream DIR;

#ifdef __cplusplus
extern "C" {
#endif

DIR *opendir(const char *path);
DIR *fdopendir(int fd);
struct dirent *readdir(DIR *d);
int closedir(DIR *d);

#ifdef __cplusplus
}
#endif

#endif
