// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
// Default __main_void in libc.a: pulled in when the program defines __main_argc_argv(int, char**).

#include "wasi_api.h"
#include <stdlib.h>

extern int __main_argc_argv(int argc, char **argv);

int __main_void(void) {
  wasi_size_t argc = 0, buf_size = 0;
  char **argv = NULL;
  if (wasi_args_sizes_get(&argc, &buf_size) == WASI_ESUCCESS && argc > 0) {
    argv = (char **)malloc(((size_t)argc + 1) * sizeof(char *));
    uint8_t *buf = (uint8_t *)malloc(buf_size > 0 ? buf_size : 1);
    if (argv && buf && wasi_args_get((uint8_t **)argv, buf) == WASI_ESUCCESS) {
      argv[argc] = NULL;
    } else {
      argc = 0;
      argv = NULL;
    }
  }
  static char *empty_argv[1] = {NULL};
  return __main_argc_argv((int)argc, argv ? argv : empty_argv);
}
