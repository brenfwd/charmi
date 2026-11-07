/* A C library for tests/c_malloc/leak.charmi (phase 7g, decisions D-512):
   it allocates through the C names, which `--c-malloc=charmi` serves. */
typedef unsigned long size_t;
void *malloc(size_t n);
void free(void *p);

static void *kept[64];

/* Allocates `n` blocks of 32 bytes and keeps them (a leak at exit). */
void c_leak(int n) {
    for (int i = 0; i < n && i < 64; i++)
        kept[i] = malloc(32);
}

/* `n` balanced malloc/free pairs. */
void c_balanced(int n) {
    for (int i = 0; i < n; i++) {
        void *p = malloc(100);
        free(p);
    }
}
