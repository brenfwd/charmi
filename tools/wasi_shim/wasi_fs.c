// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
// WASI preview-1 POSIX filesystem, preopen path resolution, clocks, and OS calls.

#include "wasi_api.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

static int set_errno_ret(wasi_errno_t err) {
  if (err == WASI_ESUCCESS)
    return 0;
  *__llvm_libc_errno() = (int)err;
  return -1;
}

// -- Preopened directory table and path resolution -----------------------------

typedef struct {
  wasi_fd_t fd;
  char *prefix;
  size_t prefix_len;
  wasi_rights_t rights_inheriting;
} preopen_t;

#define MAX_PREOPENS 64
static preopen_t preopens[MAX_PREOPENS];
static size_t num_preopens = 0;

static char cwd_buf[4096] = ".";
static size_t cwd_len = 1;

static void strip_trailing_slashes(char *s, size_t *len) {
  while (*len > 1 && s[*len - 1] == '/') {
    (*len)--;
    s[*len] = '\0';
  }
}

void __charmi_wasi_init_preopens(void) {
  num_preopens = 0;
  for (wasi_fd_t fd = 3; num_preopens < MAX_PREOPENS; fd++) {
    wasi_prestat_t ps;
    wasi_errno_t e = wasi_fd_prestat_get(fd, &ps);
    if (e != WASI_ESUCCESS)
      break;
    if (ps.tag != WASI_PRESTAT_DIR)
      continue;
    char *name = (char *)malloc((size_t)ps.pr_name_len + 1);
    if (!name)
      break;
    if (wasi_fd_prestat_dir_name(fd, (uint8_t *)name, ps.pr_name_len) != WASI_ESUCCESS) {
      free(name);
      continue;
    }
    name[ps.pr_name_len] = '\0';
    size_t nlen = ps.pr_name_len;
    while (nlen > 0 && name[nlen - 1] == '\0')
      nlen--;
    strip_trailing_slashes(name, &nlen);
    wasi_fdstat_t st;
    wasi_rights_t inh = WASI_RIGHT_ALL;
    if (wasi_fd_fdstat_get(fd, &st) == WASI_ESUCCESS)
      inh = st.fs_rights_inheriting;
    preopens[num_preopens].fd = fd;
    preopens[num_preopens].prefix = name;
    preopens[num_preopens].prefix_len = nlen;
    preopens[num_preopens].rights_inheriting = inh;
    num_preopens++;
  }
}

// Normalize a path into `out` (collapsing `//`, `.`, and `..` segments).
static int normalize_path(const char *in, char *out, size_t out_cap) {
  int is_abs = (in[0] == '/');
  size_t olen = 0;
  const char *segs[256];
  size_t slens[256];
  size_t nsegs = 0;

  const char *p = in;
  while (*p) {
    while (*p == '/')
      p++;
    if (!*p)
      break;
    const char *start = p;
    while (*p && *p != '/')
      p++;
    size_t len = (size_t)(p - start);
    if (len == 1 && start[0] == '.')
      continue;
    if (len == 2 && start[0] == '.' && start[1] == '.') {
      if (nsegs > 0 && !(slens[nsegs - 1] == 2 && segs[nsegs - 1][0] == '.' && segs[nsegs - 1][1] == '.')) {
        nsegs--;
      } else if (!is_abs && nsegs < 256) {
        segs[nsegs] = start;
        slens[nsegs] = len;
        nsegs++;
      }
      continue;
    }
    if (nsegs >= 256)
      return -1;
    segs[nsegs] = start;
    slens[nsegs] = len;
    nsegs++;
  }

  if (is_abs) {
    if (olen + 1 >= out_cap)
      return -1;
    out[olen++] = '/';
  }
  for (size_t i = 0; i < nsegs; i++) {
    if (i > 0) {
      if (olen + 1 >= out_cap)
        return -1;
      out[olen++] = '/';
    }
    if (olen + slens[i] >= out_cap)
      return -1;
    memcpy(out + olen, segs[i], slens[i]);
    olen += slens[i];
  }
  if (olen == 0) {
    if (out_cap < 2)
      return -1;
    out[olen++] = '.';
  }
  out[olen] = '\0';
  return (int)olen;
}

