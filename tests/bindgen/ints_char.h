/* Integers by size and signedness for the target, plain `char` by the
   target's signedness, _Bool, float, double, and the fixed-width typedefs
   mapped by name.  No system headers: the goldens are made for two
   targets. */
typedef __SIZE_TYPE__ size_t;
typedef long ssize_t;
typedef __PTRDIFF_TYPE__ ptrdiff_t;
typedef signed char int8_t;
typedef unsigned char uint8_t;
typedef short int16_t;
typedef unsigned short uint16_t;
typedef int int32_t;
typedef unsigned int uint32_t;
typedef long int64_t;
typedef unsigned long uint64_t;
typedef long intptr_t;
typedef unsigned long uintptr_t;

char plain_char(char c);
signed char schar(signed char c);
unsigned char uchar(unsigned char c);
short sshort(short a, unsigned short b);
int sint(int a, unsigned int b);
long slong(long a, unsigned long b);
long long sllong(long long a, unsigned long long b);
_Bool flag(_Bool b);
float f32(float x);
double f64(double x);
size_t sizes(size_t n, ssize_t s, ptrdiff_t d, intptr_t i, uintptr_t u);
uint8_t fixed(int8_t a, int16_t b, int32_t c, int64_t d, uint16_t e, uint32_t f, uint64_t g);
