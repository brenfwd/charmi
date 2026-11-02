#include <stdarg.h>
#include <stdlib.h>
#include <string.h>

#include "bindgen_clib.h"

struct clib_bag {
    size_t len, cap;
    struct clib_item items[];
};

clib_vec2 clib_add(clib_vec2 a, clib_vec2 b) {
    clib_vec2 r = {a.x + b.x, a.y + b.y};
    return r;
}

double clib_dot(clib_vec2 a, clib_vec2 b) { return a.x * b.x + a.y * b.y; }

struct clib_item clib_make(const char *name, clib_shape shape, int32_t v) {
    struct clib_item it;
    memset(&it, 0, sizeof it);
    strncpy(it.name, name, CLIB_NAME_LEN - 1);
    it.shape = shape;
    it.flags = 1;
    it.at.x = v;
    it.at.y = -v;
    it.value.i = v;
    it.range.lo = 1;
    it.range.hi = (uint16_t)(v + 1);
    return it;
}

struct clib_bag *clib_bag_new(size_t cap) {
    struct clib_bag *b = malloc(sizeof(struct clib_bag) + cap * sizeof(struct clib_item));
    if (b == NULL) return NULL;
    b->len = 0;
    b->cap = cap;
    return b;
}

int clib_bag_push(struct clib_bag *bag, const struct clib_item *item) {
    if (bag->len == bag->cap) return -1;
    bag->items[bag->len++] = *item;
    return 0;
}

size_t clib_bag_len(const struct clib_bag *bag) { return bag->len; }

int32_t clib_bag_each(struct clib_bag *bag, clib_visit visit, void *ctx) {
    for (size_t i = 0; i < bag->len; i++) {
        int32_t r = visit(ctx, &bag->items[i]);
        if (r != 0) return r;
    }
    return 0;
}

void clib_bag_free(struct clib_bag *bag) { free(bag); }

int clib_sum(int n, ...) {
    va_list ap;
    va_start(ap, n);
    int s = 0;
    for (int i = 0; i < n; i++) s += va_arg(ap, int);
    va_end(ap);
    return s;
}