static int resolve_path(const char *path, wasi_fd_t *out_fd, wasi_rights_t *out_inh,
                        char *rel_buf, size_t rel_cap, size_t *rel_len) {
  if (!path || path[0] == '\0') {
    *__llvm_libc_errno() = WASI_ENOENT;
    return -1;
  }

  // Combine with cwd if relative and cwd is not ".".
  char combined[4096];
  const char *full = path;
  if (path[0] != '/' && !(cwd_len == 1 && cwd_buf[0] == '.')) {
    size_t plen = strlen(path);
    if (cwd_len + 1 + plen >= sizeof(combined)) {
      *__llvm_libc_errno() = WASI_ENAMETOOLONG;
      return -1;
    }
    memcpy(combined, cwd_buf, cwd_len);
    combined[cwd_len] = '/';
    memcpy(combined + cwd_len + 1, path, plen + 1);
    full = combined;
  }

  char norm[4096];
  int nlen_i = normalize_path(full, norm, sizeof(norm));
  if (nlen_i < 0) {
    *__llvm_libc_errno() = WASI_ENAMETOOLONG;
    return -1;
  }
  size_t nlen = (size_t)nlen_i;

  // Find longest matching preopen prefix.
  size_t best = (size_t)-1;
  size_t best_match_len = 0;
  int best_is_dot = 0;

  for (size_t i = 0; i < num_preopens; i++) {
    const char *pre = preopens[i].prefix;
    size_t plen = preopens[i].prefix_len;

    if (norm[0] == '/') {
      if (pre[0] != '/')
        continue;
      if (plen == 1 && pre[0] == '/') {
        if (best == (size_t)-1 || 1 > best_match_len) {
          best = i;
          best_match_len = 1;
          best_is_dot = 0;
        }
      } else if (nlen >= plen && memcmp(norm, pre, plen) == 0 && (nlen == plen || norm[plen] == '/')) {
        if (best == (size_t)-1 || plen > best_match_len) {
          best = i;
          best_match_len = plen;
          best_is_dot = 0;
        }
      }
    } else {
      if (plen == 1 && pre[0] == '.') {
        if (best == (size_t)-1) {
          best = i;
          best_match_len = 0;
          best_is_dot = 1;
        }
      } else if (pre[0] != '/' && nlen >= plen && memcmp(norm, pre, plen) == 0 &&
                 (nlen == plen || norm[plen] == '/')) {
        if (best == (size_t)-1 || best_is_dot || plen > best_match_len) {
          best = i;
          best_match_len = plen;
          best_is_dot = 0;
        }
      }
    }
  }

  // Fallback: a relative path with no "." preopen tries the "/" preopen.
  if (best == (size_t)-1 && norm[0] != '/') {
    for (size_t i = 0; i < num_preopens; i++) {
      if (preopens[i].prefix_len == 1 && preopens[i].prefix[0] == '/') {
        best = i;
        best_match_len = 0;
        best_is_dot = 1;
        break;
      }
    }
  }

  // An absolute path under no preopen resolves inside the "." preopen (the host's root view is the module's
  // working directory), so `stat("/")` names it instead of failing with ENOENT.
  if (best == (size_t)-1 && norm[0] == '/') {
    for (size_t i = 0; i < num_preopens; i++) {
      if (preopens[i].prefix_len == 1 && preopens[i].prefix[0] == '.') {
        best = i;
        best_match_len = 0;
        break;
      }
    }
  }

  if (best == (size_t)-1) {
    *__llvm_libc_errno() = WASI_ENOENT;
    return -1;
  }

  const char *sub = norm + best_match_len;
  while (*sub == '/')
    sub++;
  size_t slen = strlen(sub);
  if (slen == 0) {
    sub = ".";
    slen = 1;
  }
  if (slen >= rel_cap) {
    *__llvm_libc_errno() = WASI_ENAMETOOLONG;
    return -1;
  }
  memcpy(rel_buf, sub, slen + 1);
  *out_fd = preopens[best].fd;
  if (out_inh)
    *out_inh = preopens[best].rights_inheriting;
  *rel_len = slen;
  return 0;
}

