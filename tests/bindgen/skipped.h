/* What Charmi cannot express is skipped with a `// skipped:` comment,
   never silently: `long double`, `_Complex`, `__int128`, bitfields and
   flexible array members (a record becomes opaque), `static` and `inline`
   functions, global variables, layouts an attribute or `#pragma pack`
   changes, and every use of a skipped declaration (by value for an opaque
   record). */
long double ld_fn(long double x);
_Complex double cplx(void);
__int128 wide(void);
void takes_wide(unsigned __int128 x);

struct flags {
    unsigned a : 1;
    unsigned b : 3;
};

struct message {
    int len;
    char data[];
};

struct flags get_flags(void);
void set_flags(struct flags *f);
struct message *new_message(int len);

static int helper(int x) { return x + 1; }
inline int inl(int x) { return x; }
extern int global_counter;

#pragma pack(push, 2)
struct packed2 {
    char c;
    int i;
};
#pragma pack(pop)

struct aligned {
    int x;
} __attribute__((aligned(16)));

struct holds_flags {
    struct flags f;
    int n;
};

struct has_ld {
    long double v;
};

typedef long double real;
real get_real(void);
