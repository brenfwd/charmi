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

#include "sqlite3.c"  /* found through -I<the fetched amalgamation> (tools/cdep_build.py) */
#ifdef utimes
#undef utimes
#endif