// -- Stat conversion -----------------------------------------------------------

static mode_t filetype_to_mode(wasi_filetype_t ft) {
  switch (ft) {
  case WASI_FILETYPE_BLOCK_DEVICE:     return S_IFBLK | 0666;
  case WASI_FILETYPE_CHARACTER_DEVICE: return S_IFCHR | 0666;
  case WASI_FILETYPE_DIRECTORY:        return S_IFDIR | 0777;
  case WASI_FILETYPE_REGULAR_FILE:     return S_IFREG | 0666;
  case WASI_FILETYPE_SOCKET_DGRAM:
  case WASI_FILETYPE_SOCKET_STREAM:    return S_IFSOCK | 0666;
  case WASI_FILETYPE_SYMBOLIC_LINK:    return S_IFLNK | 0777;
  default:                             return 0;
  }
}

static void fill_stat(struct stat *st, const wasi_filestat_t *ws) {
  memset(st, 0, sizeof(*st));
  st->st_dev = ws->dev;
  st->st_ino = ws->ino;
  st->st_nlink = ws->nlink;
  st->st_mode = filetype_to_mode(ws->filetype);
  st->st_size = (off_t)ws->size;
  st->st_blksize = 4096;
  st->st_blocks = (blkcnt_t)((ws->size + 511ULL) / 512ULL);
  st->st_atim.tv_sec = (time_t)(ws->atim / 1000000000ULL);
  st->st_atim.tv_nsec = (long)(ws->atim % 1000000000ULL);
  st->st_mtim.tv_sec = (time_t)(ws->mtim / 1000000000ULL);
  st->st_mtim.tv_nsec = (long)(ws->mtim % 1000000000ULL);
  st->st_ctim.tv_sec = (time_t)(ws->ctim / 1000000000ULL);
  st->st_ctim.tv_nsec = (long)(ws->ctim % 1000000000ULL);
}

// -- POSIX File & Path Operations ----------------------------------------------

int openat(int dirfd, const char *path, int flags, ...) {
  wasi_fd_t base_fd;
  wasi_rights_t inh = WASI_RIGHT_ALL;
  char rel[4096];
  size_t rlen = 0;

  if (dirfd == AT_FDCWD || (path && path[0] == '/')) {
    if (resolve_path(path, &base_fd, &inh, rel, sizeof(rel), &rlen) < 0)
      return -1;
  } else {
    base_fd = (wasi_fd_t)dirfd;
    wasi_fdstat_t st;
    if (wasi_fd_fdstat_get(base_fd, &st) == WASI_ESUCCESS)
      inh = st.fs_rights_inheriting;
    rlen = strlen(path);
    if (rlen >= sizeof(rel)) {
      *__llvm_libc_errno() = WASI_ENAMETOOLONG;
      return -1;
    }
    memcpy(rel, path, rlen + 1);
  }

  wasi_oflags_t oflags = 0;
  if (flags & O_CREAT) oflags |= WASI_OFLAGS_CREAT;
  if (flags & O_DIRECTORY) oflags |= WASI_OFLAGS_DIRECTORY;
  if (flags & O_EXCL) oflags |= WASI_OFLAGS_EXCL;
  if (flags & O_TRUNC) oflags |= WASI_OFLAGS_TRUNC;

  wasi_fdflags_t fdflags = 0;
  if (flags & O_APPEND) fdflags |= WASI_FDFLAGS_APPEND;
  if (flags & O_NONBLOCK) fdflags |= WASI_FDFLAGS_NONBLOCK;

  wasi_lookupflags_t lflags = (flags & O_NOFOLLOW) ? 0 : WASI_LOOKUPFLAGS_SYMLINK_FOLLOW;

  int want_read = (flags & O_RDONLY) != 0 || ((flags & (O_RDONLY | O_WRONLY)) == 0);
  int want_write = (flags & O_WRONLY) != 0;

  // Mask requested rights by the preopened directory's inheriting rights.
  wasi_rights_t base_rights = inh;
  if (!want_read)
    base_rights &= ~(WASI_RIGHT_FD_READ | WASI_RIGHT_FD_READDIR);
  if (!want_write)
    base_rights &= ~(WASI_RIGHT_FD_WRITE | WASI_RIGHT_FD_DATASYNC | WASI_RIGHT_FD_SYNC |
                     WASI_RIGHT_FD_ALLOCATE | WASI_RIGHT_FD_FILESTAT_SET_SIZE);

  wasi_fd_t opened = 0;
  wasi_errno_t err = wasi_path_open(base_fd, lflags, rel, (wasi_size_t)rlen,
                                    oflags, base_rights, inh, fdflags, &opened);
  if (err != WASI_ESUCCESS)
    return set_errno_ret(err);
  return (int)opened;
}

