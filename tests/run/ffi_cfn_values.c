// C side of ffi_cfn_values.charmi (phase 6a review, D-339): C function
// pointers passed through `...`, handed out as `void *` (as `dlsym` does),
// and a callback that allocates through std, called on a thread C creates.
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>

// `fflush(stdout)`, not `fflush(NULL)`: LLVM-libc's `fflush(NULL)` crashes
// (a static build, measured 2026-11-03, D-455).
int32_t c_flush_stdout(void) { return fflush(stdout); }

typedef int32_t (*op_t)(int32_t);

int32_t c_apply_va(int32_t n, ...) {
    va_list ap;
    int32_t total = 0;
    va_start(ap, n);
    for (int32_t i = 0; i < n; i++) {
        op_t f = va_arg(ap, op_t);
        total += f ? f(i + 1) : 1000;
    }
    va_end(ap);
    return total;
}

static int32_t c_triple(int32_t x) { return 3 * x; }
void *c_lookup(void) { return (void *)c_triple; }

static op_t thread_cb;
static int32_t thread_out;
static void *worker(void *arg) {
    (void)arg;
    thread_out = thread_cb(50);
    return NULL;
}
int32_t c_on_thread(op_t cb) {
    pthread_t t;
    thread_cb = cb;
    if (pthread_create(&t, NULL, worker, NULL) != 0) return -1;
    pthread_join(t, NULL);
    return thread_out;
}
