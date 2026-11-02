/* Review regressions of phase 6b (decisions D-340): shapes common in real
   headers that once generated bindings failing `charmi0 check`, linking
   the wrong symbol, or crashing bindgen. */

/* A struct reached through its own typedef, and a callback typedef naming
   its struct: each typedef is written after the struct (no T018). */
typedef struct node node_t;
struct node { node_t *next; int v; };
struct ctx;
typedef void (*cb_t)(struct ctx *c);
struct ctx { cb_t cb; int v; };

/* An `__asm__` label names another symbol: skipped, never bound by its C
   name (glibc's __REDIRECT). */
int labelled(int x) __asm__("other_symbol");

/* A K&R declaration first, then the prototype clang merges: the prototype. */
int knr();
int knr(int x, double y);

/* `_Nonnull` on the element pointers, not on the outer pointer. */
struct grid { int * _Nonnull (*rows)[3]; int * _Nonnull ok; int * _Nullable maybe; };
int * _Nonnull (*get_rows(void))[3];
int * _Nonnull get_ok(void);

/* Wide, UTF-16 and NUL-holding strings, `__FILE__`-like macros, a non-UTF-8
   string: skipped. */
#define WIDE L"ab"
#define U16 u"ab"
#define HAS_NUL "a\0b"
#define NARROW "ab"
#define MYFILE __FILE__
#define MYLINE __LINE__
#define VIA_FILE MYFILE
#define LATIN "\xe9"

/* A typedef's `aligned(N)` changes a field's alignment: opaque. */
typedef int a16 __attribute__((aligned(16)));
typedef long long ll4 __attribute__((aligned(4)));
struct over { char c; a16 x; };
struct under { int a; ll4 b; };

/* GNU C's empty struct by value: opaque, its by-value uses skipped. */
struct empty {};
struct holds_empty { int a; struct empty e; int b; };
int take_empty(int x, struct empty e);
struct empty give_empty(void);
void empty_ptr(struct empty *p);

/* C identifiers that are not Charmi identifiers. */
int dollar$fn(int x);
struct with$dollar { int a$b; };

/* `_Float16` (a type kind the libclang bindings do not know). */
_Float16 half(_Float16 x);

/* `const` through an array typedef parameter. */
typedef int vec3[3];
int dot3(const vec3 a, const int b[3], vec3 c);

/* A forward-declared enum: opaque, usable behind pointers. */
enum later;
void takes_later(enum later *p);