int open(const char *path, int flags, ...) {
  return openat(AT_FDCWD, path, flags);
}

int close(int fd) {
  return set_errno_ret(wasi_fd_close((wasi_fd_t)fd));
}

ssize_t read(int fd, void *buf, size_t n) {
  wasi_iovec_t iov = {buf, (wasi_size_t)n};
  wasi_size_t nread = 0;
  wasi_errno_t err = wasi_fd_read((wasi_fd_t)fd, &iov, 1, &nread);
  if (err != WASI_ESUCCESS)
    return set_errno_ret(err);
  return (ssize_t)nread;
}

ssize_t write(int fd, const void *buf, size_t n) {
  wasi_ciovec_t iov = {buf, (wasi_size_t)n};
  wasi_size_t nwritten = 0;
  wasi_errno_t err = wasi_fd_write((wasi_fd_t)fd, &iov, 1, &nwritten);
  if (err != WASI_ESUCCESS)
    return set_errno_ret(err);
  return (ssize_t)nwritten;
}

ssize_t pread(int fd, void *buf, size_t n, off_t off) {
  if (off < 0)
    return set_errno_ret(WASI_EINVAL);
  wasi_iovec_t iov = {buf, (wasi_size_t)n};
  wasi_size_t nread = 0;
  wasi_errno_t err = wasi_fd_pread((wasi_fd_t)fd, &iov, 1, (wasi_filesize_t)off, &nread);
  if (err != WASI_ESUCCESS)
    return set_errno_ret(err);
  return (ssize_t)nread;
}

ssize_t pwrite(int fd, const void *buf, size_t n, off_t off) {
  if (off < 0)
    return set_errno_ret(WASI_EINVAL);
  wasi_ciovec_t iov = {buf, (wasi_size_t)n};
  wasi_size_t nwritten = 0;
  wasi_errno_t err = wasi_fd_pwrite((wasi_fd_t)fd, &iov, 1, (wasi_filesize_t)off, &nwritten);
  if (err != WASI_ESUCCESS)
    return set_errno_ret(err);
  return (ssize_t)nwritten;
}

off_t lseek(int fd, off_t off, int whence) {
  wasi_whence_t w;
  if (whence == SEEK_SET) w = WASI_WHENCE_SET;
  else if (whence == SEEK_CUR) w = WASI_WHENCE_CUR;
  else if (whence == SEEK_END) w = WASI_WHENCE_END;
  else return (off_t)set_errno_ret(WASI_EINVAL);
  wasi_filesize_t pos = 0;
  wasi_errno_t err = wasi_fd_seek((wasi_fd_t)fd, (wasi_filedelta_t)off, w, &pos);
  if (err != WASI_ESUCCESS)
    return (off_t)set_errno_ret(err);
  return (off_t)pos;
}

int fsync(int fd) {
  return set_errno_ret(wasi_fd_sync((wasi_fd_t)fd));
}

int fdatasync(int fd) {
  return set_errno_ret(wasi_fd_datasync((wasi_fd_t)fd));
}

int ftruncate(int fd, off_t len) {
  if (len < 0)
    return set_errno_ret(WASI_EINVAL);
  return set_errno_ret(wasi_fd_filestat_set_size((wasi_fd_t)fd, (wasi_filesize_t)len));
}

