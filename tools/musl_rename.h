// Prelude of the `musl` entry (third_party/deps.toml): the system <math.h> first (its declarations keep their names),
// then every public function musl defines is renamed `musl_NAME`, so the archive never clashes with the C library's.
#include <math.h>

// what musl's src/include/features.h gives its sources (that header would pull in musl's own public headers)
#define hidden __attribute__((__visibility__("hidden")))
#define weak __attribute__((__weak__))
#define weak_alias(old, new) extern __typeof(old) new __attribute__((__weak__, __alias__(#old)))

#define exp musl_exp
#define expf musl_expf
#define exp2 musl_exp2
#define exp2f musl_exp2f
#define expm1 musl_expm1
#define expm1f musl_expm1f
#define log musl_log
#define logf musl_logf
#define log1p musl_log1p
#define log1pf musl_log1pf
#define log2 musl_log2
#define log2f musl_log2f
#define log10 musl_log10
#define log10f musl_log10f
#define cbrt musl_cbrt
#define cbrtf musl_cbrtf
#define sin musl_sin
#define sinf musl_sinf
#define cos musl_cos
#define cosf musl_cosf
#define tan musl_tan
#define tanf musl_tanf
#define asin musl_asin
#define asinf musl_asinf
#define acos musl_acos
#define acosf musl_acosf
#define atan musl_atan
#define atanf musl_atanf
#define sinh musl_sinh
#define sinhf musl_sinhf
#define cosh musl_cosh
#define coshf musl_coshf
#define tanh musl_tanh
#define tanhf musl_tanhf
#define pow musl_pow
#define powf musl_powf
#define hypot musl_hypot
#define hypotf musl_hypotf
#define atan2 musl_atan2
#define atan2f musl_atan2f
// the kernels share names with glibc's internal declarations (the host build)
#define __cos musl___cos
#define __cosdf musl___cosdf
#define __sin musl___sin
#define __sindf musl___sindf
#define __tan musl___tan
#define __tandf musl___tandf
#define __rem_pio2 musl___rem_pio2
#define __rem_pio2f musl___rem_pio2f
#define __rem_pio2_large musl___rem_pio2_large
#define __expo2 musl___expo2
#define __expo2f musl___expo2f
#define __sinl musl___sinl
#define __cosl musl___cosl
#define __tanl musl___tanl
#define __rem_pio2l musl___rem_pio2l

// the renamed functions, declared (the system <math.h> declared the old names)
double musl_exp(double);
float musl_expf(float);
double musl_exp2(double);
float musl_exp2f(float);
double musl_expm1(double);
float musl_expm1f(float);
double musl_log(double);
float musl_logf(float);
double musl_log1p(double);
float musl_log1pf(float);
double musl_log2(double);
float musl_log2f(float);
double musl_log10(double);
float musl_log10f(float);
double musl_cbrt(double);
float musl_cbrtf(float);
double musl_sin(double);
float musl_sinf(float);
double musl_cos(double);
float musl_cosf(float);
double musl_tan(double);
float musl_tanf(float);
double musl_asin(double);
float musl_asinf(float);
double musl_acos(double);
float musl_acosf(float);
double musl_atan(double);
float musl_atanf(float);
double musl_sinh(double);
float musl_sinhf(float);
double musl_cosh(double);
float musl_coshf(float);
double musl_tanh(double);
float musl_tanhf(float);
double musl_pow(double, double);
float musl_powf(float, float);
double musl_hypot(double, double);
float musl_hypotf(float, float);
double musl_atan2(double, double);
float musl_atan2f(float, float);
