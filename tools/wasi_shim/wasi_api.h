// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
// WASI preview-1 ABI types, constants, and host imports for Charmi's LLVM-libc wasm32 target.

#ifndef CHARMI_WASI_API_H
#define CHARMI_WASI_API_H

#include <stddef.h>
#include <stdint.h>

#define WASI_IMPORT(name) \
  __attribute__((import_module("wasi_snapshot_preview1"), import_name(name)))

typedef uint16_t wasi_errno_t;
typedef uint32_t wasi_fd_t;
typedef uint32_t wasi_size_t;
typedef uint64_t wasi_filesize_t;
typedef int64_t wasi_filedelta_t;
typedef uint64_t wasi_timestamp_t;
typedef uint64_t wasi_rights_t;
typedef uint32_t wasi_clockid_t;
typedef uint8_t wasi_filetype_t;
typedef uint16_t wasi_fdflags_t;
typedef uint16_t wasi_oflags_t;
typedef uint32_t wasi_lookupflags_t;
typedef uint8_t wasi_whence_t;
typedef uint64_t wasi_dircookie_t;

typedef struct {
  const void *buf;
  wasi_size_t buf_len;
} wasi_ciovec_t;

typedef struct {
  void *buf;
  wasi_size_t buf_len;
} wasi_iovec_t;

typedef struct {
  uint8_t tag;
  uint32_t pr_name_len;
} wasi_prestat_t;

typedef struct {
  wasi_filetype_t fs_filetype;
  wasi_fdflags_t fs_flags;
  wasi_rights_t fs_rights_base;
  wasi_rights_t fs_rights_inheriting;
} wasi_fdstat_t;

typedef struct {
  uint64_t dev;
  uint64_t ino;
  wasi_filetype_t filetype;
  uint64_t nlink;
  wasi_filesize_t size;
  wasi_timestamp_t atim;
  wasi_timestamp_t mtim;
  wasi_timestamp_t ctim;
} wasi_filestat_t;

typedef struct {
  wasi_dircookie_t d_next;
  uint64_t d_ino;
  uint32_t d_namlen;
  wasi_filetype_t d_type;
} wasi_dirent_t;

enum {
  WASI_ESUCCESS = 0,
  WASI_EACCES = 2,
  WASI_EBADF = 8,
  WASI_EEXIST = 20,
  WASI_EINVAL = 28,
  WASI_EIO = 29,
  WASI_EISDIR = 31,
  WASI_ENAMETOOLONG = 37,
  WASI_ENOENT = 44,
  WASI_ENOMEM = 48,
  WASI_ENOSYS = 52,
  WASI_ENOTDIR = 54,
  WASI_ENOTEMPTY = 55,
  WASI_ERANGE = 68,
  WASI_ENOTCAPABLE = 76,
};

enum {
  WASI_FILETYPE_UNKNOWN = 0,
  WASI_FILETYPE_BLOCK_DEVICE = 1,
  WASI_FILETYPE_CHARACTER_DEVICE = 2,
  WASI_FILETYPE_DIRECTORY = 3,
  WASI_FILETYPE_REGULAR_FILE = 4,
  WASI_FILETYPE_SOCKET_DGRAM = 5,
  WASI_FILETYPE_SOCKET_STREAM = 6,
  WASI_FILETYPE_SYMBOLIC_LINK = 7,
};

enum {
  WASI_FDFLAGS_APPEND = 1,
  WASI_FDFLAGS_DSYNC = 2,
  WASI_FDFLAGS_NONBLOCK = 4,
  WASI_FDFLAGS_RSYNC = 8,
  WASI_FDFLAGS_SYNC = 16,
};

enum {
  WASI_OFLAGS_CREAT = 1,
  WASI_OFLAGS_DIRECTORY = 2,
  WASI_OFLAGS_EXCL = 4,
  WASI_OFLAGS_TRUNC = 8,
};

enum {
  WASI_LOOKUPFLAGS_SYMLINK_FOLLOW = 1,
};

enum {
  WASI_WHENCE_SET = 0,
  WASI_WHENCE_CUR = 1,
  WASI_WHENCE_END = 2,
};

enum {
  WASI_PRESTAT_DIR = 0,
};

