#include <stdlib.h>
#include "bindgen_regress.h"

int list_sum(const node_t *head) {
    int s = 0;
    for (; head != NULL; head = head->next) s += head->v;
    return s;
}

int ctx_call(struct ctx *c, int x) { return c->cb ? c->cb(c, x) : -1; }

int knr(int x, double y) { return x * 10 + (int)(y * 2); }

static int row_a = 1, row_b = 2, row_c = 3;
static int *rows_store[3] = {&row_a, &row_b, &row_c};

int *(*maybe_rows(int give))[3] { return give ? &rows_store : NULL; }

int dot3(const vec3 a, const vec3 b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }

enum later { LATER_ZERO };
enum later *later_make(int v) {
    int *p = malloc(sizeof(int));
    if (p != NULL) *p = v;
    return (enum later *)p;
}
int later_get(const enum later *p) { return *(const int *)p; }
void later_free(enum later *p) { free(p); }

static struct empty the_empty;
struct empty *empty_the(void) { return &the_empty; }
int empty_ptr(struct empty *p) { return p != NULL; }

int regress_labelled_impl(int x) { return x + 1; }
