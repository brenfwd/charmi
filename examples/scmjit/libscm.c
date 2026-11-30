/* A test shared object for dl/elf.charmi: a plain function, one that calls
   back into the host (scm_display, bound against the executable's symbols),
   data relocations and an initializer. */
long scm_display(long v);
static long table[3] = {10, 20, 30};
long *ptable = table;                 /* a data relocation */
long inited;
__attribute__((constructor)) static void init(void) { inited = 1000; }
long triple(long x) { return 3 * x; }
long pick(long i) { return ptable[i % 3] + inited; }
long shout(long x) { return scm_display(x * 100); }
