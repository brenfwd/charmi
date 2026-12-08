// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
#ifndef _CHARMI_WASI_UNISTD_H
#define _CHARMI_WASI_UNISTD_H

#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

#define STDIN_FILENO  0
#define STDOUT_FILENO 1
#define STDERR_FILENO 2

#ifndef SEEK_SET
#define SEEK_SET 0
#define SEEK_CUR 1
#define SEEK_END 2
#endif

#define F_OK 0
#define X_OK 1
#define W_OK 2
#define R_OK 4

#define _SC_PAGESIZE         30
#define _SC_THREAD_STACK_MIN 75
#define _SC_NPROCESSORS_ONLN 84

#ifdef __cplusplus
extern "C" {
#endif

extern char **environ;

ssize_t read(int fd, void *buf, size_t n);
ssize_t write(int fd, const void *buf, size_t n);
ssize_t pread(int fd, void *buf, size_t n, off_t off);
ssize_t pwrite(int fd, const void *buf, size_t n, off_t off);
int close(int fd);
off_t lseek(int fd, off_t off, int whence);
int fsync(int fd);
int fdatasync(int fd);
int ftruncate(int fd, off_t len);
int unlink(const char *path);
int rmdir(const char *path);
int link(const char *from, const char *to);
ssize_t readlink(const char *path, char *buf, size_t size);
int access(const char *path, int mode);
int isatty(int fd);
char *getcwd(char *buf, size_t size);
int chdir(const char *path);
int getentropy(void *buf, size_t len);
long sysconf(int name);
uid_t getuid(void);
pid_t getpid(void);
__attribute__((noreturn)) void _exit(int status);

#ifdef __cplusplus
}
#endif

#endif