#define WASI_RIGHT_FD_DATASYNC              (1ULL << 0)
#define WASI_RIGHT_FD_READ                  (1ULL << 1)
#define WASI_RIGHT_FD_SEEK                  (1ULL << 2)
#define WASI_RIGHT_FD_FDSTAT_SET_FLAGS      (1ULL << 3)
#define WASI_RIGHT_FD_SYNC                  (1ULL << 4)
#define WASI_RIGHT_FD_TELL                  (1ULL << 5)
#define WASI_RIGHT_FD_WRITE                 (1ULL << 6)
#define WASI_RIGHT_FD_ADVISE                (1ULL << 7)
#define WASI_RIGHT_FD_ALLOCATE              (1ULL << 8)
#define WASI_RIGHT_PATH_CREATE_DIRECTORY    (1ULL << 9)
#define WASI_RIGHT_PATH_CREATE_FILE         (1ULL << 10)
#define WASI_RIGHT_PATH_LINK_SOURCE         (1ULL << 11)
#define WASI_RIGHT_PATH_LINK_TARGET         (1ULL << 12)
#define WASI_RIGHT_PATH_OPEN                (1ULL << 13)
#define WASI_RIGHT_FD_READDIR               (1ULL << 14)
#define WASI_RIGHT_PATH_READLINK            (1ULL << 15)
#define WASI_RIGHT_PATH_RENAME_SOURCE       (1ULL << 16)
#define WASI_RIGHT_PATH_RENAME_TARGET       (1ULL << 17)
#define WASI_RIGHT_PATH_FILESTAT_GET        (1ULL << 18)
#define WASI_RIGHT_PATH_FILESTAT_SET_SIZE   (1ULL << 19)
#define WASI_RIGHT_PATH_FILESTAT_SET_TIMES  (1ULL << 20)
#define WASI_RIGHT_FD_FILESTAT_GET          (1ULL << 21)
#define WASI_RIGHT_FD_FILESTAT_SET_SIZE     (1ULL << 22)
#define WASI_RIGHT_FD_FILESTAT_SET_TIMES    (1ULL << 23)
#define WASI_RIGHT_PATH_SYMLINK             (1ULL << 24)
#define WASI_RIGHT_PATH_REMOVE_DIRECTORY    (1ULL << 25)
#define WASI_RIGHT_PATH_UNLINK_FILE         (1ULL << 26)
#define WASI_RIGHT_POLL_FD_READWRITE        (1ULL << 27)
#define WASI_RIGHT_ALL                      ((1ULL << 29) - 1ULL)

WASI_IMPORT("args_sizes_get")
wasi_errno_t wasi_args_sizes_get(wasi_size_t *argc, wasi_size_t *argv_buf_size);

WASI_IMPORT("args_get")
wasi_errno_t wasi_args_get(uint8_t **argv, uint8_t *argv_buf);

WASI_IMPORT("environ_sizes_get")
wasi_errno_t wasi_environ_sizes_get(wasi_size_t *environc, wasi_size_t *environ_buf_size);

WASI_IMPORT("environ_get")
wasi_errno_t wasi_environ_get(uint8_t **environ, uint8_t *environ_buf);

WASI_IMPORT("clock_time_get")
wasi_errno_t wasi_clock_time_get(wasi_clockid_t id, wasi_timestamp_t precision, wasi_timestamp_t *time);

WASI_IMPORT("fd_close")
wasi_errno_t wasi_fd_close(wasi_fd_t fd);

WASI_IMPORT("fd_datasync")
wasi_errno_t wasi_fd_datasync(wasi_fd_t fd);

WASI_IMPORT("fd_fdstat_get")
wasi_errno_t wasi_fd_fdstat_get(wasi_fd_t fd, wasi_fdstat_t *stat);

WASI_IMPORT("fd_fdstat_set_flags")
wasi_errno_t wasi_fd_fdstat_set_flags(wasi_fd_t fd, wasi_fdflags_t flags);

WASI_IMPORT("fd_filestat_get")
wasi_errno_t wasi_fd_filestat_get(wasi_fd_t fd, wasi_filestat_t *buf);

WASI_IMPORT("fd_filestat_set_size")
wasi_errno_t wasi_fd_filestat_set_size(wasi_fd_t fd, wasi_filesize_t size);

