/* A small C library that tests/run/bindgen_clib.charmi binds at test time
   with `charmi0 bindgen` (phase 6b, decisions D-340): structs by value, an
   opaque handle, a callback, an enum, macros, an anonymous union and
   struct, a variadic function and an inline one (skipped). */
#include <stddef.h>
#include <stdint.h>

#define CLIB_NAME_LEN 16
#define CLIB_VERSION "clib 1.0"
#define CLIB_SCALE 2.5
#define CLIB_MAX(a, b) ((a) > (b) ? (a) : (b))

typedef enum clib_shape { CLIB_CIRCLE = 1, CLIB_SQUARE = 2, CLIB_TRI = 7 } clib_shape;

typedef struct clib_vec2 {
    double x;
    double y;
} clib_vec2;

struct clib_item {
    char name[CLIB_NAME_LEN];
    clib_shape shape;
    uint8_t flags;
    clib_vec2 at;
    union {
        int32_t i;
        float f;
    } value;
    struct {
        uint16_t lo, hi;
    } range;
};

/* Called once per item; a nonzero result stops the walk. */
typedef int32_t (*clib_visit)(void *ctx, const struct clib_item *item);

struct clib_bag; /* opaque: only clib.c knows its layout */

clib_vec2 clib_add(clib_vec2 a, clib_vec2 b);
double clib_dot(clib_vec2 a, clib_vec2 b);
struct clib_item clib_make(const char *name, clib_shape shape, int32_t v);
struct clib_bag *clib_bag_new(size_t cap);
int clib_bag_push(struct clib_bag *bag, const struct clib_item *item); /* 0, or -1 when full */
size_t clib_bag_len(const struct clib_bag *bag);
int32_t clib_bag_each(struct clib_bag *bag, clib_visit visit, void *ctx);
void clib_bag_free(struct clib_bag *bag);
int clib_sum(int n, ...);
static inline int clib_twice(int x) { return 2 * x; }
