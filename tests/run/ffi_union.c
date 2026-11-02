// C side of ffi_union.charmi (phase 6a, D-332): `epoll_data`-like unions
// by value and inside a struct.
#include <stdint.h>
typedef union { void *ptr; int32_t fd; uint32_t u32; uint64_t u64; } Data;
typedef struct { uint32_t events; Data data; } Event;
typedef union { float f; uint32_t bits; } Bits;

Data c_make_fd(int32_t fd) { Data d; d.u64 = 0; d.fd = fd; return d; }
uint64_t c_read_u64(Data d) { return d.u64; }
Event c_event(uint32_t ev, uint64_t v) { Event e; e.events = ev; e.data.u64 = v; return e; }
uint32_t c_bits(Bits b) { return b.bits; }
Bits c_from_bits(uint32_t x) { Bits b; b.bits = x; return b; }
