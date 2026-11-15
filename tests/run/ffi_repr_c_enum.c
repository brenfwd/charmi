// C half of ffi_repr_c_enum.charmi: a C enum crosses as its integer.
#include <stdint.h>

enum shade { RED = 3, GREEN = -2, BLUE = 7 };
struct pixel { uint8_t alpha; enum shade s; };

int c_shade_value(enum shade s) { return (int)s; }
enum shade c_next(enum shade s) { return s == RED ? GREEN : s == GREEN ? BLUE : RED; }
int c_pixel_sum(struct pixel p) { return p.alpha + (int)p.s; }
struct pixel c_make_pixel(uint8_t a, enum shade s) { struct pixel p = { a, s }; return p; }
int c_small(signed char x) { return x; }
int c_read_shade(const enum shade *p) { return (int)*p; }
