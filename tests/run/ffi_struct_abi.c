// C side of tests/run/ffi_struct_abi.charmi (phase 6a, D-334): every shape by value
// both ways -- returned from C, and passed to and returned from a Charmi callback.
typedef struct A3 { signed char f0; signed char f1; signed char f2; } A3;
typedef struct B3 { int f0; int f1; int f2; } B3;
typedef struct B4 { int f0; int f1; int f2; int f3; } B4;
typedef struct C3 { long f0; signed char f1; } C3;
typedef struct D2 { float f0; float f1; } D2;
typedef struct D3 { float f0; float f1; float f2; } D3;
typedef struct E2 { double f0; double f1; } E2;
typedef struct E4 { double f0; double f1; double f2; double f3; } E4;
typedef struct F1 { double f0; int f1; } F1;
typedef struct F2 { int f0; double f1; } F2;
typedef struct F4 { float f0; int f1; float f2; } F4;
typedef struct F6 { short f0; signed char f1; } F6;
typedef struct P3 { int f0; const char * f1; } P3;
typedef struct G1 { long f0; long f1; signed char f2; } G1;
typedef struct G2 { long f0; long f1; long f2; } G2;
typedef struct G4 { double f0; double f1; double f2; double f3; double f4; } G4;
typedef struct H1 { _Bool f0; signed char f1; } H1;
typedef struct H2 { float f0[4]; } H2;
typedef struct H3 { unsigned char f0[17]; } H3;
typedef struct __attribute__((packed)) K1 { signed char f0; int f1; } K1;
typedef struct __attribute__((packed)) K3 { signed char f0; long f1; signed char f2; } K3;
typedef struct N1 { struct D2 f0; float f1; } N1;
typedef struct N2 { struct F6 f0; double f1; } N2;
typedef union U1 { int f0; float f1; } U1;
A3 c_echo_A3(A3 x) { x.f0 += 1; x.f1 += 1; x.f2 += 1; return x; }
A3 c_call_A3(A3 (*cb)(A3), A3 x) { A3 r = cb(x); r.f0 += 1; r.f1 += 1; r.f2 += 1; return r; }
B3 c_echo_B3(B3 x) { x.f0 += 1; x.f1 += 1; x.f2 += 1; return x; }
B3 c_call_B3(B3 (*cb)(B3), B3 x) { B3 r = cb(x); r.f0 += 1; r.f1 += 1; r.f2 += 1; return r; }
B4 c_echo_B4(B4 x) { x.f0 += 1; x.f1 += 1; x.f2 += 1; x.f3 += 1; return x; }
B4 c_call_B4(B4 (*cb)(B4), B4 x) { B4 r = cb(x); r.f0 += 1; r.f1 += 1; r.f2 += 1; r.f3 += 1; return r; }
C3 c_echo_C3(C3 x) { x.f0 += 1; x.f1 += 1; return x; }
C3 c_call_C3(C3 (*cb)(C3), C3 x) { C3 r = cb(x); r.f0 += 1; r.f1 += 1; return r; }
D2 c_echo_D2(D2 x) { x.f0 += 1; x.f1 += 1; return x; }
D2 c_call_D2(D2 (*cb)(D2), D2 x) { D2 r = cb(x); r.f0 += 1; r.f1 += 1; return r; }
D3 c_echo_D3(D3 x) { x.f0 += 1; x.f1 += 1; x.f2 += 1; return x; }
D3 c_call_D3(D3 (*cb)(D3), D3 x) { D3 r = cb(x); r.f0 += 1; r.f1 += 1; r.f2 += 1; return r; }
E2 c_echo_E2(E2 x) { x.f0 += 1; x.f1 += 1; return x; }
E2 c_call_E2(E2 (*cb)(E2), E2 x) { E2 r = cb(x); r.f0 += 1; r.f1 += 1; return r; }
E4 c_echo_E4(E4 x) { x.f0 += 1; x.f1 += 1; x.f2 += 1; x.f3 += 1; return x; }
E4 c_call_E4(E4 (*cb)(E4), E4 x) { E4 r = cb(x); r.f0 += 1; r.f1 += 1; r.f2 += 1; r.f3 += 1; return r; }
F1 c_echo_F1(F1 x) { x.f0 += 1; x.f1 += 1; return x; }
F1 c_call_F1(F1 (*cb)(F1), F1 x) { F1 r = cb(x); r.f0 += 1; r.f1 += 1; return r; }
F2 c_echo_F2(F2 x) { x.f0 += 1; x.f1 += 1; return x; }
F2 c_call_F2(F2 (*cb)(F2), F2 x) { F2 r = cb(x); r.f0 += 1; r.f1 += 1; return r; }
F4 c_echo_F4(F4 x) { x.f0 += 1; x.f1 += 1; x.f2 += 1; return x; }
F4 c_call_F4(F4 (*cb)(F4), F4 x) { F4 r = cb(x); r.f0 += 1; r.f1 += 1; r.f2 += 1; return r; }
F6 c_echo_F6(F6 x) { x.f0 += 1; x.f1 += 1; return x; }
F6 c_call_F6(F6 (*cb)(F6), F6 x) { F6 r = cb(x); r.f0 += 1; r.f1 += 1; return r; }
P3 c_echo_P3(P3 x) { x.f0 += 1; return x; }
P3 c_call_P3(P3 (*cb)(P3), P3 x) { P3 r = cb(x); r.f0 += 1; return r; }
G1 c_echo_G1(G1 x) { x.f0 += 1; x.f1 += 1; x.f2 += 1; return x; }
G1 c_call_G1(G1 (*cb)(G1), G1 x) { G1 r = cb(x); r.f0 += 1; r.f1 += 1; r.f2 += 1; return r; }
G2 c_echo_G2(G2 x) { x.f0 += 1; x.f1 += 1; x.f2 += 1; return x; }
G2 c_call_G2(G2 (*cb)(G2), G2 x) { G2 r = cb(x); r.f0 += 1; r.f1 += 1; r.f2 += 1; return r; }
G4 c_echo_G4(G4 x) { x.f0 += 1; x.f1 += 1; x.f2 += 1; x.f3 += 1; x.f4 += 1; return x; }
G4 c_call_G4(G4 (*cb)(G4), G4 x) { G4 r = cb(x); r.f0 += 1; r.f1 += 1; r.f2 += 1; r.f3 += 1; r.f4 += 1; return r; }
H1 c_echo_H1(H1 x) { x.f0 = !x.f0; x.f1 += 1; return x; }
H1 c_call_H1(H1 (*cb)(H1), H1 x) { H1 r = cb(x); r.f0 = !r.f0; r.f1 += 1; return r; }
H2 c_echo_H2(H2 x) { for (int j = 0; j < 4; j++) x.f0[j] += 1; return x; }
H2 c_call_H2(H2 (*cb)(H2), H2 x) { H2 r = cb(x); for (int j = 0; j < 4; j++) r.f0[j] += 1; return r; }
H3 c_echo_H3(H3 x) { for (int j = 0; j < 17; j++) x.f0[j] += 1; return x; }
H3 c_call_H3(H3 (*cb)(H3), H3 x) { H3 r = cb(x); for (int j = 0; j < 17; j++) r.f0[j] += 1; return r; }
K1 c_echo_K1(K1 x) { x.f0 += 1; x.f1 += 1; return x; }
K1 c_call_K1(K1 (*cb)(K1), K1 x) { K1 r = cb(x); r.f0 += 1; r.f1 += 1; return r; }
K3 c_echo_K3(K3 x) { x.f0 += 1; x.f1 += 1; x.f2 += 1; return x; }
K3 c_call_K3(K3 (*cb)(K3), K3 x) { K3 r = cb(x); r.f0 += 1; r.f1 += 1; r.f2 += 1; return r; }
N1 c_echo_N1(N1 x) { x.f0.f0 += 1; x.f0.f1 += 1; x.f1 += 1; return x; }
N1 c_call_N1(N1 (*cb)(N1), N1 x) { N1 r = cb(x); r.f0.f0 += 1; r.f0.f1 += 1; r.f1 += 1; return r; }
N2 c_echo_N2(N2 x) { x.f0.f0 += 1; x.f0.f1 += 1; x.f1 += 1; return x; }
N2 c_call_N2(N2 (*cb)(N2), N2 x) { N2 r = cb(x); r.f0.f0 += 1; r.f0.f1 += 1; r.f1 += 1; return r; }
U1 c_echo_U1(U1 x) { x.f0 += 1; return x; }
U1 c_call_U1(U1 (*cb)(U1), U1 x) { U1 r = cb(x); r.f0 += 1; return r; }
long c_regs(long a, long b, long c, long d, long e, B4 s, long f) { return a + b + c + d + e + f + s.f0 + s.f1 + s.f2 + s.f3; }
double c_sse(double a, double b, double c, double d, double e, double f, double g, F2 s) { return a + b + c + d + e + f + g + s.f0 + s.f1; }
typedef E2 (*e2_fn)(E2);
e2_fn c_pick(void) { return c_echo_E2; }
G2 c_call_ex(G2 (*f)(long, G2), G2 x) { return f(7, x); }
