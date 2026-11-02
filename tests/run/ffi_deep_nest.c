// C side of ffi_deep_nest.charmi: the same nesting (70 and 17 levels).
typedef struct D { float v[1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1]; } D;
typedef struct H { float v[1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][1][4]; } H;
#define AT(d) (*(float *)&(d))
float take(D d) { return AT(d); }
D make(float x) { D d; AT(d) = x; return d; }
D call_back(D (*cb)(D), D d) { return cb(d); }
H make_h(void) { H h; float *p = (float *)&h; p[0] = 1; p[1] = 2; p[2] = 3; p[3] = 4; return h; }
float sum_h(H h) { float *p = (float *)&h; return p[0] + p[1] + p[2] + p[3]; }
