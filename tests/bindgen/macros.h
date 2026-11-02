/* Object-like macros clang evaluates to an integer, float or string
   literal become constants; function-like and other macros are skipped
   with a comment; an empty macro defines nothing. */
#define MAX_LEN 256
#define NEG_ONE (-1)
#define MASK 0xff00u
#define SHIFTED (1 << 4)
#define DERIVED (MAX_LEN * 2 + 1)
#define BIG 18446744073709551615ULL
#define RATIO 0.75
#define TINY 1e-9
#define HUGE_F 3.0e38f
#define GREETING "hello, \"C\"\n\ttab"
#define LETTER 'Z'
#define BOOLISH (3 > 2)
#define GUARD_ONLY
#define SQUARE(x) ((x) * (x))
#define TYPE_NAME unsigned long
#define CALLS sqrt(2.0)
#define BRACED { 1, 2 }
