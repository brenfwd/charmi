/* Structs: self-referential, mutually recursive through pointers, nested
   named, anonymous nested (`Parent_field`, `Parent_anonN`), packed,
   opaque, arrays, and a typedef naming its own tag. */
struct node {
    struct node *next;
    int value;
};

struct a;
struct b {
    struct a *peer;
    int n;
};
struct a {
    struct b *peer;
    struct b inline_b;
};

struct outer {
    struct inner {
        short x;
        char tag;
    } named;
    struct {
        unsigned char lo, hi;
    } bytes;
    union {
        int i;
        float f;
    };
    struct {
        double d;
    };
    long tail[3];
};

struct __attribute__((packed)) wire {
    unsigned char kind;
    unsigned int len;
    unsigned short crc;
};

struct handle;
struct handle *open_handle(int id);
void close_handle(struct handle *h);

typedef struct same { int v; } same;
same make_same(int v);
struct inner first_inner(struct outer o);
