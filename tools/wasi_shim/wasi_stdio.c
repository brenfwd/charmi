// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
// Minimal FILE* stdio over POSIX fds and LLVM-libc's vsnprintf (for aws-lc and C probes).

#include "wasi_api.h"
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

struct _charmi_file {
  int fd;
  int eof;
  int err;
  int ungot;
  int has_ungot;
};

static struct _charmi_file f_stdin  = {0, 0, 0, 0, 0};
static struct _charmi_file f_stdout = {1, 0, 0, 0, 0};
static struct _charmi_file f_stderr = {2, 0, 0, 0, 0};

FILE *stdin  = (FILE *)&f_stdin;
FILE *stdout = (FILE *)&f_stdout;
FILE *stderr = (FILE *)&f_stderr;

static struct _charmi_file *as_file(FILE *f) {
  return (struct _charmi_file *)f;
}

FILE *fopen(const char *path, const char *mode) {
  if (!path || !mode)
    return NULL;
  int flags = 0;
  int plus = (strchr(mode, '+') != NULL);
  if (mode[0] == 'r') {
    flags = plus ? O_RDWR : O_RDONLY;
  } else if (mode[0] == 'w') {
    flags = (plus ? O_RDWR : O_WRONLY) | O_CREAT | O_TRUNC;
  } else if (mode[0] == 'a') {
    flags = (plus ? O_RDWR : O_WRONLY) | O_CREAT | O_APPEND;
  } else {
    *__llvm_libc_errno() = WASI_EINVAL;
    return NULL;
  }
  int fd = open(path, flags, 0666);
  if (fd < 0)
    return NULL;
  struct _charmi_file *cf = (struct _charmi_file *)calloc(1, sizeof(*cf));
  if (!cf) {
    close(fd);
    return NULL;
  }
  cf->fd = fd;
  return (FILE *)cf;
}

int fclose(FILE *f) {
  if (!f)
    return EOF;
  struct _charmi_file *cf = as_file(f);
  int rc = close(cf->fd);
  if (cf != &f_stdin && cf != &f_stdout && cf != &f_stderr)
    free(cf);
  return rc < 0 ? EOF : 0;
}

int fflush(FILE *f) {
  (void)f;
  return 0;
}

int feof(FILE *f) { return f ? as_file(f)->eof : 0; }
int ferror(FILE *f) { return f ? as_file(f)->err : 0; }
void clearerr(FILE *f) {
  if (f) {
    as_file(f)->eof = 0;
    as_file(f)->err = 0;
  }
}

int fileno(FILE *f) { return f ? as_file(f)->fd : -1; }

size_t fread(void *ptr, size_t size, size_t nmemb, FILE *f) {
  if (!f || size == 0 || nmemb == 0)
    return 0;
  struct _charmi_file *cf = as_file(f);
  size_t total = size * nmemb;
  uint8_t *out = (uint8_t *)ptr;
  size_t got = 0;
  if (cf->has_ungot) {
    out[got++] = (uint8_t)cf->ungot;
    cf->has_ungot = 0;
  }
  while (got < total) {
    ssize_t n = read(cf->fd, out + got, total - got);
    if (n < 0) {
      cf->err = 1;
      break;
    }
    if (n == 0) {
      cf->eof = 1;
      break;
    }
    got += (size_t)n;
  }
  return got / size;
}

size_t fwrite(const void *ptr, size_t size, size_t nmemb, FILE *f) {
  if (!f || size == 0 || nmemb == 0)
    return 0;
  struct _charmi_file *cf = as_file(f);
  size_t total = size * nmemb;
  const uint8_t *in = (const uint8_t *)ptr;
  size_t sent = 0;
  while (sent < total) {
    ssize_t n = write(cf->fd, in + sent, total - sent);
    if (n <= 0) {
      cf->err = 1;
      break;
    }
    sent += (size_t)n;
  }
  return sent / size;
}

