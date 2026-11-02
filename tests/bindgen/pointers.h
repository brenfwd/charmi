/* Pointers: `const T *` is `*T`, else `*mut T`; parameters non-null,
   results and fields nullable unless `_Nonnull`; `void *` is a byte
   pointer; arrays decay in parameters and stay arrays in fields; pointers
   to pointers keep each level's constness. */
struct buf {
    const char *name;
    char *data;
    void *user;
    const void *frozen;
    int * _Nonnull always;
    int grid[2][3];
    char **lines;
};

int *find(const int *xs, int n, int key);
int * _Nonnull first(int *xs);
const char *version(void);
void *alloc(unsigned long n);
void release(void *p);
int sum(const int xs[4], int ys[]);
void argv_like(int argc, char **argv, const char *const *names);
struct buf *buf_of(struct buf *b);