int fstat(int fd, struct stat *st) {
  wasi_filestat_t ws;
  wasi_errno_t err = wasi_fd_filestat_get((wasi_fd_t)fd, &ws);
  if (err != WASI_ESUCCESS)
    return set_errno_ret(err);
  fill_stat(st, &ws);
  return 0;
}

static int stat_impl(const char *path, struct stat *st, wasi_lookupflags_t lflags) {
  wasi_fd_t base_fd;
  char rel[4096];
  size_t rlen = 0;
  if (resolve_path(path, &base_fd, NULL, rel, sizeof(rel), &rlen) < 0)
    return -1;
  wasi_filestat_t ws;
  wasi_errno_t err = wasi_path_filestat_get(base_fd, lflags, rel, (wasi_size_t)rlen, &ws);
  if (err != WASI_ESUCCESS)
    return set_errno_ret(err);
  fill_stat(st, &ws);
  return 0;
}

int stat(const char *path, struct stat *st) {
  return stat_impl(path, st, WASI_LOOKUPFLAGS_SYMLINK_FOLLOW);
}

int lstat(const char *path, struct stat *st) {
  return stat_impl(path, st, 0);
}

int mkdir(const char *path, mode_t mode) {
  (void)mode;
  wasi_fd_t base_fd;
  char rel[4096];
  size_t rlen = 0;
  if (resolve_path(path, &base_fd, NULL, rel, sizeof(rel), &rlen) < 0)
    return -1;
  return set_errno_ret(wasi_path_create_directory(base_fd, rel, (wasi_size_t)rlen));
}

int rmdir(const char *path) {
  wasi_fd_t base_fd;
  char rel[4096];
  size_t rlen = 0;
  if (resolve_path(path, &base_fd, NULL, rel, sizeof(rel), &rlen) < 0)
    return -1;
  return set_errno_ret(wasi_path_remove_directory(base_fd, rel, (wasi_size_t)rlen));
}

int unlink(const char *path) {
  wasi_fd_t base_fd;
  char rel[4096];
  size_t rlen = 0;
  if (resolve_path(path, &base_fd, NULL, rel, sizeof(rel), &rlen) < 0)
    return -1;
  return set_errno_ret(wasi_path_unlink_file(base_fd, rel, (wasi_size_t)rlen));
}

int rename(const char *old_path, const char *new_path) {
  wasi_fd_t old_fd, new_fd;
  char old_rel[4096], new_rel[4096];
  size_t old_len = 0, new_len = 0;
  if (resolve_path(old_path, &old_fd, NULL, old_rel, sizeof(old_rel), &old_len) < 0)
    return -1;
  if (resolve_path(new_path, &new_fd, NULL, new_rel, sizeof(new_rel), &new_len) < 0)
    return -1;
  return set_errno_ret(wasi_path_rename(old_fd, old_rel, (wasi_size_t)old_len,
                                        new_fd, new_rel, (wasi_size_t)new_len));
}

ssize_t readlink(const char *path, char *buf, size_t size) {
  wasi_fd_t base_fd;
  char rel[4096];
  size_t rlen = 0;
  if (resolve_path(path, &base_fd, NULL, rel, sizeof(rel), &rlen) < 0)
    return -1;
  wasi_size_t used = 0;
  wasi_errno_t err = wasi_path_readlink(base_fd, rel, (wasi_size_t)rlen,
                                        (uint8_t *)buf, (wasi_size_t)size, &used);
  if (err != WASI_ESUCCESS)
    return set_errno_ret(err);
  return (ssize_t)used;
}

int link(const char *from, const char *to) {
  (void)from;
  (void)to;
  return set_errno_ret(WASI_ENOSYS);
}

int access(const char *path, int mode) {
  (void)mode;
  struct stat st;
  return stat(path, &st);
}

int chmod(const char *path, mode_t mode) {
  (void)path;
  (void)mode;
  return 0;
}

int flock(int fd, int op) {
  (void)fd;
  (void)op;
  return set_errno_ret(WASI_ENOSYS);
}

