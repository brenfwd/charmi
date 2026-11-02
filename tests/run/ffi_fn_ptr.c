// C side of ffi_fn_ptr.charmi (phase 6a, D-333): a C function that calls
// back, one that takes a nullable callback, one returning a C function.
#include <stddef.h>
#include <stdint.h>

typedef int32_t (*visit_fn)(void *ctx, int32_t x);
int32_t c_each(const int32_t *xs, size_t n, visit_fn f, void *ctx) {
    int32_t total = 0;
    for (size_t i = 0; i < n; i++) total += f(ctx, xs[i]);
    return total;
}
int32_t c_maybe(int32_t (*f)(int32_t), int32_t x) { return f ? f(x) : -1; }
static int32_t twice(int32_t x) { return 2 * x; }
int32_t (*c_twice(void))(int32_t) { return twice; }
int32_t (*c_none(void))(int32_t) { return NULL; }
