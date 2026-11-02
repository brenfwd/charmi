/* Function pointers are `?extern "c" fn(..) R`: a callback's parameters are
   what C hands to Charmi (nullable pointers), its result what Charmi hands
   back (non-null); variadic ones keep `...`. */
typedef void (*callback)(void *ctx, const char *msg);
typedef int (*logger)(const char *fmt, ...);
typedef int (*(*factory)(int))(int);

struct ops {
    int (*open)(const char *path, int flags);
    void (*close)(int fd);
    callback on_event;
};

void subscribe(callback cb, void *ctx);
logger get_logger(void);
int apply(int (*f)(int, int), int a, int b);
factory make_factory(void);
