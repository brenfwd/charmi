/* Review regressions of phase 6b (decisions D-340), bound at test time by
   bindgen_regress.charmi: a struct reached through its own typedef, a
   callback typedef naming its struct, a K&R declaration before its
   prototype, `_Nonnull` element pointers behind a nullable one, `const`
   through an array typedef, a forward-declared enum behind a pointer, an
   empty struct behind a pointer, and an `__asm__`-labelled function
   (skipped). */
typedef struct node node_t;
struct node { node_t *next; int v; };
int list_sum(const node_t *head);

struct ctx;
typedef int (*cb_t)(struct ctx *c, int x);
struct ctx { cb_t cb; int v; };
int ctx_call(struct ctx *c, int x);

int knr();
int knr(int x, double y);

int * _Nonnull (*maybe_rows(int give))[3];

typedef int vec3[3];
int dot3(const vec3 a, const vec3 b);

enum later;
enum later *later_make(int v);
int later_get(const enum later *p);
void later_free(enum later *p);

struct empty {};
struct empty *empty_the(void);
int empty_ptr(struct empty *p);

int labelled(int x) __asm__("regress_labelled_impl");

#define REGRESS_NAME "regress"
#define REGRESS_WIDE L"wide"
#define REGRESS_WHERE __FILE__
