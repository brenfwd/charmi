/* Identifiers that are Charmi keywords or built-in names get a trailing
   `_` (in a `// renamed:` comment); a tag that clashes with an ordinary
   identifier is renamed; an extern whose name would need renaming is
   skipped (its Charmi name is its C symbol). */
struct type {
    int fn;
    int match;
    int loop;
};

struct stat {
    int size;
};
int stat(const char *path, struct stat *st);

typedef int u8;
typedef unsigned char None;

int defer(int x);
int use_keywords(int type, int in, int as, int let);
struct type make_type(u8 v, None n);

#define var 3
#define Some 4