WASI_IMPORT("fd_pread")
wasi_errno_t wasi_fd_pread(wasi_fd_t fd, const wasi_iovec_t *iovs, wasi_size_t iovs_len,
                           wasi_filesize_t offset, wasi_size_t *nread);

WASI_IMPORT("fd_prestat_get")
wasi_errno_t wasi_fd_prestat_get(wasi_fd_t fd, wasi_prestat_t *buf);

WASI_IMPORT("fd_prestat_dir_name")
wasi_errno_t wasi_fd_prestat_dir_name(wasi_fd_t fd, uint8_t *path, wasi_size_t path_len);

WASI_IMPORT("fd_pwrite")
wasi_errno_t wasi_fd_pwrite(wasi_fd_t fd, const wasi_ciovec_t *iovs, wasi_size_t iovs_len,
                            wasi_filesize_t offset, wasi_size_t *nwritten);

WASI_IMPORT("fd_read")
wasi_errno_t wasi_fd_read(wasi_fd_t fd, const wasi_iovec_t *iovs, wasi_size_t iovs_len, wasi_size_t *nread);

WASI_IMPORT("fd_readdir")
wasi_errno_t wasi_fd_readdir(wasi_fd_t fd, uint8_t *buf, wasi_size_t buf_len,
                             wasi_dircookie_t cookie, wasi_size_t *bufused);

WASI_IMPORT("fd_seek")
wasi_errno_t wasi_fd_seek(wasi_fd_t fd, wasi_filedelta_t offset, wasi_whence_t whence, wasi_filesize_t *newoffset);

WASI_IMPORT("fd_sync")
wasi_errno_t wasi_fd_sync(wasi_fd_t fd);

WASI_IMPORT("fd_tell")
wasi_errno_t wasi_fd_tell(wasi_fd_t fd, wasi_filesize_t *offset);

WASI_IMPORT("fd_write")
wasi_errno_t wasi_fd_write(wasi_fd_t fd, const wasi_ciovec_t *iovs, wasi_size_t iovs_len, wasi_size_t *nwritten);

WASI_IMPORT("path_create_directory")
wasi_errno_t wasi_path_create_directory(wasi_fd_t fd, const char *path, wasi_size_t path_len);

WASI_IMPORT("path_filestat_get")
wasi_errno_t wasi_path_filestat_get(wasi_fd_t fd, wasi_lookupflags_t flags, const char *path,
                                    wasi_size_t path_len, wasi_filestat_t *buf);

WASI_IMPORT("path_open")
wasi_errno_t wasi_path_open(wasi_fd_t fd, wasi_lookupflags_t dirflags, const char *path, wasi_size_t path_len,
                            wasi_oflags_t oflags, wasi_rights_t fs_rights_base, wasi_rights_t fs_rights_inheriting,
                            wasi_fdflags_t fdflags, wasi_fd_t *opened_fd);

WASI_IMPORT("path_readlink")
wasi_errno_t wasi_path_readlink(wasi_fd_t fd, const char *path, wasi_size_t path_len,
                                uint8_t *buf, wasi_size_t buf_len, wasi_size_t *bufused);

WASI_IMPORT("path_remove_directory")
wasi_errno_t wasi_path_remove_directory(wasi_fd_t fd, const char *path, wasi_size_t path_len);

WASI_IMPORT("path_rename")
wasi_errno_t wasi_path_rename(wasi_fd_t fd, const char *old_path, wasi_size_t old_path_len,
                              wasi_fd_t new_fd, const char *new_path, wasi_size_t new_path_len);

WASI_IMPORT("path_unlink_file")
wasi_errno_t wasi_path_unlink_file(wasi_fd_t fd, const char *path, wasi_size_t path_len);

WASI_IMPORT("poll_oneoff")
wasi_errno_t wasi_poll_oneoff(const uint8_t *in, uint8_t *out, wasi_size_t nsubscriptions, wasi_size_t *nevents);

WASI_IMPORT("proc_exit")
__attribute__((noreturn)) void wasi_proc_exit(uint32_t rval);

WASI_IMPORT("random_get")
wasi_errno_t wasi_random_get(void *buf, wasi_size_t buf_len);

WASI_IMPORT("sched_yield")
wasi_errno_t wasi_sched_yield(void);

extern void __charmi_wasi_init_preopens(void);
extern int *__llvm_libc_errno(void);

#endif
