#include "point.h"

point point_scale(point p, int32_t k) {
    point r = {p.x * k, p.y * k};
    return r;
}

int32_t point_norm1(const point *p) { return (p->x < 0 ? -p->x : p->x) + (p->y < 0 ? -p->y : p->y); }

point point_of(geo_kind k) {
    point r = {(int32_t)k, (int32_t)k};
    return r;
}

#include "rect.h"

int32_t rect_area(struct rect r) { return r.w * r.h; }
