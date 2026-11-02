// C side of ffi_export.charmi (phase 6a, D-335, D-336): C calls `@export`
// functions directly, through a pointer, and from a thread C creates.
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>

typedef struct { int64_t a, b; double scale; } Job;
int64_t charmi_add(int64_t a, int64_t b);
Job charmi_job(Job j, uint8_t k);
int64_t charmi_depth(uint64_t n);

static void *worker(void *arg) {
    int64_t *out = arg;
    Job j = { 3, 4, 0.5 };
    Job r = charmi_job(j, 2);
    out[0] = charmi_add(r.a, r.b);
    out[1] = charmi_depth(50);       // `@recursive` on a thread Charmi did not start
    out[2] = charmi_depth(1000);     // deeper than max_depth: refused
    return NULL;
}

int64_t c_drive(void) {
    int64_t (*f)(int64_t, int64_t) = charmi_add;
    int64_t direct = charmi_add(40, 2) + f(-2, 2);
    int64_t out[3] = { 0, 0, 0 };
    pthread_t t;
    if (pthread_create(&t, NULL, worker, out) != 0) return -1;
    pthread_join(t, NULL);
    printf("thread: %ld %ld %ld\n", (long)out[0], (long)out[1], (long)out[2]);
    fflush(stdout);
    return direct;
}
