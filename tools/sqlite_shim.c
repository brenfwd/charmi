/* The one C file of libsqlite3.a (tools/cdep_build.py): the pinned SQLite
 * amalgamation, unmodified, with the few lines a target's libc needs first.
 * Compile options are `defines` of [sqlite] in third_party/deps.toml.  No system
 * header is included before the amalgamation on other targets: it sets the
 * feature macros (`_GNU_SOURCE`, `_FILE_OFFSET_BITS`) glibc reads once.
 */
#if defined(__aarch64__) && defined(__has_include)
#if __has_include(<__llvm-libc-common.h>)
/* LLVM-libc for AArch64 has no `utimes`, which SQLite's dot-file lock (a VFS
 * a program never selects here) calls to touch the lock file; `utimensat` is
 * the same call. */
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/time.h>
static int charmi_utimes(const char *path, const struct timeval times[2]) {
  (void)times;
  return utimensat(AT_FDCWD, path, 0, 0);
}
/* Not `static int utimes(..)`: a libc that declares `utimes` would conflict. */
#define utimes charmi_utimes
#endif
#endif

#if defined(__has_include)
#if __has_include(<__llvm-libc-common.h>)
/* LLVM-libc has the float forms of the inverse hyperbolic functions but not
 * the double ones, which SQLite's math functions (SQLITE_ENABLE_MATH_FUNCTIONS:
 * acosh, asinh, atanh) call.  The textbook identities, through log1p where a
 * plain log would lose precision near 0. */
#include <math.h>
#define CHARMI_LN2 0.69314718055994530942
#define CHARMI_HUGE 1e8 /* above it x*x may overflow, and ln(2x) is exact to a double */
static double charmi_asinh(double x) {
  double a = fabs(x);
  if (a > CHARMI_HUGE) return copysign(log(a) + CHARMI_LN2, x);
  return copysign(log1p(a + a * a / (1.0 + sqrt(1.0 + a * a))), x);
}
static double charmi_acosh(double x) {
  if (x > CHARMI_HUGE) return log(x) + CHARMI_LN2;
  double t = x - 1.0; /* NaN below 1: SQLite returns NULL */
  return log1p(t + sqrt(2.0 * t + t * t));
}
static double charmi_atanh(double x) { return 0.5 * log1p(2.0 * x / (1.0 - x)); }
#define asinh charmi_asinh
#define acosh charmi_acosh
#define atanh charmi_atanh
#endif
#endif

#include "sqlite3.c"  /* found through -I<the fetched amalgamation> (tools/cdep_build.py) */
#ifdef utimes
#undef utimes
#endif
#ifdef asinh
#undef asinh
#undef acosh
#undef atanh
#endif
