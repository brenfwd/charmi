// C side of export_replace_libc.charmi: these calls of the C library's `rand`
// link to the Charmi program's `@export("rand", replace_libc)`.
#include <stdio.h>
#include <stdlib.h>

void c_rolls(void) {
    printf("c: %d %d\n", rand(), rand());
    fflush(stdout);
}