int fseek(FILE *f, long offset, int whence) {
  if (!f)
    return -1;
  struct _charmi_file *cf = as_file(f);
  cf->has_ungot = 0;
  cf->eof = 0;
  return lseek(cf->fd, (off_t)offset, whence) < 0 ? -1 : 0;
}

long ftell(FILE *f) {
  if (!f)
    return -1;
  struct _charmi_file *cf = as_file(f);
  off_t pos = lseek(cf->fd, 0, SEEK_CUR);
  if (pos < 0)
    return -1;
  if (cf->has_ungot && pos > 0)
    pos--;
  return (long)pos;
}

int fgetc(FILE *f) {
  unsigned char ch = 0;
  if (fread(&ch, 1, 1, f) != 1)
    return EOF;
  return (int)ch;
}

int getc(FILE *f) { return fgetc(f); }

int ungetc(int c, FILE *f) {
  if (!f || c == EOF)
    return EOF;
  struct _charmi_file *cf = as_file(f);
  cf->ungot = (unsigned char)c;
  cf->has_ungot = 1;
  cf->eof = 0;
  return (unsigned char)c;
}

int fputc(int c, FILE *f) {
  unsigned char ch = (unsigned char)c;
  return fwrite(&ch, 1, 1, f) == 1 ? (int)ch : EOF;
}

int putc(int c, FILE *f) { return fputc(c, f); }
int putchar(int c) { return fputc(c, stdout); }

char *fgets(char *s, int size, FILE *f) {
  if (!s || size <= 0 || !f)
    return NULL;
  int i = 0;
  while (i < size - 1) {
    int c = fgetc(f);
    if (c == EOF) {
      if (i == 0)
        return NULL;
      break;
    }
    s[i++] = (char)c;
    if (c == '\n')
      break;
  }
  s[i] = '\0';
  return s;
}

int fputs(const char *s, FILE *f) {
  if (!s || !f)
    return EOF;
  size_t len = strlen(s);
  return fwrite(s, 1, len, f) == len ? 0 : EOF;
}

int puts(const char *s) {
  if (fputs(s, stdout) == EOF)
    return EOF;
  return fputc('\n', stdout) == EOF ? EOF : 0;
}

int vfprintf(FILE *f, const char *fmt, va_list ap) {
  char stack_buf[512];
  va_list ap2;
  va_copy(ap2, ap);
  int n = vsnprintf(stack_buf, sizeof(stack_buf), fmt, ap);
  if (n < 0) {
    va_end(ap2);
    return n;
  }
  if ((size_t)n < sizeof(stack_buf)) {
    va_end(ap2);
    if (n > 0 && fwrite(stack_buf, 1, (size_t)n, f) != (size_t)n)
      return -1;
    return n;
  }
  char *heap_buf = (char *)malloc((size_t)n + 1);
  if (!heap_buf) {
    va_end(ap2);
    return -1;
  }
  int n2 = vsnprintf(heap_buf, (size_t)n + 1, fmt, ap2);
  va_end(ap2);
  if (n2 > 0 && fwrite(heap_buf, 1, (size_t)n2, f) != (size_t)n2) {
    free(heap_buf);
    return -1;
  }
  free(heap_buf);
  return n2;
}

int fprintf(FILE *f, const char *fmt, ...) {
  va_list ap;
  va_start(ap, fmt);
  int n = vfprintf(f, fmt, ap);
  va_end(ap);
  return n;
}

int vprintf(const char *fmt, va_list ap) {
  return vfprintf(stdout, fmt, ap);
}

int printf(const char *fmt, ...) {
  va_list ap;
  va_start(ap, fmt);
  int n = vfprintf(stdout, fmt, ap);
  va_end(ap);
  return n;
}

void perror(const char *s) {
  if (s && *s)
    fprintf(stderr, "%s: %s\n", s, strerror(*__llvm_libc_errno()));
  else
    fprintf(stderr, "%s\n", strerror(*__llvm_libc_errno()));
}