int fcntl(int fd, int cmd, ...) {
  if (cmd == F_GETFL) {
    wasi_fdstat_t st;
    wasi_errno_t err = wasi_fd_fdstat_get((wasi_fd_t)fd, &st);
    if (err != WASI_ESUCCESS)
      return set_errno_ret(err);
    int r = (int)st.fs_flags;
    if (st.fs_rights_base & WASI_RIGHT_FD_READ) r |= O_RDONLY;
    if (st.fs_rights_base & WASI_RIGHT_FD_WRITE) r |= O_WRONLY;
    return r;
  }
  if (cmd == F_SETFL) {
    va_list ap;
    va_start(ap, cmd);
    int flags = va_arg(ap, int);
    va_end(ap);
    wasi_fdflags_t f = 0;
    if (flags & O_APPEND) f |= WASI_FDFLAGS_APPEND;
    if (flags & O_NONBLOCK) f |= WASI_FDFLAGS_NONBLOCK;
    return set_errno_ret(wasi_fd_fdstat_set_flags((wasi_fd_t)fd, f));
  }
  return set_errno_ret(WASI_EINVAL);
}

int isatty(int fd) {
  wasi_fdstat_t st;
  wasi_errno_t err = wasi_fd_fdstat_get((wasi_fd_t)fd, &st);
  if (err != WASI_ESUCCESS) {
    *__llvm_libc_errno() = (int)err;
    return 0;
  }
  if (st.fs_filetype == WASI_FILETYPE_CHARACTER_DEVICE)
    return 1;
  *__llvm_libc_errno() = WASI_EINVAL;
  return 0;
}

char *getcwd(char *buf, size_t size) {
  if (!buf || size == 0) {
    *__llvm_libc_errno() = WASI_EINVAL;
    return NULL;
  }
  const char *src = (cwd_len == 1 && cwd_buf[0] == '.') ? "/" : cwd_buf;
  size_t slen = strlen(src);
  if (slen + 1 > size) {
    *__llvm_libc_errno() = WASI_ERANGE;
    return NULL;
  }
  memcpy(buf, src, slen + 1);
  return buf;
}

int chdir(const char *path) {
  struct stat st;
  if (stat(path, &st) < 0)
    return -1;
  if (!S_ISDIR(st.st_mode))
    return set_errno_ret(WASI_ENOTDIR);

  char combined[4096];
  const char *full = path;
  if (path[0] != '/' && !(cwd_len == 1 && cwd_buf[0] == '.')) {
    size_t plen = strlen(path);
    if (cwd_len + 1 + plen >= sizeof(combined))
      return set_errno_ret(WASI_ENAMETOOLONG);
    memcpy(combined, cwd_buf, cwd_len);
    combined[cwd_len] = '/';
    memcpy(combined + cwd_len + 1, path, plen + 1);
    full = combined;
  }
  char norm[4096];
  int n = normalize_path(full, norm, sizeof(norm));
  if (n < 0)
    return set_errno_ret(WASI_ENAMETOOLONG);
  memcpy(cwd_buf, norm, (size_t)n + 1);
  cwd_len = (size_t)n;
  return 0;
}

// -- Directory iteration (opendir / readdir / closedir) ------------------------

#define DIR_BUF_SIZE 4096

struct __dirstream {
  int fd;
  wasi_dircookie_t cookie;
  size_t buf_pos;
  size_t buf_used;
  uint8_t buf[DIR_BUF_SIZE];
  struct dirent *entry;
  size_t entry_cap;
};

DIR *fdopendir(int fd) {
  struct stat st;
  if (fstat(fd, &st) < 0)
    return NULL;
  if (!S_ISDIR(st.st_mode)) {
    *__llvm_libc_errno() = WASI_ENOTDIR;
    return NULL;
  }
  DIR *d = (DIR *)calloc(1, sizeof(DIR));
  if (!d)
    return NULL;
  d->fd = fd;
  return d;
}

DIR *opendir(const char *path) {
  int fd = open(path, O_RDONLY | O_DIRECTORY);
  if (fd < 0)
    return NULL;
  DIR *d = fdopendir(fd);
  if (!d)
    close(fd);
  return d;
}

