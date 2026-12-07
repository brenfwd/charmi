// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
// WASI preview-1 startup (crt1.o): initializes constructors, argv, environ, and preopened directories.

#include "wasi_api.h"
#include <stdlib.h>
#include <string.h>

extern void __wasm_call_ctors(void);
extern int __main_void(void);

char **environ = NULL;

typedef struct {
  void (*fn)(void *);
  void *arg;
} atexit_entry_t;

#define MAX_ATEXIT 64
static atexit_entry_t atexit_entries[MAX_ATEXIT];
static size_t atexit_count = 0;

int __cxa_atexit(void (*fn)(void *), void *arg, void *dso_handle) {
  (void)dso_handle;
  if (!fn || atexit_count >= MAX_ATEXIT)
    return 0;
  atexit_entries[atexit_count].fn = fn;
  atexit_entries[atexit_count].arg = arg;
  atexit_count++;
  return 0;
}

int atexit(void (*fn)(void)) {
  return __cxa_atexit((void (*)(void *))fn, NULL, NULL);
}

__attribute__((noreturn)) void _exit(int status) {
  wasi_proc_exit((uint32_t)status);
}

__attribute__((noreturn)) void _Exit(int status) {
  wasi_proc_exit((uint32_t)status);
}

__attribute__((noreturn)) void exit(int status) {
  while (atexit_count > 0) {
    atexit_count--;
    if (atexit_entries[atexit_count].fn)
      atexit_entries[atexit_count].fn(atexit_entries[atexit_count].arg);
  }
  wasi_proc_exit((uint32_t)status);
}

__attribute__((noreturn)) void abort(void) {
  __builtin_trap();
}

char *getenv(const char *name) {
  if (!name || !environ)
    return NULL;
  size_t len = strlen(name);
  for (char **p = environ; *p; p++) {
    if (strncmp(*p, name, len) == 0 && (*p)[len] == '=')
      return *p + len + 1;
  }
  return NULL;
}

static void init_environ(void) {
  wasi_size_t count = 0, buf_size = 0;
  if (wasi_environ_sizes_get(&count, &buf_size) != WASI_ESUCCESS || count == 0) {
    static char *empty_env[1] = {NULL};
    environ = empty_env;
    return;
  }
  char **env = (char **)malloc(((size_t)count + 1) * sizeof(char *));
  uint8_t *buf = (uint8_t *)malloc(buf_size > 0 ? buf_size : 1);
  if (!env || !buf) {
    static char *empty_env[1] = {NULL};
    environ = empty_env;
    return;
  }
  if (wasi_environ_get((uint8_t **)env, buf) == WASI_ESUCCESS) {
    env[count] = NULL;
    environ = env;
  } else {
    env[0] = NULL;
    environ = env;
  }
}

__attribute__((export_name("_start")))
void _start(void) {
  __wasm_call_ctors();
  init_environ();
  __charmi_wasi_init_preopens();

  int rc = __main_void();
  if (rc != 0)
    exit(rc);
  // Run atexit handlers on clean return too (returning from _start ends cleanly with status 0).
  while (atexit_count > 0) {
    atexit_count--;
    if (atexit_entries[atexit_count].fn)
      atexit_entries[atexit_count].fn(atexit_entries[atexit_count].arg);
  }
}
