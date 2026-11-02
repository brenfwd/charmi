// C side of ffi_repr_c.charmi (phase 6a, D-330, D-331): the C layout of the
// structs the Charmi program declares, from sizeof / _Alignof / offsetof.
#include <stddef.h>
#include <stdint.h>

struct Mixed { uint8_t a; uint32_t b; uint16_t c; double d; uint8_t e; };
struct Inner { uint16_t x; uint8_t y; };
struct Outer { uint8_t tag; struct Inner inner; uint64_t big; float arr[3]; };
struct __attribute__((packed)) EpollEvent { uint32_t events; uint64_t data; };
struct __attribute__((packed)) Packed3 { uint8_t a; uint16_t b; uint8_t c; uint32_t d; };
union Data { void *ptr; int32_t fd; uint32_t u32; uint64_t u64; };
struct Event { uint32_t events; union Data data; };

#define ROW(T, f) offsetof(T, f)
static const size_t layout[] = {
    sizeof(struct Mixed), _Alignof(struct Mixed), ROW(struct Mixed, a), ROW(struct Mixed, b),
    ROW(struct Mixed, c), ROW(struct Mixed, d), ROW(struct Mixed, e),
    sizeof(struct Outer), _Alignof(struct Outer), ROW(struct Outer, tag), ROW(struct Outer, inner),
    ROW(struct Outer, big), ROW(struct Outer, arr),
    sizeof(struct EpollEvent), _Alignof(struct EpollEvent), ROW(struct EpollEvent, events),
    ROW(struct EpollEvent, data),
    sizeof(struct Packed3), _Alignof(struct Packed3), ROW(struct Packed3, a), ROW(struct Packed3, b),
    ROW(struct Packed3, c), ROW(struct Packed3, d),
    sizeof(union Data), _Alignof(union Data),
    sizeof(struct Event), _Alignof(struct Event), ROW(struct Event, events), ROW(struct Event, data),
};

size_t c_layout(size_t k) { return k < sizeof(layout) / sizeof(layout[0]) ? layout[k] : (size_t)-1; }
size_t c_layout_count(void) { return sizeof(layout) / sizeof(layout[0]); }

// Fills a packed event from C and reads one back: the Charmi copies agree.
void c_fill_event(struct EpollEvent *ev) { ev->events = 0x11u; ev->data = 0x2233445566778899ull; }
uint64_t c_event_sum(struct EpollEvent ev) { return ev.events + ev.data; }
uint32_t c_mixed_sum(const struct Mixed *m) { return m->a + m->b + m->c + (uint32_t)m->d + m->e; }