struct dirent *readdir(DIR *d) {
  if (!d) {
    *__llvm_libc_errno() = WASI_EBADF;
    return NULL;
  }
  for (;;) {
    if (d->buf_pos + sizeof(wasi_dirent_t) <= d->buf_used) {
      wasi_dirent_t wd;
      memcpy(&wd, d->buf + d->buf_pos, sizeof(wd));
      size_t total = sizeof(wasi_dirent_t) + wd.d_namlen;
      if (d->buf_pos + total <= d->buf_used) {
        const char *name = (const char *)(d->buf + d->buf_pos + sizeof(wasi_dirent_t));
        d->buf_pos += total;
        d->cookie = wd.d_next;
        size_t need = sizeof(struct dirent) + wd.d_namlen + 1;
        if (need > d->entry_cap) {
          struct dirent *ne = (struct dirent *)realloc(d->entry, need);
          if (!ne)
            return NULL;
          d->entry = ne;
          d->entry_cap = need;
        }
        d->entry->d_ino = wd.d_ino;
        d->entry->d_type = wd.d_type;
        memcpy(d->entry->d_name, name, wd.d_namlen);
        d->entry->d_name[wd.d_namlen] = '\0';
        return d->entry;
      }
    }
    wasi_size_t used = 0;
    wasi_errno_t err = wasi_fd_readdir((wasi_fd_t)d->fd, d->buf, sizeof(d->buf), d->cookie, &used);
    if (err != WASI_ESUCCESS) {
      *__llvm_libc_errno() = (int)err;
      return NULL;
    }
    if (used == 0)
      return NULL;
    d->buf_pos = 0;
    d->buf_used = used;
    if (used < sizeof(wasi_dirent_t))
      return NULL;
  }
}

int closedir(DIR *d) {
  if (!d)
    return set_errno_ret(WASI_EBADF);
  int rc = close(d->fd);
  free(d->entry);
  free(d);
  return rc;
}

// -- Clocks, entropy, and OS queries -------------------------------------------

uint16_t __wasi_clock_time_get(uint32_t id, uint64_t precision, uint64_t *out) {
  return wasi_clock_time_get(id, precision, out);
}

uint16_t __wasi_poll_oneoff(const uint8_t *subs, uint8_t *events, size_t n, uint32_t *got) {
  return wasi_poll_oneoff(subs, events, (wasi_size_t)n, got);
}

int clock_gettime(clockid_t clock_id, struct timespec *tp) {
  if (!tp)
    return set_errno_ret(WASI_EINVAL);
  wasi_timestamp_t ns = 0;
  wasi_errno_t err = wasi_clock_time_get((wasi_clockid_t)clock_id, 1, &ns);
  if (err != WASI_ESUCCESS)
    return set_errno_ret(err);
  tp->tv_sec = (time_t)(ns / 1000000000ULL);
  tp->tv_nsec = (long)(ns % 1000000000ULL);
  return 0;
}

time_t time(time_t *tloc) {
  struct timespec ts;
  if (clock_gettime(CLOCK_REALTIME, &ts) < 0)
    return (time_t)-1;
  if (tloc)
    *tloc = ts.tv_sec;
  return ts.tv_sec;
}

int gettimeofday(struct timeval *tv, void *tz) {
  (void)tz;
  if (!tv)
    return 0;
  struct timespec ts;
  if (clock_gettime(CLOCK_REALTIME, &ts) < 0)
    return -1;
  tv->tv_sec = ts.tv_sec;
  tv->tv_usec = (suseconds_t)(ts.tv_nsec / 1000);
  return 0;
}

int getentropy(void *buf, size_t len) {
  if (len > 256)
    return set_errno_ret(WASI_EIO);
  return set_errno_ret(wasi_random_get(buf, (wasi_size_t)len));
}

int sched_yield(void) {
  return set_errno_ret(wasi_sched_yield());
}

long sysconf(int name) {
  switch (name) {
  case _SC_NPROCESSORS_ONLN: return 1;
  case _SC_PAGESIZE:         return 65536;
  case _SC_THREAD_STACK_MIN: return 65536;
  default:
    *__llvm_libc_errno() = WASI_EINVAL;
    return -1;
  }
}

uid_t getuid(void) { return 0; }
pid_t getpid(void) { return 1; }
