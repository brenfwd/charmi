/* Bound by `charmc bindgen --pub` (phase 6b, decisions D-340) into
   vendor/src/geo/point.charmi, a path dependency of the package;
   tests/unit/test_bindgen.py checks it is up to date.  A header is
   bound once per program: two bindings of a function conflict (F0105). */
#include <stdint.h>

#define GEO_DIM 2

typedef struct point {
    int32_t x, y;
} point;

typedef enum { GEO_ORIGIN = 0, GEO_UNIT = 1 } geo_kind;

point point_scale(point p, int32_t k);
int32_t point_norm1(const point *p);
point point_of(geo_kind k);
