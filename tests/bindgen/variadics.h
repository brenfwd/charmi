/* Variadic functions keep `...` (calls are `unsafe`, spec 7.2). */
int print_all(const char *fmt, ...);
int sum_ints(int n, ...);
void log_to(int level, const char *fmt, ...);
