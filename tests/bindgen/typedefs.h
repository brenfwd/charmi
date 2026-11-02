/* Typedefs: aliases (`pub const X = T`), chains, a data-pointer typedef
   (expanded at each use, so the position decides nullability), a function
   pointer typedef, an array typedef, and typedefs naming their own tag. */
typedef unsigned int u_int;
typedef u_int count_t;
typedef count_t total_t;

typedef struct point { int x, y; } point_t;
typedef struct point point;

typedef point_t *point_ptr;
typedef int vec3[3];

typedef int (*binop)(int, int);

total_t count(point_ptr p, vec3 v, binop f);
point_ptr locate(total_t n);

struct shape {
    point_ptr corner;
    vec3 normal;
    binop combine;
};
