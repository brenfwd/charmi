// C side of ffi_variadic_ptr.charmi (phase 6a, D-333): a variadic C
// function reached through a pointer, and one that hands out `snprintf`.
#include <stdarg.h>
#include <stdio.h>
long c_sum(int n, ...) {
    va_list ap;
    long total = 0;
    va_start(ap, n);
    for (int i = 0; i < n; i++) total += va_arg(ap, long);
    va_end(ap);
    return total;
}
int (*c_formatter(void))(char *, size_t, const char *, ...) { return snprintf; }
