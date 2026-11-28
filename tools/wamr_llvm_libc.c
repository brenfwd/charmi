/* The few POSIX functions WAMR's Linux platform layer references that
 * LLVM-libc does not provide (third_party/deps.toml [wamr]).  None is on a
 * path this build takes for real work: WAMR is built without threads, WASI
 * and shared memory, so these keep the static archive link-complete. */
#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <semaphore.h>

/* No thread attributes query: WAMR falls back to an approximate native stack
 * bound (patch in third_party/patches/wamr/). */
int pthread_getattr_np(pthread_t thread, pthread_attr_t *attr) {
    (void)thread;
    (void)attr;
    return ENOSYS;
}

/* A single-threaded runtime: the calling thread's mask is the process mask. */
int pthread_sigmask(int how, const sigset_t *set, sigset_t *old) {
    return sigprocmask(how, set, old) == 0 ? 0 : errno;
}

int pthread_kill(pthread_t thread, int sig) {
    (void)thread;
    (void)sig;
    return ENOSYS;
}

/* Semaphores back WAMR's thread manager and WASI, neither compiled in. */
sem_t *sem_open(const char *name, int oflag, ...) {
    (void)name;
    (void)oflag;
    errno = ENOSYS;
    return (sem_t *)0;
}

static int no_semaphores(void) {
    errno = ENOSYS;
    return -1;
}

int sem_close(sem_t *sem) { (void)sem; return no_semaphores(); }
int sem_wait(sem_t *sem) { (void)sem; return no_semaphores(); }
int sem_trywait(sem_t *sem) { (void)sem; return no_semaphores(); }
int sem_post(sem_t *sem) { (void)sem; return no_semaphores(); }
int sem_getvalue(sem_t *sem, int *value) { (void)sem; (void)value; return no_semaphores(); }
int sem_unlink(const char *name) { (void)name; return no_semaphores(); }

/* WAMR's own posix_blocking_op.c (interrupting a blocking call to terminate
 * a thread) belongs to libc-wasi and is not built; with no blocking WASI
 * calls there is nothing to end. */
void os_end_blocking_op(void) {}
