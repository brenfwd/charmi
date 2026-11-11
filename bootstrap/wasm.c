/*
 * wasm.c - a small WebAssembly interpreter for WASI command modules.
 *
 * It is the trust root of the Charmi bootstrap: it runs a wasm32-wasip1 build of the
 * Charmi compiler (charmc).  It is one C99 file that needs only libc and a few POSIX
 * calls, so that it can be read and audited in an afternoon.
 *
 * Build:  cc -std=c99 -O2 -o wasm wasm.c
 * Run:    wasm [--dir HOST[::GUEST]]... [--env NAME=VAL]... [--inherit-env] MODULE.wasm [ARGS...]
 *
 *   --dir HOST[::GUEST]  also preopen the host directory HOST under the guest name GUEST
 *                        (default GUEST = HOST).  "/" (host "/") and "." (host cwd) are
 *                        always preopened first, as fds 3 and 4.  Note that wasi-libc gives
 *                        "/" and "." the same (empty) prefix, matches absolute and relative
 *                        paths alike, and lets the last one win: by default every path
 *                        resolves against the host cwd ("/x" too).  A preopen with a longer
 *                        guest name wins where it matches, so `--dir /abs/dir` makes absolute
 *                        paths under /abs/dir work; `--dir /` makes "/" win everywhere.
 *   --env NAME=VAL       add a variable to the guest environment (empty by default).
 *   --inherit-env        pass the host environment to the guest.
 *   The guest sees argv[0] = MODULE.wasm.  The exit status is the guest's proc_exit
 *   code, 0 when _start returns, 134 on a trap (message on stderr), 1 on a load error.
 *
 * Supported: the WebAssembly 2.0 core instruction set without SIMD, i.e. the MVP plus
 * sign extension, non-trapping float-to-int, bulk memory, multi-value, mutable globals
 * and the reference-types instructions clang emits for C (typed select, ref.null,
 * ref.is_null, ref.func, table.get/set/size/grow/fill/copy, call_indirect on any table).
 * One memory of up to 4 GiB.  Imports must be functions of wasi_snapshot_preview1; the
 * WASI calls that a C or Charmi program uses are implemented on POSIX (list at the end).
 * Not supported: SIMD, threads, exceptions, tail calls, GC, memory64, multiple memories,
 * table.init, imported memories/tables/globals.  The module is assumed to be valid:
 * the loader checks indices and stack depths so that a bad module cannot make the
 * interpreter touch memory outside its own buffers, but it is not a full validator.
 *
 * Design.  The binary is parsed once.  Each function body is translated once into an
 * array of fixed-size instructions (Ins: opcode and three 32-bit operands).  The wasm
 * operand stack has a statically known height at every instruction, so every stack
 * position is given a fixed slot in the function's frame and instructions name their
 * operand and result slots directly: "i32.add" becomes "slot[d] = slot[a] + slot[b]".
 * A frame is: parameters and locals (slots 0..nlocals-1), then one slot per stack
 * position.  local.get emits no code (the consumer reads the local's slot), local.set
 * usually just redirects the producer's result into the local, branches carry absolute
 * targets plus the copies that move block results into place, and a call passes the
 * slot of its first argument, which becomes slot 0 of the callee's frame.  Two peephole
 * fusions: an integer operation whose second operand is a constant takes it as an
 * immediate, and an integer comparison feeding br_if/if becomes a compare-and-branch.
 * Execution is a loop over those instructions with explicit frames and 64-bit value
 * slots, dispatched by a switch or, with GCC/clang, by computed goto (about 1.5x faster;
 * -DWASM_SWITCH forces the switch).  The translator is about 4x fewer dispatches than a
 * plain stack machine, and runs a compiler-like C program about 8-11x slower than native.
 */
#ifndef __APPLE__
#define _POSIX_C_SOURCE 200809L
#endif
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int8_t i8;
typedef int16_t i16;
typedef int32_t i32;
typedef int64_t i64;

#ifdef __GNUC__
#define NORETURN __attribute__((noreturn))
#else
#define NORETURN
#endif

#define PAGE 65536u
#define MAX_PAGES 65536u        /* 4 GiB */
#define NULLREF 0xFFFFFFFFu     /* a null funcref in a table or slot */
#define STACK_SLOTS (1u << 25)  /* value stack: 256 MiB of address space, touched lazily */
#define MAX_FRAMES (1u << 20)   /* call depth */

static NORETURN void die(const char *fmt, ...) {
  va_list ap;
  va_start(ap, fmt);
  fputs("wasm: error: ", stderr);
  vfprintf(stderr, fmt, ap);
  fputc('\n', stderr);
  va_end(ap);
  exit(1);
}

static void *xrealloc(void *p, size_t n) {
  p = realloc(p, n ? n : 1);
  if (!p) die("out of memory");
  return p;
}

static void *xcalloc(size_t n, size_t sz) {
  void *p = calloc(n ? n : 1, sz ? sz : 1);
  if (!p) die("out of memory");
  return p;
}

/* ------------------------------------------------------------------------------------ */
/* Module state                                                                           */

typedef struct {
  u32 np, nr;       /* parameter and result counts */
  const u8 *p, *r;  /* their value types (pointers into the module bytes) */
  u32 canon;        /* index of the first structurally equal type */
} Type;

typedef u32 (*HostFn)(u64 *args);

typedef struct {
  u32 type, np, nr;
  u32 nlocals;      /* parameters + declared locals */
  u32 frame;        /* slots needed: nlocals + maximum stack height */
  u32 entry;        /* index of the first instruction */
  HostFn host;      /* imported (WASI) function, or NULL */
  char *name;       /* import name, for messages */
} Func;

typedef struct { u32 *e; u32 n, max; } Table;
typedef struct { const u8 *p; u32 n; } Seg;      /* a data segment; n = 0 once dropped */
typedef struct { u32 op, d, a, b; } Ins;           /* one translated instruction */
typedef struct { Ins *pc; u64 *fp; } Frame;

static Type *types;
static u32 ntypes;
static Func *funcs;
static u32 nfuncs, nimports;
static Table *tables;
static u32 ntables;
static u64 *globals;
static u32 nglobals;
static Seg *datas;
static u32 ndatas, ndatacount;
static int has_datacount;
static u8 *g_mem;                   /* linear memory */
static u64 g_msize, g_mcap, g_mmax; /* current size, allocated size, maximum (bytes) */
static Ins *code;                   /* the instructions of all functions, back to back */
static u32 ncode, capcode;
static u64 *vstack;
static Frame *frames;
static const Func *g_host_func;     /* the import being called, for the stubs */

/* Traps print the function that contained the faulting instruction. */
static u32 func_of(const Ins *pc) {
  u32 lo = nimports, hi = nfuncs, at = (u32)(pc - code);
  if (lo == hi) return 0;
  while (hi - lo > 1) {
    u32 mid = lo + (hi - lo) / 2;
    if (funcs[mid].entry <= at) lo = mid; else hi = mid;
  }
  return lo;
}

static NORETURN void trap_in(const char *msg, u32 func) {
  fflush(stdout);
  fprintf(stderr, "wasm: trap: %s in function %u\n", msg, func);
  exit(134);
}

static NORETURN void trap(const char *msg, const Ins *pc) { trap_in(msg, func_of(pc)); }

/* Grows memory by `delta` pages; returns the old size in pages or -1. */
static u32 mem_grow(u32 delta) {
  u64 old = g_msize, nsz = old + (u64)delta * PAGE;
  if (nsz > g_mmax) {
    /* The program sees an allocation failure (charmc: "internal compiler error ... Internal"): say why. */
    fprintf(stderr, "wasm: memory.grow by %u pages refused: %llu MiB in use, the limit is %llu MiB\n", delta,
            (unsigned long long)(old >> 20), (unsigned long long)(g_mmax >> 20));
    return 0xFFFFFFFFu;
  }
  if (nsz > g_mcap) {
    u64 cap = g_mcap * 2;
    if (cap < nsz) cap = nsz;
    if (cap > g_mmax) cap = g_mmax;
    if ((u64)(size_t)cap != cap) return 0xFFFFFFFFu;
    u8 *p = realloc(g_mem, (size_t)cap);
    if (!p) return 0xFFFFFFFFu;
    g_mem = p;
    g_mcap = cap;
  }
  memset(g_mem + old, 0, (size_t)(nsz - old));
  g_msize = nsz;
  return (u32)(old / PAGE);
}

/* ------------------------------------------------------------------------------------ */
/* Binary reader                                                                          */

typedef struct { const u8 *p, *end; } Rd;

static u8 rd8(Rd *r) {
  if (r->p >= r->end) die("truncated module");
  return *r->p++;
}

/* LEB128; overlong (zero-padded) encodings are accepted. */
static u64 leb(Rd *r, int sign) {
  u64 v = 0;
  unsigned sh = 0;
  u8 b;
  do {
    b = rd8(r);
    if (sh < 64) v |= (u64)(b & 0x7f) << sh;
    sh += 7;
    if (sh > 70) die("bad LEB128 number");
  } while (b & 0x80);
  if (sign && sh < 64 && (b & 0x40)) v |= ~0ull << sh;
  return v;
}

static u32 ru32(Rd *r) {
  u64 v = leb(r, 0);
  if (v > 0xFFFFFFFFu) die("bad LEB128 number");
  return (u32)v;
}

static const u8 *rbytes(Rd *r, u64 n) {
  const u8 *p = r->p;
  if (n > (u64)(r->end - r->p)) die("truncated module");
  r->p += n;
  return p;
}

static u32 rd_le32(Rd *r) {
  const u8 *p = rbytes(r, 4);
  return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24;
}

static u64 rd_le64(Rd *r) {
  u64 lo = rd_le32(r);
  return lo | (u64)rd_le32(r) << 32;
}

/* A constant expression (global initialisers, segment offsets, element entries). */
static u64 const_expr(Rd *r) {
  u64 st[16];
  u32 n = 0, x;
  for (;;) {
    u8 op = rd8(r);
    if (op == 0x0B) {
      if (n != 1) die("bad constant expression");
      return st[0];
    }
    if (n == 16) die("constant expression too deep");
    switch (op) {
    case 0x41: st[n++] = (u32)leb(r, 1); break;
    case 0x42: st[n++] = leb(r, 1); break;
    case 0x43: st[n++] = rd_le32(r); break;
    case 0x44: st[n++] = rd_le64(r); break;
    case 0x23:
      x = ru32(r);
      if (x >= nglobals) die("bad global index in constant expression");
      st[n++] = globals[x];
      break;
    case 0xD0: rd8(r); st[n++] = NULLREF; break;
    case 0xD2:
      x = ru32(r);
      if (x >= nfuncs) die("bad function index in constant expression");
      st[n++] = x;
      break;
    case 0x6A: case 0x6B: case 0x6C: case 0x7C: case 0x7D: case 0x7E: { /* extended-const */
      if (n < 2) die("bad constant expression");
      u64 b = st[--n], a = st[n - 1];
      u64 v = op == 0x6A || op == 0x7C ? a + b : op == 0x6B || op == 0x7D ? a - b : a * b;
      st[n - 1] = op < 0x70 ? (u32)v : v;
      break;
    }
    default: die("unsupported constant expression opcode 0x%02x", op);
    }
  }
}

/* ------------------------------------------------------------------------------------ */
/* Translation of function bodies                                                         */

/* Internal opcodes.  Loads, stores and the numeric instructions keep their wasm
   opcode; 0xFC 0..7 (saturating truncations) become 0xC5..0xCC. */
enum {
  OP_TRUNC_SAT = 0xC5,
  OP_UNREACHABLE = 0xD0, OP_BR, OP_BR_IF, OP_BR_UNLESS, OP_BR_TABLE, OP_RETURN,
  OP_CALL, OP_CALL_INDIRECT, OP_AUX, OP_COPY, OP_CONST32, OP_CONST64,
  OP_GLOBAL_GET, OP_GLOBAL_SET, OP_SELECT, OP_MEM_SIZE, OP_MEM_GROW, OP_MEM_COPY,
  OP_MEM_FILL, OP_MEM_INIT, OP_DATA_DROP, OP_TABLE_GET, OP_TABLE_SET, OP_TABLE_SIZE,
  OP_TABLE_GROW, OP_TABLE_FILL, OP_TABLE_COPY, OP_REF_IS_NULL
};
/*
 * Operands (d, a, b are slot numbers relative to the frame unless noted):
 *   numeric unary   d = op(a)          numeric binary  d = op(a, b)
 *   integer binary or comparison with an immediate:  op | 0x100   d = op(a, imm b)
 *   integer comparison and branch:  op | 0x200  if (op(d, b)) goto a;  op | 0x300  imm b
 *     (immediates are 32 bits, sign-extended for i64)
 *   load            d = mem[a + b]     store           mem[a + b] = d   (b = offset)
 *   COPY d = a;  CONST32 d = a;  CONST64 d = a | b << 32
 *   BR -> a;  BR_IF d -> a;  BR_UNLESS d -> a;  BR_TABLE d, b = count, followed by
 *     count + 1 AUX entries whose a is the target
 *   CALL: function b, arguments from slot a;  CALL_INDIRECT: element d, arguments a,
 *     type b, then AUX with a = table
 *   RETURN: results are already in slots 0..nr-1
 *   SELECT d = AUX.a ? a : b
 */

enum { K_BLOCK, K_LOOP, K_IF, K_ELSE };
typedef struct {
  u8 kind, dead_entry; /* dead_entry: opened in unreachable code (nothing emitted) */
  u32 base, np, nr;    /* stack height below the block's parameters; arities */
  u32 start;           /* loop: branch target */
  u32 fix;             /* chain of forward branches to patch at `end` (through Ins.a) */
  u32 elsefix;         /* if: the BR_UNLESS to patch at `else` / `end` */
} Ctrl;

static struct {
  u32 *vs;          /* per stack position: the slot that holds its value */
  u32 h, cap, maxh; /* height, capacity, maximum height */
  u32 nl;           /* number of locals; stack position k lives in slot nl + k */
  u32 last_dw;      /* index of the last instruction whose d is a pure result */
  u32 barrier;      /* first instruction after the last branch target */
  Ctrl *ctl;
  u32 nctl, capctl;
  int dead;         /* in unreachable code: parse, emit nothing */
  const Type *ft;
  u32 *tmp;         /* br_table targets */
  u32 captmp;
} C;

#define HOME(k) (C.nl + (k))
#define NONE 0xFFFFFFFFu

static u32 emit(u32 op, u32 d, u32 a, u32 b) {
  if (ncode == capcode) {
    if (capcode >= 0x40000000u) die("module too large");
    capcode = capcode ? capcode * 2 : 65536;
    code = xrealloc(code, (size_t)capcode * sizeof *code);
  }
  code[ncode].op = op;
  code[ncode].d = d;
  code[ncode].a = a;
  code[ncode].b = b;
  return ncode++;
}

/* Emits an instruction whose d is only written, after all operands are read; such an
   instruction may later have its result redirected (see set_local and the fusions). */
static void emitd(u32 op, u32 d, u32 a, u32 b) { C.last_dw = emit(op, d, a, b); }

/* Did the last instruction (a SELECT may be followed by its AUX) compute slot, with no
   branch target since?  Then it may be changed to write elsewhere or be fused. */
static int last_writes(u32 slot) {
  u32 at = C.last_dw;
  if (at == NONE || at < C.barrier || code[at].d != slot) return 0;
  return at + 1 == ncode || (at + 2 == ncode && code[at].op == OP_SELECT);
}

static void push(u32 slot) {
  if (C.h == C.cap) {
    C.cap = C.cap ? C.cap * 2 : 256;
    C.vs = xrealloc(C.vs, C.cap * sizeof *C.vs);
  }
  C.vs[C.h++] = slot;
  if (C.h > C.maxh) C.maxh = C.h;
}

static u32 pushd(void) {
  u32 s = HOME(C.h);
  push(s);
  return s;
}

static u32 pop(void) {
  if (C.h <= C.ctl[C.nctl - 1].base) die("operand stack underflow");
  return C.vs[--C.h];
}

/* A position whose value still sits in a local (a deferred local.get) gets a copy in
   its own slot.  Needed before the local changes and before control flow merges. */
static void mat(u32 k) {
  if (C.vs[k] != HOME(k)) {
    emitd(OP_COPY, HOME(k), C.vs[k], 0);
    C.vs[k] = HOME(k);
  }
}

static void mat_from(u32 k) {
  for (; k < C.h; k++) mat(k);
}

static void need(u32 n) {
  if (C.h < C.ctl[C.nctl - 1].base + n) die("operand stack underflow");
}

static Ctrl *label(u32 depth) {
  if (depth >= C.nctl) die("bad branch depth");
  return &C.ctl[C.nctl - 1 - depth];
}

static u32 arity(const Ctrl *c) { return c->kind == K_LOOP ? c->np : c->nr; }

static int needs_copies(const Ctrl *c) {
  u32 n = arity(c), k;
  need(n);
  for (k = 0; k < n; k++)
    if (C.vs[C.h - n + k] != HOME(c->base + k)) return 1;
  return 0;
}

/* Points the branch instruction `at` (its field a) at the label of c. */
static void link_br(Ctrl *c, u32 at) {
  if (c->kind == K_LOOP) {
    code[at].a = c->start;
  } else {
    code[at].a = c->fix;
    c->fix = at;
  }
}

static void emit_return(void) {
  u32 n = C.ft->nr, k, s;
  need(n);
  if (n == 1) {
    s = C.vs[C.h - 1];
    if (s >= C.nl && last_writes(s)) code[C.last_dw].d = 0; /* compute straight into slot 0 */
    else if (s != 0) emit(OP_COPY, 0, s, 0);
  } else {
    /* Results go to slots 0..n-1 in ascending order, which cannot overwrite a later
       result while it is in its own slot (that slot is above); results still in locals
       are first copied to their own slots. */
    for (k = 0; k < n; k++) {
      s = C.vs[C.h - n + k];
      if (s < C.nl && s != k) emit(OP_COPY, HOME(C.h - n + k), s, 0);
    }
    for (k = 0; k < n; k++) {
      s = C.vs[C.h - n + k];
      if (s < C.nl && s != k) s = HOME(C.h - n + k);
      if (s != k) emit(OP_COPY, k, s, 0);
    }
  }
  emit(OP_RETURN, 0, 0, 0);
}

/* Emits the taken path of a branch: move the label's values into place and jump. */
static void emit_br(u32 depth) {
  Ctrl *c = label(depth);
  u32 n = arity(c), k;
  if (depth + 1 == C.nctl) {
    emit_return();
    return;
  }
  need(n);
  for (k = 0; k < n; k++) {
    u32 s = C.vs[C.h - n + k], d = HOME(c->base + k);
    if (s != d) emit(OP_COPY, d, s, 0);
  }
  link_br(c, emit(OP_BR, 0, 0, 0));
}

static void block_type(Rd *r, u32 *np, u32 *nr) {
  u8 b;
  if (r->p >= r->end) die("truncated module");
  b = *r->p;
  if (b == 0x40) {
    r->p++;
    *np = *nr = 0;
  } else if (b == 0x7F || b == 0x7E || b == 0x7D || b == 0x7C || b == 0x70 || b == 0x6F) {
    r->p++;
    *np = 0;
    *nr = 1;
  } else {
    i64 t = (i64)leb(r, 1);
    if (t < 0 || t >= (i64)ntypes) die("bad block type");
    *np = types[t].np;
    *nr = types[t].nr;
  }
}

static void push_ctrl(u8 kind, u32 np, u32 nr) {
  Ctrl *c;
  if (C.nctl == C.capctl) {
    C.capctl = C.capctl ? C.capctl * 2 : 64;
    C.ctl = xrealloc(C.ctl, C.capctl * sizeof *C.ctl);
  }
  if (!C.dead && C.nctl > 0) need(np);
  c = &C.ctl[C.nctl++];
  memset(c, 0, sizeof *c);
  c->kind = kind;
  c->dead_entry = (u8)C.dead;
  c->np = np;
  c->nr = nr;
  c->fix = c->elsefix = NONE;
  if (!C.dead) c->base = C.h - np;
}

/* Sets the stack to `h` positions, all held in their own slots (after a merge). */
static void reset_stack(u32 h) {
  u32 k;
  while (C.cap < h) {
    C.cap = C.cap ? C.cap * 2 : 256;
    C.vs = xrealloc(C.vs, C.cap * sizeof *C.vs);
  }
  for (k = 0; k < h; k++) C.vs[k] = HOME(k);
  C.h = h;
  if (h > C.maxh) C.maxh = h;
}

static void set_local(u32 i, int tee) {
  u32 s, k;
  if (i >= C.nl) die("bad local index");
  need(1);
  s = C.vs[C.h - 1];
  for (k = 0; k + 1 < C.h; k++)
    if (C.vs[k] == i) mat(k);
  C.h--;
  if (s != i) {
    if (s >= C.nl && last_writes(s)) code[C.last_dw].d = i; /* compute straight into i */
    else emitd(OP_COPY, i, s, 0);
  }
  if (tee) push(i);
}

static int is_binary(u32 op) {
  return (op >= 0x46 && op <= 0x4F) || (op >= 0x51 && op <= 0x66) || (op >= 0x6A && op <= 0x78) ||
         (op >= 0x7C && op <= 0x8A) || (op >= 0x92 && op <= 0x98) || (op >= 0xA0 && op <= 0xA6);
}

static int is_int_binary(u32 op) {
  return (op >= 0x46 && op <= 0x4F) || (op >= 0x51 && op <= 0x5A) || (op >= 0x6A && op <= 0x78) || (op >= 0x7C && op <= 0x8A);
}

/* If slot b was just set by a constant that fits a sign-extended 32-bit immediate,
   removes that instruction and returns the constant. */
static int take_const(u32 b, int is64, u32 *imm) {
  const Ins *c;
  if (b < C.nl || !last_writes(b)) return 0;
  c = &code[ncode - 1];
  if (is64 ? c->op != OP_CONST64 || c->b != (c->a >> 31 ? 0xFFFFFFFFu : 0) : c->op != OP_CONST32) return 0;
  *imm = c->a;
  ncode--;
  return 1;
}

/* Emits "branch if slot s is nonzero" (or zero, when neg), target to be linked.  When an
   integer comparison just computed s, it becomes a compare-and-branch instead. */
static u32 emit_cond_br(u32 s, int neg) {
  static const u8 inverse[10] = {0x47, 0x46, 0x4E, 0x4F, 0x4C, 0x4D, 0x4A, 0x4B, 0x48, 0x49};
  Ins *c = s >= C.nl && last_writes(s) ? &code[ncode - 1] : NULL;
  u32 op = c ? c->op : 0, base = op & 0xFF;
  if (op < 0x200 && ((base >= 0x46 && base <= 0x4F) || (base >= 0x51 && base <= 0x5A))) {
    if (neg) {
      u32 sh = base >= 0x51 ? 0xB : 0; /* i64 comparisons are the i32 ones + 0xB */
      op = (op & 0x100) | (inverse[base - sh - 0x46] + sh);
    }
    c->op = op | 0x200;
    c->d = c->a; /* first operand in d, target in a */
    c->a = 0;
    C.last_dw = NONE;
    return ncode - 1;
  }
  return emit(neg ? OP_BR_UNLESS : OP_BR_IF, s, 0, 0);
}

static void memarg(Rd *r, u32 *offset) {
  u32 align = ru32(r);
  if (align & 0x40) {
    if (ru32(r) != 0) die("multiple memories are not supported");
  }
  *offset = ru32(r);
}

/* Skips the immediates of an instruction in unreachable code. */
static void skip_imm(u8 op, Rd *r) {
  u32 n, x;
  if (op == 0x0C || op == 0x0D || op == 0x10 || (op >= 0x20 && op <= 0x26) || op == 0x3F ||
      op == 0x40 || op == 0xD2) {
    ru32(r);
  } else if (op == 0x0E) {
    for (n = ru32(r) + 1; n; n--) ru32(r);
  } else if (op == 0x11) {
    ru32(r);
    ru32(r);
  } else if (op == 0x1C) {
    for (n = ru32(r); n; n--) rd8(r);
  } else if (op >= 0x28 && op <= 0x3E) {
    memarg(r, &x);
  } else if (op == 0x41 || op == 0x42) {
    leb(r, 1);
  } else if (op == 0x43) {
    rbytes(r, 4);
  } else if (op == 0x44) {
    rbytes(r, 8);
  } else if (op == 0xD0) {
    rd8(r);
  } else if (op == 0xFC) {
    x = ru32(r);
    if (x >= 8 && x <= 17) ru32(r);
    if (x == 8 || x == 10 || x == 12 || x == 14) ru32(r);
  }
}

static void compile(u32 fi, Rd *r) {
  Func *f = &funcs[fi];
  u64 nl = f->np;
  u32 ngroups = ru32(r), g, x, y, d, s, a, b, k;

  for (g = 0; g < ngroups; g++) {
    nl += ru32(r);
    rd8(r);
    if (nl > (1u << 20)) die("function %u has too many locals", fi);
  }
  C.ft = &types[f->type];
  C.nl = (u32)nl;
  C.h = C.maxh = 0;
  C.nctl = 0;
  C.dead = 0;
  C.last_dw = NONE;
  C.barrier = ncode;
  f->nlocals = (u32)nl;
  f->entry = ncode;
  push_ctrl(K_BLOCK, 0, C.ft->nr);

  while (C.nctl > 0) {
    u8 op = rd8(r);
    if (C.dead && (op < 0x02 || op > 0x05) && op != 0x0B) {
      skip_imm(op, r);
      continue;
    }
    switch (op) {
    case 0x00: emit(OP_UNREACHABLE, 0, 0, 0); C.dead = 1; break;
    case 0x01: break;
    case 0x02: case 0x03: /* block, loop */
      block_type(r, &x, &y);
      if (!C.dead) mat_from(0);
      push_ctrl(op == 0x02 ? K_BLOCK : K_LOOP, x, y);
      if (op == 0x03 && !C.dead) C.ctl[C.nctl - 1].start = C.barrier = ncode;
      break;
    case 0x04: { /* if */
      block_type(r, &x, &y);
      if (C.dead) {
        push_ctrl(K_IF, x, y);
        break;
      }
      s = pop();
      mat_from(0);
      push_ctrl(K_IF, x, y);
      C.ctl[C.nctl - 1].elsefix = emit_cond_br(s, 1);
      break;
    }
    case 0x05: { /* else */
      Ctrl *c = &C.ctl[C.nctl - 1];
      if (c->kind != K_IF) die("else without if");
      if (c->dead_entry) break;
      if (!C.dead) {
        need(c->nr);
        mat_from(C.h - c->nr);
        link_br(c, emit(OP_BR, 0, 0, 0));
      }
      code[c->elsefix].a = C.barrier = ncode;
      c->elsefix = NONE;
      c->kind = K_ELSE;
      reset_stack(c->base + c->np);
      C.dead = 0;
      break;
    }
    case 0x0B: { /* end */
      Ctrl *c = &C.ctl[C.nctl - 1];
      if (c->dead_entry) {
        C.nctl--;
        break;
      }
      if (C.nctl == 1) { /* end of the function */
        if (!C.dead) emit_return();
        emit(OP_UNREACHABLE, 0, 0, 0);
        C.nctl = 0;
        break;
      }
      if (!C.dead) {
        need(c->nr);
        mat_from(C.h - c->nr);
      }
      if (c->elsefix != NONE) code[c->elsefix].a = ncode;
      for (k = c->fix; k != NONE;) {
        u32 next = code[k].a;
        code[k].a = ncode;
        k = next;
      }
      C.barrier = ncode;
      reset_stack(c->base + c->nr);
      C.dead = 0;
      C.nctl--;
      break;
    }
    case 0x0C: emit_br(ru32(r)); C.dead = 1; break;
    case 0x0D: { /* br_if */
      Ctrl *c;
      x = ru32(r);
      c = label(x);
      s = pop();
      if (x + 1 < C.nctl && !needs_copies(c)) {
        link_br(c, emit_cond_br(s, 0));
      } else {
        u32 j = emit_cond_br(s, 1);
        emit_br(x);
        code[j].a = C.barrier = ncode;
      }
      break;
    }
    case 0x0E: { /* br_table */
      u32 n = ru32(r), bt;
      if (n >= 0x10000000u) die("br_table too large");
      if (n + 1 > C.captmp) {
        C.captmp = n + 1;
        C.tmp = xrealloc(C.tmp, C.captmp * sizeof *C.tmp);
      }
      for (k = 0; k <= n; k++) C.tmp[k] = ru32(r);
      s = pop();
      bt = emit(OP_BR_TABLE, s, 0, n);
      for (k = 0; k <= n; k++) emit(OP_AUX, 0, 0, 0);
      for (k = 0; k <= n; k++) {
        Ctrl *c = label(C.tmp[k]);
        if (C.tmp[k] + 1 < C.nctl && !needs_copies(c)) {
          link_br(c, bt + 1 + k);
        } else {
          code[bt + 1 + k].a = ncode;
          emit_br(C.tmp[k]);
        }
      }
      C.dead = 1;
      break;
    }
    case 0x0F: emit_return(); C.dead = 1; break;
    case 0x10: case 0x11: { /* call, call_indirect */
      const Type *t;
      u32 idx = 0, table = 0;
      x = ru32(r);
      if (op == 0x10) {
        if (x >= nfuncs) die("bad function index");
        t = &types[funcs[x].type];
      } else {
        if (x >= ntypes) die("bad type index");
        table = ru32(r);
        if (table >= ntables) die("bad table index");
        t = &types[x];
        idx = pop();
      }
      need(t->np);
      mat_from(C.h - t->np);
      C.h -= t->np;
      if (op == 0x10) {
        emit(OP_CALL, 0, HOME(C.h), x);
      } else {
        emit(OP_CALL_INDIRECT, idx, HOME(C.h), t->canon);
        emit(OP_AUX, 0, table, 0);
      }
      for (k = 0; k < t->nr; k++) pushd();
      break;
    }
    case 0x1A: pop(); break;
    case 0x1B: case 0x1C: { /* select, typed select */
      if (op == 0x1C)
        for (k = ru32(r); k; k--) rd8(r);
      s = pop();
      b = pop();
      a = pop();
      d = pushd();
      k = emit(OP_SELECT, d, a, b);
      emit(OP_AUX, 0, s, 0);
      C.last_dw = k;
      break;
    }
    case 0x20:
      x = ru32(r);
      if (x >= C.nl) die("bad local index");
      push(x);
      break;
    case 0x21: set_local(ru32(r), 0); break;
    case 0x22: set_local(ru32(r), 1); break;
    case 0x23:
      x = ru32(r);
      if (x >= nglobals) die("bad global index");
      d = pushd();
      emitd(OP_GLOBAL_GET, d, x, 0);
      break;
    case 0x24:
      x = ru32(r);
      if (x >= nglobals) die("bad global index");
      emit(OP_GLOBAL_SET, pop(), x, 0);
      break;
    case 0x25: case 0x26: /* table.get, table.set */
      x = ru32(r);
      if (x >= ntables) die("bad table index");
      if (op == 0x25) {
        a = pop();
        d = pushd();
        emitd(OP_TABLE_GET, d, a, x);
      } else {
        s = pop();
        a = pop();
        emit(OP_TABLE_SET, s, a, x);
      }
      break;
    case 0x3F: case 0x40: /* memory.size, memory.grow */
      if (ru32(r) != 0) die("multiple memories are not supported");
      a = op == 0x40 ? pop() : 0;
      d = pushd();
      emitd(op == 0x3F ? OP_MEM_SIZE : OP_MEM_GROW, d, a, 0);
      break;
    case 0x41: d = pushd(); emitd(OP_CONST32, d, (u32)leb(r, 1), 0); break;
    case 0x42: {
      u64 v = leb(r, 1);
      d = pushd();
      emitd(OP_CONST64, d, (u32)v, (u32)(v >> 32));
      break;
    }
    case 0x43: d = pushd(); emitd(OP_CONST32, d, rd_le32(r), 0); break;
    case 0x44: {
      u64 v = rd_le64(r);
      d = pushd();
      emitd(OP_CONST64, d, (u32)v, (u32)(v >> 32));
      break;
    }
    case 0xD0: rd8(r); d = pushd(); emitd(OP_CONST32, d, NULLREF, 0); break;
    case 0xD1: a = pop(); d = pushd(); emitd(OP_REF_IS_NULL, d, a, 0); break;
    case 0xD2:
      x = ru32(r);
      if (x >= nfuncs) die("bad function index");
      d = pushd();
      emitd(OP_CONST32, d, x, 0);
      break;
    case 0xFC: {
      u32 sub = ru32(r), t1 = 0, t2 = 0;
      if (sub <= 7) {
        a = pop();
        d = pushd();
        emitd(OP_TRUNC_SAT + sub, d, a, 0);
        break;
      }
      if (sub >= 8 && sub <= 17) t1 = ru32(r);
      if (sub == 8 || sub == 10 || sub == 12 || sub == 14) t2 = ru32(r);
      switch (sub) {
      case 8: /* memory.init */
        if (!has_datacount || t1 >= ndatacount) die("bad data segment index");
        s = pop(); b = pop(); a = pop();
        emit(OP_MEM_INIT, a, b, s);
        emit(OP_AUX, 0, t1, 0);
        break;
      case 9:
        if (!has_datacount || t1 >= ndatacount) die("bad data segment index");
        emit(OP_DATA_DROP, 0, t1, 0);
        break;
      case 10: case 11: /* memory.copy, memory.fill */
        s = pop(); b = pop(); a = pop();
        emit(sub == 10 ? OP_MEM_COPY : OP_MEM_FILL, a, b, s);
        break;
      case 13: break; /* elem.drop: passive element segments are not kept */
      case 14: case 15: case 16: case 17:
        if (t1 >= ntables || (sub == 14 && t2 >= ntables)) die("bad table index");
        if (sub == 16) {
          d = pushd();
          emitd(OP_TABLE_SIZE, d, t1, 0);
        } else if (sub == 15) { /* table.grow: init value, count */
          s = pop(); a = pop(); d = pushd();
          emit(OP_TABLE_GROW, d, a, s);
          emit(OP_AUX, 0, t1, 0);
        } else {                /* table.copy dst src n, table.fill i val n */
          s = pop(); b = pop(); a = pop();
          emit(sub == 14 ? OP_TABLE_COPY : OP_TABLE_FILL, a, b, s);
          emit(OP_AUX, 0, t1, t2);
        }
        break;
      default: die("unsupported instruction 0xFC %u", sub);
      }
      break;
    }
    default:
      if (op >= 0x28 && op <= 0x35) { /* loads */
        memarg(r, &x);
        a = pop();
        d = pushd();
        emitd(op, d, a, x);
      } else if (op >= 0x36 && op <= 0x3E) { /* stores */
        memarg(r, &x);
        s = pop();
        a = pop();
        emit(op, s, a, x);
      } else if (is_binary(op)) {
        b = pop();
        a = pop();
        d = pushd();
        if (is_int_binary(op) && take_const(b, (op >= 0x51 && op <= 0x5A) || op >= 0x7C, &x))
          emitd(op | 0x100, d, a, x); /* operation with an immediate */
        else
          emitd(op, d, a, b);
      } else if (op >= 0x45 && op <= 0xC4) { /* unary numeric */
        a = pop();
        d = pushd();
        if (op == 0x45 || op == 0x50) emitd((op + 1) | 0x100, d, a, 0); /* eqz: eq with immediate 0 */
        else emitd(op, d, a, 0);
      } else {
        die("unsupported instruction 0x%02x in function %u", op, fi);
      }
    }
  }
  if (r->p != r->end) die("function %u: code after the final end", fi);
  if ((u64)C.nl + C.maxh > STACK_SLOTS) die("function %u needs too large a frame", fi);
  f->frame = C.nl + C.maxh;
}

/* ------------------------------------------------------------------------------------ */
/* Numeric helpers                                                                        */

static float f32of(u64 v) {
  float f;
  u32 b = (u32)v;
  memcpy(&f, &b, 4);
  return f;
}
static u64 uf32(float f) {
  u32 b;
  memcpy(&b, &f, 4);
  return b;
}
static double f64of(u64 v) {
  double d;
  memcpy(&d, &v, 8);
  return d;
}
static u64 uf64(double d) {
  u64 b;
  memcpy(&b, &d, 8);
  return b;
}

static u32 clz32(u32 x) {
#ifdef __GNUC__
  return x ? (u32)__builtin_clz(x) : 32;
#else
  u32 n = 0;
  if (!x) return 32;
  while (!(x & 0x80000000u)) { x <<= 1; n++; }
  return n;
#endif
}
static u32 ctz32(u32 x) {
#ifdef __GNUC__
  return x ? (u32)__builtin_ctz(x) : 32;
#else
  u32 n = 0;
  if (!x) return 32;
  while (!(x & 1)) { x >>= 1; n++; }
  return n;
#endif
}
static u32 popcnt32(u32 x) {
  x = x - ((x >> 1) & 0x55555555u);
  x = (x & 0x33333333u) + ((x >> 2) & 0x33333333u);
  return (((x + (x >> 4)) & 0x0F0F0F0Fu) * 0x01010101u) >> 24;
}
static u64 clz64(u64 x) { return (x >> 32) ? clz32((u32)(x >> 32)) : 32 + clz32((u32)x); }
static u64 ctz64(u64 x) { return (u32)x ? ctz32((u32)x) : 32 + ctz32((u32)(x >> 32)); }
static u64 popcnt64(u64 x) { return popcnt32((u32)x) + popcnt32((u32)(x >> 32)); }

/* Rounding without libm.  trunc clears the fraction bits; the others build on it. */
static double f64_trunc(double x) {
  u64 b = uf64(x);
  int e = (int)(b >> 52 & 0x7FF);
  if (e == 0x7FF) return x + x;                   /* NaN (quieted) or infinity */
  if (e >= 1075) return x;                        /* already an integer */
  if (e < 1023) return f64of(b & 0x8000000000000000ull); /* |x| < 1: signed zero */
  return f64of(b & ~((1ull << (1075 - e)) - 1));
}
static double f64_floor(double x) {
  double t = f64_trunc(x);
  return t != x && x < 0 ? t - 1 : t;
}
static double f64_ceil(double x) {
  double t = f64_trunc(x);
  return t != x && x > 0 ? t + 1 : t;
}
static double f64_nearest(double x) { /* round half to even */
  double t = f64_trunc(x), diff;
  if (t == x || x != x) return t;
  diff = x - t;          /* exact */
  if (diff < 0) diff = -diff;
  if (diff > 0.5 || (diff == 0.5 && ((u64)(t < 0 ? -t : t) & 1)))
    t += x < 0 ? -1.0 : 1.0;
  return t == 0 ? f64of(uf64(x) & 0x8000000000000000ull) : t;
}
/* Correctly rounded square root, one result bit per step. */
static double f64_sqrt(double x) {
  u64 b = uf64(x), m, q = 0, rem = 0, rq;
  int e, ex, i, k;
  if (x != x) return x + x;
  if (x == 0 || b == 0x7FF0000000000000ull) return x;
  if (b >> 63) return (x - x) / (x - x);
  e = (int)(b >> 52);
  m = b & ((1ull << 52) - 1);
  if (e == 0) {
    while (!(m >> 52)) { m <<= 1; e--; }
    e++;
  } else {
    m |= 1ull << 52;
  }
  ex = e - 1075;                      /* x = m * 2^ex, 2^52 <= m < 2^53 */
  if (ex & 1) { m <<= 1; ex--; }
  /* q = floor(sqrt(m * 2^56)): 55 bits, i.e. 53 plus a round bit and one more */
  for (i = 0; i < 56; i++) {
    int pos = 110 - 2 * i;
    u64 t;
    rem = rem << 2 | (pos >= 56 ? (m >> (pos - 56)) & 3 : 0);
    t = q << 2 | 1;
    q <<= 1;
    if (rem >= t) { rem -= t; q |= 1; }
  }
  rq = q >> 2;
  if ((q & 3) == 3 || ((q & 3) == 2 && (rem != 0 || (rq & 1)))) rq++;
  k = 2 + (ex - 56) / 2;              /* sqrt(x) = rq * 2^k */
  return f64of(((u64)(k + 1075) << 52) + (rq - (1ull << 52)));
}

static float f32_min(float a, float b) {
  if (a != a || b != b) return a + b;
  if (a == b) return f32of(uf32(a) | uf32(b));  /* min(-0, +0) = -0 */
  return a < b ? a : b;
}
static float f32_max(float a, float b) {
  if (a != a || b != b) return a + b;
  if (a == b) return f32of(uf32(a) & uf32(b));
  return a > b ? a : b;
}
static double f64_min(double a, double b) {
  if (a != a || b != b) return a + b;
  if (a == b) return f64of(uf64(a) | uf64(b));
  return a < b ? a : b;
}
static double f64_max(double a, double b) {
  if (a != a || b != b) return a + b;
  if (a == b) return f64of(uf64(a) & uf64(b));
  return a > b ? a : b;
}

/* Float to integer.  kind: 0 i32_s, 1 i32_u, 2 i64_s, 3 i64_u.
   Returns 0 and the value, 1 for NaN, 2 when out of range. */
static int f2i(double x, int kind, u64 *out) {
  if (x != x) return 1;
  switch (kind) {
  case 0:
    if (x <= -2147483649.0 || x >= 2147483648.0) return 2;
    *out = (u32)(i32)x;
    return 0;
  case 1:
    if (x <= -1.0 || x >= 4294967296.0) return 2;
    *out = (u32)x;
    return 0;
  case 2:
    if (x < -9223372036854775808.0 || x >= 9223372036854775808.0) return 2;
    *out = (u64)(i64)x;
    return 0;
  default:
    if (x <= -1.0 || x >= 18446744073709551616.0) return 2;
    *out = (u64)x;
    return 0;
  }
}
static u64 f2i_sat(double x, int kind) {
  static const u64 lo[4] = {0x80000000u, 0, 0x8000000000000000ull, 0};
  static const u64 hi[4] = {0x7FFFFFFFu, 0xFFFFFFFFu, 0x7FFFFFFFFFFFFFFFull, ~0ull};
  u64 v = 0;
  int r = f2i(x, kind, &v);
  return r == 0 ? v : r == 1 ? 0 : x < 0 ? lo[kind] : hi[kind];
}

/* ------------------------------------------------------------------------------------ */
/* The interpreter                                                                        */

/* Each handler is reached through the switch, or with GCC and clang through a table of
   label addresses (computed goto), whose copied jumps predict better. */
#if defined(__GNUC__) && !defined(WASM_SWITCH)
#define THREADED
#define LABEL(x) L_##x:
#else
#define LABEL(x)
#endif
#define CASE(x) case x: LABEL(x)

static void invoke(u32 fi) {
  Ins *const cb = code;
  u64 *const gl = globals;
  u8 *mem = g_mem;
  u64 msize = g_msize;
  u64 *fp = vstack, *nfp = vstack;
  Frame *csp = frames, *const cs_end = frames + MAX_FRAMES;
  const Func *f = &funcs[fi];
  Ins *pc = cb + f->entry, *I;
  u32 k;
#ifdef THREADED
  static void *tbl[1024];
#endif

  if (f->host) {
    g_host_func = f;
    f->host(vstack);
    return;
  }
  for (k = 0; k < f->nlocals; k++) fp[k] = 0;

#define TRAP(msg) trap(msg, pc)
#define D fp[I->d]
#define A fp[I->a]
#define B fp[I->b]
#define A32 ((u32)A)
#define B32 ((u32)B)
#define S32(x) ((i32)(u32)(x))
#define FA f32of(A)
#define FB f32of(B)
#define DA f64of(A)
#define DB f64of(B)
#define LOAD(op, T, conv)                                 \
  CASE(op) {                                              \
    u64 ea = (u64)A32 + I->b;                             \
    T v;                                                  \
    if (ea + sizeof(T) > msize) goto oob;                 \
    memcpy(&v, mem + ea, sizeof(T));                      \
    D = conv;                                             \
    break;                                                \
  }
#define STORE(op, T)                                      \
  CASE(op) {                                              \
    u64 ea = (u64)A32 + I->b;                             \
    T v = (T)D;                                           \
    if (ea + sizeof(T) > msize) goto oob;                 \
    memcpy(mem + ea, &v, sizeof(T));                      \
    break;                                                \
  }
#define IMM ((u64)(i64)(i32)I->b) /* sign-extended immediate */
#define CMP(op, T, OP)                                                   \
  CASE(op) D = (T)A OP (T)B; break;                                      \
  case op | 0x100: LABEL(op##_1) D = (T)A OP (T)IMM; break;              \
  case op | 0x200: LABEL(op##_2) if ((T)D OP (T)B) { pc = cb + I->a; continue; } break; \
  case op | 0x300: LABEL(op##_3) if ((T)D OP (T)IMM) { pc = cb + I->a; continue; } break;
#define BIN(op, T, body)                                                 \
  CASE(op) { T a = (T)A, b = (T)B; body; break; }                        \
  case op | 0x100: LABEL(op##_1) { T a = (T)A, b = (T)IMM; body; break; }
#define TRUNC(op, x, kind)                                                           \
  CASE(op) {                                                                         \
    u64 v = 0;                                                                       \
    int r = f2i(x, kind, &v);                                                        \
    if (r) TRAP(r == 1 ? "invalid conversion to integer" : "integer overflow");    \
    D = v;                                                                           \
    break;                                                                           \
  }

#ifdef THREADED
  if (!tbl[0]) {
    for (k = 0; k < 1024; k++) tbl[k] = &&L_bad;
#define T(x) tbl[x] = &&L_##x;
#define TB(x) T(x) tbl[x | 0x100] = &&L_##x##_1;
#define TC(x) TB(x) tbl[x | 0x200] = &&L_##x##_2; tbl[x | 0x300] = &&L_##x##_3;
    T(OP_UNREACHABLE) T(OP_BR) T(OP_BR_IF) T(OP_BR_UNLESS) T(OP_BR_TABLE) T(OP_RETURN) T(OP_CALL)
    T(OP_CALL_INDIRECT) T(OP_AUX) T(OP_COPY) T(OP_CONST32) T(OP_CONST64) T(OP_GLOBAL_GET)
    T(OP_GLOBAL_SET) T(OP_SELECT) T(OP_MEM_SIZE) T(OP_MEM_GROW) T(OP_MEM_COPY) T(OP_MEM_FILL)
    T(OP_MEM_INIT) T(OP_DATA_DROP) T(OP_TABLE_GET) T(OP_TABLE_SET) T(OP_TABLE_SIZE) T(OP_TABLE_GROW)
    T(OP_TABLE_FILL) T(OP_TABLE_COPY) T(OP_REF_IS_NULL)
    T(0x28) T(0x29) T(0x2A) T(0x2B) T(0x2C) T(0x2D) T(0x2E) T(0x2F) T(0x30) T(0x31) T(0x32) T(0x33)
    T(0x34) T(0x35) T(0x36) T(0x37) T(0x38) T(0x39) T(0x3A) T(0x3B) T(0x3C) T(0x3D) T(0x3E)
    TC(0x46) TC(0x47) TC(0x48) TC(0x49) TC(0x4A) TC(0x4B) TC(0x4C) TC(0x4D) TC(0x4E) TC(0x4F)
    TC(0x51) TC(0x52) TC(0x53) TC(0x54) TC(0x55) TC(0x56) TC(0x57) TC(0x58) TC(0x59) TC(0x5A)
    T(0x5B) T(0x5C) T(0x5D) T(0x5E) T(0x5F) T(0x60) T(0x61) T(0x62) T(0x63) T(0x64) T(0x65) T(0x66)
    T(0x67) T(0x68) T(0x69) TB(0x6A) TB(0x6B) TB(0x6C) TB(0x6D) TB(0x6E) TB(0x6F) TB(0x70) TB(0x71)
    TB(0x72) TB(0x73) TB(0x74) TB(0x75) TB(0x76) TB(0x77) TB(0x78) T(0x79) T(0x7A) T(0x7B) TB(0x7C)
    TB(0x7D) TB(0x7E) TB(0x7F) TB(0x80) TB(0x81) TB(0x82) TB(0x83) TB(0x84) TB(0x85) TB(0x86) TB(0x87)
    TB(0x88) TB(0x89) TB(0x8A) T(0x8B) T(0x8C) T(0x8D) T(0x8E) T(0x8F) T(0x90) T(0x91) T(0x92) T(0x93)
    T(0x94) T(0x95) T(0x96) T(0x97) T(0x98) T(0x99) T(0x9A) T(0x9B) T(0x9C) T(0x9D) T(0x9E) T(0x9F)
    T(0xA0) T(0xA1) T(0xA2) T(0xA3) T(0xA4) T(0xA5) T(0xA6) T(0xA7) T(0xA8) T(0xA9) T(0xAA) T(0xAB)
    T(0xAC) T(0xAD) T(0xAE) T(0xAF) T(0xB0) T(0xB1) T(0xB2) T(0xB3) T(0xB4) T(0xB5) T(0xB6) T(0xB7)
    T(0xB8) T(0xB9) T(0xBA) T(0xBB) T(0xBC) T(0xBD) T(0xBE) T(0xBF) T(0xC0) T(0xC1) T(0xC2) T(0xC3)
    T(0xC4) T(0xC5) T(0xC6) T(0xC7) T(0xC8) T(0xC9) T(0xCA) T(0xCB) T(0xCC)
#undef T
#undef TB
#undef TC
  }
#endif

  for (;;) {
    I = pc;
#ifdef THREADED
    goto *tbl[I->op]; /* the compiler copies this jump into every handler */
#endif
    switch (I->op) {
    /* control */
    CASE(OP_UNREACHABLE) TRAP("unreachable executed");
    CASE(OP_BR) pc = cb + I->a; continue;
    CASE(OP_BR_IF)
      if ((u32)D) { pc = cb + I->a; continue; }
      break;
    CASE(OP_BR_UNLESS)
      if (!(u32)D) { pc = cb + I->a; continue; }
      break;
    CASE(OP_BR_TABLE) {
      u32 i = (u32)D;
      if (i > I->b) i = I->b;
      pc = cb + pc[1 + i].a;
      continue;
    }
    CASE(OP_RETURN)
      if (csp == frames) return;
      csp--;
      pc = csp->pc;
      fp = csp->fp;
      continue;
    CASE(OP_CALL)
      f = &funcs[I->b];
      nfp = fp + I->a;
      goto call;
    CASE(OP_CALL_INDIRECT) {
      const Table *t = &tables[pc[1].a];
      u32 i = (u32)D, callee;
      if (i >= t->n) TRAP("undefined element (table index out of bounds)");
      callee = t->e[i];
      if (callee >= nfuncs) TRAP("uninitialized element"); /* NULLREF, or junk from table.set */
      f = &funcs[callee];
      if (types[f->type].canon != I->b) TRAP("indirect call type mismatch");
      nfp = fp + I->a;
      pc++;
      goto call;
    }
    CASE(OP_AUX) break;

    /* data movement */
    CASE(OP_COPY) D = A; break;
    CASE(OP_CONST32) D = I->a; break;
    CASE(OP_CONST64) D = (u64)I->b << 32 | I->a; break;
    CASE(OP_GLOBAL_GET) D = gl[I->a]; break;
    CASE(OP_GLOBAL_SET) gl[I->a] = D; break;
    CASE(OP_SELECT) D = (u32)fp[pc[1].a] ? A : B; pc += 2; continue;

    /* memory */
    LOAD(0x28, u32, v)
    LOAD(0x29, u64, v)
    LOAD(0x2A, u32, v)
    LOAD(0x2B, u64, v)
    LOAD(0x2C, i8, (u32)(i32)v)
    LOAD(0x2D, u8, v)
    LOAD(0x2E, i16, (u32)(i32)v)
    LOAD(0x2F, u16, v)
    LOAD(0x30, i8, (u64)(i64)v)
    LOAD(0x31, u8, v)
    LOAD(0x32, i16, (u64)(i64)v)
    LOAD(0x33, u16, v)
    LOAD(0x34, i32, (u64)(i64)v)
    LOAD(0x35, u32, v)
    STORE(0x36, u32)
    STORE(0x37, u64)
    STORE(0x38, u32)
    STORE(0x39, u64)
    STORE(0x3A, u8)
    STORE(0x3B, u16)
    STORE(0x3C, u8)
    STORE(0x3D, u16)
    STORE(0x3E, u32)
    CASE(OP_MEM_SIZE) D = msize / PAGE; break;
    CASE(OP_MEM_GROW)
      D = mem_grow(A32);
      mem = g_mem;
      msize = g_msize;
      break;
    CASE(OP_MEM_COPY) {
      u64 dst = (u32)D, src = A32, n = B32;
      if (src + n > msize || dst + n > msize) goto oob;
      memmove(mem + dst, mem + src, (size_t)n);
      break;
    }
    CASE(OP_MEM_FILL) {
      u64 dst = (u32)D, n = B32;
      if (dst + n > msize) goto oob;
      memset(mem + dst, (int)(u8)A, (size_t)n);
      break;
    }
    CASE(OP_MEM_INIT) {
      const Seg *s = &datas[pc[1].a];
      u64 dst = (u32)D, src = A32, n = B32;
      if (src + n > s->n || dst + n > msize) goto oob;
      if (n) memcpy(mem + dst, s->p + src, (size_t)n);
      pc += 2;
      continue;
    }
    CASE(OP_DATA_DROP) datas[I->a].n = 0; break;

    /* tables and references */
    CASE(OP_TABLE_GET) {
      const Table *t = &tables[I->b];
      if (A32 >= t->n) TRAP("out of bounds table access");
      D = t->e[A32];
      break;
    }
    CASE(OP_TABLE_SET) {
      Table *t = &tables[I->b];
      if (A32 >= t->n) TRAP("out of bounds table access");
      t->e[A32] = (u32)D;
      break;
    }
    CASE(OP_TABLE_SIZE) D = tables[I->a].n; break;
    CASE(OP_TABLE_GROW) {
      Table *t = &tables[pc[1].a];
      u32 n = B32, old = t->n, init = A32;
      if ((u64)old + n > t->max) {
        D = 0xFFFFFFFFu;
      } else {
        t->e = xrealloc(t->e, ((size_t)old + n) * sizeof *t->e);
        for (k = 0; k < n; k++) t->e[old + k] = init;
        t->n = old + n;
        D = old;
      }
      pc += 2;
      continue;
    }
    CASE(OP_TABLE_FILL) {
      Table *t = &tables[pc[1].a];
      u32 i = (u32)D, v = A32, n = B32;
      if ((u64)i + n > t->n) TRAP("out of bounds table access");
      for (k = 0; k < n; k++) t->e[i + k] = v;
      pc += 2;
      continue;
    }
    CASE(OP_TABLE_COPY) {
      Table *dt = &tables[pc[1].a], *st = &tables[pc[1].b];
      u32 dst = (u32)D, src = A32, n = B32;
      if ((u64)dst + n > dt->n || (u64)src + n > st->n) TRAP("out of bounds table access");
      memmove(dt->e + dst, st->e + src, (size_t)n * sizeof *dt->e);
      pc += 2;
      continue;
    }
    CASE(OP_REF_IS_NULL) D = A32 == NULLREF; break;

    /* integer comparisons and arithmetic, each also with an immediate b (op | 0x100);
       comparisons also fused with a following branch (op | 0x200, op | 0x300) */
    CMP(0x46, u32, ==)
    CMP(0x47, u32, !=)
    CMP(0x48, i32, <)
    CMP(0x49, u32, <)
    CMP(0x4A, i32, >)
    CMP(0x4B, u32, >)
    CMP(0x4C, i32, <=)
    CMP(0x4D, u32, <=)
    CMP(0x4E, i32, >=)
    CMP(0x4F, u32, >=)
    CMP(0x51, u64, ==)
    CMP(0x52, u64, !=)
    CMP(0x53, i64, <)
    CMP(0x54, u64, <)
    CMP(0x55, i64, >)
    CMP(0x56, u64, >)
    CMP(0x57, i64, <=)
    CMP(0x58, u64, <=)
    CMP(0x59, i64, >=)
    CMP(0x5A, u64, >=)
    CASE(0x67) D = clz32(A32); break;
    CASE(0x68) D = ctz32(A32); break;
    CASE(0x69) D = popcnt32(A32); break;
    BIN(0x6A, u32, D = a + b)
    BIN(0x6B, u32, D = a - b)
    BIN(0x6C, u32, D = a * b)
    BIN(0x6D, u32, if (!b) goto divz; if (a == 0x80000000u && b == 0xFFFFFFFFu) goto ovf; D = (u32)((i32)a / (i32)b))
    BIN(0x6E, u32, if (!b) goto divz; D = a / b)
    BIN(0x6F, u32, if (!b) goto divz; D = b == 0xFFFFFFFFu ? 0 : (u32)((i32)a % (i32)b))
    BIN(0x70, u32, if (!b) goto divz; D = a % b)
    BIN(0x71, u32, D = a & b)
    BIN(0x72, u32, D = a | b)
    BIN(0x73, u32, D = a ^ b)
    BIN(0x74, u32, D = a << (b & 31))
    BIN(0x75, u32, D = (u32)((i32)a >> (b & 31)))
    BIN(0x76, u32, D = a >> (b & 31))
    BIN(0x77, u32, D = a << (b & 31) | a >> ((32 - b) & 31))
    BIN(0x78, u32, D = a >> (b & 31) | a << ((32 - b) & 31))
    CASE(0x79) D = clz64(A); break;
    CASE(0x7A) D = ctz64(A); break;
    CASE(0x7B) D = popcnt64(A); break;
    BIN(0x7C, u64, D = a + b)
    BIN(0x7D, u64, D = a - b)
    BIN(0x7E, u64, D = a * b)
    BIN(0x7F, u64, if (!b) goto divz; if (a == 0x8000000000000000ull && b == ~0ull) goto ovf; D = (u64)((i64)a / (i64)b))
    BIN(0x80, u64, if (!b) goto divz; D = a / b)
    BIN(0x81, u64, if (!b) goto divz; D = b == ~0ull ? 0 : (u64)((i64)a % (i64)b))
    BIN(0x82, u64, if (!b) goto divz; D = a % b)
    BIN(0x83, u64, D = a & b)
    BIN(0x84, u64, D = a | b)
    BIN(0x85, u64, D = a ^ b)
    BIN(0x86, u64, D = a << (b & 63))
    BIN(0x87, u64, D = (u64)((i64)a >> (b & 63)))
    BIN(0x88, u64, D = a >> (b & 63))
    BIN(0x89, u64, D = a << (b & 63) | a >> ((64 - b) & 63))
    BIN(0x8A, u64, D = a >> (b & 63) | a << ((64 - b) & 63))
    /* f32, f64 comparisons */
    CASE(0x5B) D = FA == FB; break;
    CASE(0x5C) D = FA != FB; break;
    CASE(0x5D) D = FA < FB; break;
    CASE(0x5E) D = FA > FB; break;
    CASE(0x5F) D = FA <= FB; break;
    CASE(0x60) D = FA >= FB; break;
    CASE(0x61) D = DA == DB; break;
    CASE(0x62) D = DA != DB; break;
    CASE(0x63) D = DA < DB; break;
    CASE(0x64) D = DA > DB; break;
    CASE(0x65) D = DA <= DB; break;
    CASE(0x66) D = DA >= DB; break;
    /* f32 arithmetic */
    CASE(0x8B) D = A32 & 0x7FFFFFFFu; break;
    CASE(0x8C) D = A32 ^ 0x80000000u; break;
    CASE(0x8D) D = uf32((float)f64_ceil(FA)); break;
    CASE(0x8E) D = uf32((float)f64_floor(FA)); break;
    CASE(0x8F) D = uf32((float)f64_trunc(FA)); break;
    CASE(0x90) D = uf32((float)f64_nearest(FA)); break;
    CASE(0x91) D = uf32((float)f64_sqrt(FA)); break;
    CASE(0x92) D = uf32(FA + FB); break;
    CASE(0x93) D = uf32(FA - FB); break;
    CASE(0x94) D = uf32(FA * FB); break;
    CASE(0x95) D = uf32(FA / FB); break;
    CASE(0x96) D = uf32(f32_min(FA, FB)); break;
    CASE(0x97) D = uf32(f32_max(FA, FB)); break;
    CASE(0x98) D = (A32 & 0x7FFFFFFFu) | (B32 & 0x80000000u); break;
    /* f64 arithmetic */
    CASE(0x99) D = A & 0x7FFFFFFFFFFFFFFFull; break;
    CASE(0x9A) D = A ^ 0x8000000000000000ull; break;
    CASE(0x9B) D = uf64(f64_ceil(DA)); break;
    CASE(0x9C) D = uf64(f64_floor(DA)); break;
    CASE(0x9D) D = uf64(f64_trunc(DA)); break;
    CASE(0x9E) D = uf64(f64_nearest(DA)); break;
    CASE(0x9F) D = uf64(f64_sqrt(DA)); break;
    CASE(0xA0) D = uf64(DA + DB); break;
    CASE(0xA1) D = uf64(DA - DB); break;
    CASE(0xA2) D = uf64(DA * DB); break;
    CASE(0xA3) D = uf64(DA / DB); break;
    CASE(0xA4) D = uf64(f64_min(DA, DB)); break;
    CASE(0xA5) D = uf64(f64_max(DA, DB)); break;
    CASE(0xA6) D = (A & 0x7FFFFFFFFFFFFFFFull) | (B & 0x8000000000000000ull); break;
    /* conversions */
    CASE(0xA7) D = A32; break;
    TRUNC(0xA8, FA, 0)
    TRUNC(0xA9, FA, 1)
    TRUNC(0xAA, DA, 0)
    TRUNC(0xAB, DA, 1)
    CASE(0xAC) D = (u64)(i64)S32(A); break;
    CASE(0xAD) D = A32; break;
    TRUNC(0xAE, FA, 2)
    TRUNC(0xAF, FA, 3)
    TRUNC(0xB0, DA, 2)
    TRUNC(0xB1, DA, 3)
    CASE(0xB2) D = uf32((float)S32(A)); break;
    CASE(0xB3) D = uf32((float)A32); break;
    CASE(0xB4) D = uf32((float)(i64)A); break;
    CASE(0xB5) D = uf32((float)A); break;
    CASE(0xB6) D = uf32((float)DA); break;
    CASE(0xB7) D = uf64((double)S32(A)); break;
    CASE(0xB8) D = uf64((double)A32); break;
    CASE(0xB9) D = uf64((double)(i64)A); break;
    CASE(0xBA) D = uf64((double)A); break;
    CASE(0xBB) D = uf64((double)FA); break;
    CASE(0xBC) CASE(0xBE) D = A32; break; /* reinterpret: the bits stay */
    CASE(0xBD) CASE(0xBF) D = A; break;
    CASE(0xC0) D = (u32)(i32)(i8)A32; break;
    CASE(0xC1) D = (u32)(i32)(i16)A32; break;
    CASE(0xC2) D = (u64)(i64)(i8)A; break;
    CASE(0xC3) D = (u64)(i64)(i16)A; break;
    CASE(0xC4) D = (u64)(i64)(i32)A; break;
    CASE(0xC5) D = f2i_sat(FA, 0); break;
    CASE(0xC6) D = f2i_sat(FA, 1); break;
    CASE(0xC7) D = f2i_sat(DA, 0); break;
    CASE(0xC8) D = f2i_sat(DA, 1); break;
    CASE(0xC9) D = f2i_sat(FA, 2); break;
    CASE(0xCA) D = f2i_sat(FA, 3); break;
    CASE(0xCB) D = f2i_sat(DA, 2); break;
    CASE(0xCC) D = f2i_sat(DA, 3); break;
    default: LABEL(bad) TRAP("bad internal opcode");
    }
    pc++;
    continue;

  call:
    if (f->host) {
      g_host_func = f;
      k = f->host(nfp);
      if (f->nr) nfp[0] = k;
      pc++;
      continue;
    }
    if ((size_t)(nfp - vstack) + f->frame > STACK_SLOTS || csp == cs_end) TRAP("call stack exhausted");
    for (k = f->np; k < f->nlocals; k++) nfp[k] = 0;
    csp->pc = pc + 1;
    csp->fp = fp;
    csp++;
    fp = nfp;
    pc = cb + f->entry;
    continue;

  oob:
    TRAP("out of bounds memory access");
  divz:
    TRAP("integer divide by zero");
  ovf:
    TRAP("integer overflow");
  }
#undef TRAP
#undef D
#undef A
#undef B
}

/* ------------------------------------------------------------------------------------ */
/* WASI preview 1                                                                         */

typedef struct {
  int host;       /* host file descriptor, -1 when the slot is free */
  char *preopen;  /* guest name of a preopened directory */
  DIR *dir;       /* for fd_readdir */
} Fd;

static Fd *fds;
static u32 nfds;
static int g_argc, g_envc;
static char **g_argv, **g_envv;

#define ARG(i) ((u32)a[i])
#define EFAULT_ 21
#define EBADF_ 8
#define EINVAL_ 28
#define ALL_RIGHTS 0x1FFFFFFFull

static u8 *gp(u64 p, u64 n) { return p + n <= g_msize ? g_mem + p : NULL; }
static u32 ld32(const u8 *p) { u32 v; memcpy(&v, p, 4); return v; }
static u64 ld64(const u8 *p) { u64 v; memcpy(&v, p, 8); return v; }
static void st16(u8 *p, u16 v) { memcpy(p, &v, 2); }
static void st32(u8 *p, u32 v) { memcpy(p, &v, 4); }
static void st64(u8 *p, u64 v) { memcpy(p, &v, 8); }

static u32 werr(int e) {
  static const int map[][2] = {
    {E2BIG, 1}, {EACCES, 2}, {EADDRINUSE, 3}, {EAGAIN, 6}, {EALREADY, 7}, {EBADF, 8},
    {EBUSY, 10}, {ECHILD, 12}, {EDEADLK, 16}, {EDOM, 18}, {EEXIST, 20}, {EFAULT, 21},
    {EFBIG, 22}, {EILSEQ, 25}, {EINTR, 27}, {EINVAL, 28}, {EIO, 29}, {EISDIR, 31},
    {ELOOP, 32}, {EMFILE, 33}, {EMLINK, 34}, {ENAMETOOLONG, 37}, {ENFILE, 41},
    {ENODEV, 43}, {ENOENT, 44}, {ENOEXEC, 45}, {ENOLCK, 46}, {ENOMEM, 48}, {ENOSPC, 51},
    {ENOSYS, 52}, {ENOTDIR, 54}, {ENOTEMPTY, 55}, {ENOTSUP, 58}, {ENOTTY, 59}, {ENXIO, 60},
    {EOVERFLOW, 61}, {EPERM, 63}, {EPIPE, 64}, {ERANGE, 68}, {EROFS, 69}, {ESPIPE, 70},
    {ESRCH, 71}, {ETIMEDOUT, 73}, {ETXTBSY, 74}, {EXDEV, 75},
  };
  size_t i;
  for (i = 0; i < sizeof map / sizeof map[0]; i++)
    if (map[i][0] == e) return (u32)map[i][1];
  return 29; /* EIO */
}

static Fd *getfd(u32 fd) { return fd < nfds && fds[fd].host >= 0 ? &fds[fd] : NULL; }

static u32 newfd(int host, const char *preopen) {
  u32 i;
  for (i = 0; i < nfds && fds[i].host >= 0; i++) {}
  if (i == nfds) fds = xrealloc(fds, ++nfds * sizeof *fds);
  fds[i].host = host;
  fds[i].preopen = preopen ? strcpy(xcalloc(strlen(preopen) + 1, 1), preopen) : NULL;
  fds[i].dir = NULL;
  return i;
}

/* Copies a guest path into buf as a C string. */
static u32 gpath(u32 p, u32 n, char *buf, size_t cap) {
  const u8 *s = gp(p, n);
  if (!s) return EFAULT_;
  if (n >= cap) return 37; /* ENAMETOOLONG */
  memcpy(buf, s, n);
  buf[n] = 0;
  if (memchr(buf, 0, n)) return 25; /* EILSEQ */
  return 0;
}

static u8 filetype(mode_t m) {
  return S_ISREG(m) ? 4 : S_ISDIR(m) ? 3 : S_ISCHR(m) ? 2 : S_ISBLK(m) ? 1 : S_ISLNK(m) ? 7 : S_ISSOCK(m) ? 6 : 0;
}

#ifdef __APPLE__
#define ST_NS(st, x) ((u64)(st).st_##x##timespec.tv_sec * 1000000000ull + (u64)(st).st_##x##timespec.tv_nsec)
#else
#define ST_NS(st, x) ((u64)(st).st_##x##tim.tv_sec * 1000000000ull + (u64)(st).st_##x##tim.tv_nsec)
#endif

static void put_filestat(u8 *p, const struct stat *st) {
  memset(p, 0, 64);
  st64(p, (u64)st->st_dev);
  st64(p + 8, (u64)st->st_ino);
  p[16] = filetype(st->st_mode);
  st64(p + 24, (u64)st->st_nlink);
  st64(p + 32, (u64)st->st_size);
  st64(p + 40, ST_NS(*st, a));
  st64(p + 48, ST_NS(*st, m));
  st64(p + 56, ST_NS(*st, c));
}

static u32 strs_sizes(int n, char **v, u32 pn, u32 psz) {
  u8 *cnt = gp(pn, 4), *sz = gp(psz, 4);
  u32 total = 0;
  int i;
  if (!cnt || !sz) return EFAULT_;
  for (i = 0; i < n; i++) total += (u32)strlen(v[i]) + 1;
  st32(cnt, (u32)n);
  st32(sz, total);
  return 0;
}

static u32 strs_get(int n, char **v, u32 pv, u32 pbuf) {
  int i;
  for (i = 0; i < n; i++) {
    u32 len = (u32)strlen(v[i]) + 1;
    u8 *e = gp((u64)pv + 4u * (u64)i, 4), *b = gp(pbuf, len);
    if (!e || !b) return EFAULT_;
    st32(e, pbuf);
    memcpy(b, v[i], len);
    pbuf += len;
  }
  return 0;
}

static u32 w_args_sizes_get(u64 *a) { return strs_sizes(g_argc, g_argv, ARG(0), ARG(1)); }
static u32 w_args_get(u64 *a) { return strs_get(g_argc, g_argv, ARG(0), ARG(1)); }
static u32 w_environ_sizes_get(u64 *a) { return strs_sizes(g_envc, g_envv, ARG(0), ARG(1)); }
static u32 w_environ_get(u64 *a) { return strs_get(g_envc, g_envv, ARG(0), ARG(1)); }

/* fd_read, fd_write, fd_pread, fd_pwrite: (fd, iovs, iovs_len, [offset], result) */
static u32 rw(u64 *a, int wr, int pos) {
  Fd *f = getfd(ARG(0));
  u32 iovs = ARG(1), n = ARG(2), i;
  u64 off = pos ? a[3] : 0, total = 0;
  u8 *res = gp(ARG(pos ? 4 : 3), 4);
  if (!f) return EBADF_;
  if (!res) return EFAULT_;
  for (i = 0; i < n; i++) {
    u8 *v = gp((u64)iovs + 8ull * i, 8), *buf;
    u32 len;
    ssize_t got;
    if (!v) return EFAULT_;
    len = ld32(v + 4);
    if (!(buf = gp(ld32(v), len))) return EFAULT_;
    if (!len) continue;
    if (wr) got = pos ? pwrite(f->host, buf, len, (off_t)(off + total)) : write(f->host, buf, len);
    else got = pos ? pread(f->host, buf, len, (off_t)(off + total)) : read(f->host, buf, len);
    if (got < 0) {
      if (total) break;
      return werr(errno);
    }
    total += (u64)got;
    if ((u32)got < len) break;
  }
  st32(res, (u32)total);
  return 0;
}
static u32 w_fd_read(u64 *a) { return rw(a, 0, 0); }
static u32 w_fd_write(u64 *a) { return rw(a, 1, 0); }
static u32 w_fd_pread(u64 *a) { return rw(a, 0, 1); }
static u32 w_fd_pwrite(u64 *a) { return rw(a, 1, 1); }

static u32 w_fd_close(u64 *a) {
  Fd *f = getfd(ARG(0));
  if (!f) return EBADF_;
  if (f->dir) closedir(f->dir);
  close(f->host);
  free(f->preopen);
  f->host = -1;
  f->preopen = NULL;
  f->dir = NULL;
  return 0;
}

static u32 w_fd_seek(u64 *a) { /* (fd, offset, whence, result) */
  Fd *f = getfd(ARG(0));
  u8 *res = gp(ARG(3), 8);
  off_t r;
  int wh = ARG(2) == 0 ? SEEK_SET : ARG(2) == 1 ? SEEK_CUR : ARG(2) == 2 ? SEEK_END : -1;
  if (!f) return EBADF_;
  if (!res) return EFAULT_;
  if (wh < 0) return EINVAL_;
  if ((r = lseek(f->host, (off_t)(i64)a[1], wh)) < 0) return werr(errno);
  st64(res, (u64)r);
  return 0;
}

static u32 w_fd_tell(u64 *a) {
  Fd *f = getfd(ARG(0));
  u8 *res = gp(ARG(1), 8);
  off_t r;
  if (!f) return EBADF_;
  if (!res) return EFAULT_;
  if ((r = lseek(f->host, 0, SEEK_CUR)) < 0) return werr(errno);
  st64(res, (u64)r);
  return 0;
}

static u32 w_fd_sync(u64 *a) {
  Fd *f = getfd(ARG(0));
  if (!f) return EBADF_;
  return fsync(f->host) ? werr(errno) : 0;
}

static u32 w_fd_fdstat_get(u64 *a) {
  Fd *f = getfd(ARG(0));
  u8 *p = gp(ARG(1), 24);
  struct stat st;
  int fl;
  u64 rights = ALL_RIGHTS;
  if (!f) return EBADF_;
  if (!p) return EFAULT_;
  if (fstat(f->host, &st)) return werr(errno);
  fl = fcntl(f->host, F_GETFL);
  memset(p, 0, 24);
  p[0] = filetype(st.st_mode);
  st16(p + 2, (u16)((fl >= 0 && (fl & O_APPEND) ? 1 : 0) | (fl >= 0 && (fl & O_NONBLOCK) ? 4 : 0)));
  if (isatty(f->host)) rights &= ~(u64)((1 << 2) | (1 << 5)); /* no seek/tell: wasi-libc's isatty */
  st64(p + 8, rights);
  st64(p + 16, ALL_RIGHTS);
  return 0;
}

static u32 w_fd_fdstat_set_flags(u64 *a) {
  Fd *f = getfd(ARG(0));
  int fl;
  if (!f) return EBADF_;
  if ((fl = fcntl(f->host, F_GETFL)) < 0) return werr(errno);
  fl &= ~(O_APPEND | O_NONBLOCK);
  if (ARG(1) & 1) fl |= O_APPEND;
  if (ARG(1) & 4) fl |= O_NONBLOCK;
  return fcntl(f->host, F_SETFL, fl) < 0 ? werr(errno) : 0;
}

static u32 w_fd_filestat_get(u64 *a) {
  Fd *f = getfd(ARG(0));
  u8 *p = gp(ARG(1), 64);
  struct stat st;
  if (!f) return EBADF_;
  if (!p) return EFAULT_;
  if (fstat(f->host, &st)) return werr(errno);
  put_filestat(p, &st);
  return 0;
}

static u32 w_fd_filestat_set_size(u64 *a) {
  Fd *f = getfd(ARG(0));
  if (!f) return EBADF_;
  return ftruncate(f->host, (off_t)a[1]) ? werr(errno) : 0;
}

static u32 w_fd_prestat_get(u64 *a) {
  Fd *f = getfd(ARG(0));
  u8 *p = gp(ARG(1), 8);
  if (!f || !f->preopen) return EBADF_;
  if (!p) return EFAULT_;
  memset(p, 0, 8);
  st32(p + 4, (u32)strlen(f->preopen));
  return 0;
}

static u32 w_fd_prestat_dir_name(u64 *a) {
  Fd *f = getfd(ARG(0));
  u8 *p = gp(ARG(1), ARG(2));
  size_t n;
  if (!f || !f->preopen) return EBADF_;
  if (!p) return EFAULT_;
  n = strlen(f->preopen);
  if (ARG(2) < n) return EINVAL_;
  memcpy(p, f->preopen, n);
  return 0;
}

/* (fd, buf, buf_len, cookie, bufused): entries are a 24-byte dirent and the name;
   the cookie is the index of the next entry; a full buffer means "call again". */
static u32 w_fd_readdir(u64 *a) {
  Fd *f = getfd(ARG(0));
  u32 len = ARG(2), used = 0;
  u8 *buf = gp(ARG(1), len), *res = gp(ARG(4), 4);
  u64 idx = 0;
  struct dirent *de;
  if (!f) return EBADF_;
  if (!buf || !res) return EFAULT_;
  if (!f->dir) {
    int h = openat(f->host, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC); /* fdopendir owns it */
    if (h < 0) return werr(errno);
    if (!(f->dir = fdopendir(h))) {
      close(h);
      return werr(errno);
    }
  }
  rewinddir(f->dir);
  while (used < len && (de = readdir(f->dir)) != NULL) {
    u8 ent[24];
    struct stat st;
    u32 nlen = (u32)strlen(de->d_name), n;
    if (idx++ < a[3]) continue;
    memset(ent, 0, sizeof ent);
    st64(ent, idx);
    st64(ent + 8, (u64)de->d_ino);
    st32(ent + 16, nlen);
    if (fstatat(dirfd(f->dir), de->d_name, &st, AT_SYMLINK_NOFOLLOW) == 0) ent[20] = filetype(st.st_mode);
    n = len - used < 24 ? len - used : 24;
    memcpy(buf + used, ent, n);
    used += n;
    n = len - used < nlen ? len - used : nlen;
    memcpy(buf + used, de->d_name, n);
    used += n;
  }
  st32(res, used);
  return 0;
}

static u32 w_path_open(u64 *a) {
  /* (dirfd, lookupflags, path, path_len, oflags, rights, rights_inheriting, fdflags, result) */
  Fd *dir = getfd(ARG(0));
  u32 oflags = ARG(4), fdflags = ARG(7), e;
  u64 rights = a[5];
  u8 *res = gp(ARG(8), 4);
  char path[4096];
  int fl = O_CLOEXEC, h;
  int rd = (rights & ((1u << 1) | (1u << 14))) != 0, wr = (rights & (1u << 6)) != 0;
  if (!dir) return EBADF_;
  if (!res) return EFAULT_;
  if ((e = gpath(ARG(2), ARG(3), path, sizeof path))) return e;
  if (oflags & 2) {
    fl |= O_DIRECTORY | O_RDONLY;
  } else {
    fl |= wr ? (rd ? O_RDWR : O_WRONLY) : O_RDONLY;
  }
  if (oflags & 1) fl |= O_CREAT;
  if (oflags & 4) fl |= O_EXCL;
  if (oflags & 8) fl |= O_TRUNC;
  if (fdflags & 1) fl |= O_APPEND;
  if (fdflags & 4) fl |= O_NONBLOCK;
  if (fdflags & (2 | 8 | 16)) fl |= O_SYNC;
  if (!(ARG(1) & 1)) fl |= O_NOFOLLOW;
  if ((h = openat(dir->host, path, fl, 0666)) < 0) return werr(errno);
  st32(res, newfd(h, NULL));
  return 0;
}

static u32 w_path_filestat_get(u64 *a) { /* (fd, lookupflags, path, path_len, result) */
  Fd *dir = getfd(ARG(0));
  u8 *p = gp(ARG(4), 64);
  char path[4096];
  struct stat st;
  u32 e;
  if (!dir) return EBADF_;
  if (!p) return EFAULT_;
  if ((e = gpath(ARG(2), ARG(3), path, sizeof path))) return e;
  if (fstatat(dir->host, path, &st, (ARG(1) & 1) ? 0 : AT_SYMLINK_NOFOLLOW)) return werr(errno);
  put_filestat(p, &st);
  return 0;
}

/* path_create_directory, path_remove_directory, path_unlink_file: (fd, path, path_len) */
static u32 path_op(u64 *a, int what) {
  Fd *dir = getfd(ARG(0));
  char path[4096];
  u32 e;
  int r;
  if (!dir) return EBADF_;
  if ((e = gpath(ARG(1), ARG(2), path, sizeof path))) return e;
  r = what == 0 ? mkdirat(dir->host, path, 0777) : unlinkat(dir->host, path, what == 1 ? AT_REMOVEDIR : 0);
  if (r && what == 2 && errno == EPERM) { /* macOS: unlink of a directory; WASI wants EISDIR */
    struct stat st;
    if (fstatat(dir->host, path, &st, AT_SYMLINK_NOFOLLOW) == 0 && S_ISDIR(st.st_mode)) return 31;
    errno = EPERM;
  }
  return r ? werr(errno) : 0;
}
static u32 w_path_create_directory(u64 *a) { return path_op(a, 0); }
static u32 w_path_remove_directory(u64 *a) { return path_op(a, 1); }
static u32 w_path_unlink_file(u64 *a) { return path_op(a, 2); }

static u32 w_path_rename(u64 *a) { /* (fd, old, old_len, new_fd, new, new_len) */
  Fd *d1 = getfd(ARG(0)), *d2 = getfd(ARG(3));
  char p1[4096], p2[4096];
  u32 e;
  if (!d1 || !d2) return EBADF_;
  if ((e = gpath(ARG(1), ARG(2), p1, sizeof p1)) || (e = gpath(ARG(4), ARG(5), p2, sizeof p2))) return e;
  return renameat(d1->host, p1, d2->host, p2) ? werr(errno) : 0;
}

static u32 w_path_readlink(u64 *a) { /* (fd, path, path_len, buf, buf_len, result) */
  Fd *dir = getfd(ARG(0));
  char path[4096];
  u8 *buf = gp(ARG(3), ARG(4)), *res = gp(ARG(5), 4);
  ssize_t n;
  u32 e;
  if (!dir) return EBADF_;
  if (!buf || !res) return EFAULT_;
  if ((e = gpath(ARG(1), ARG(2), path, sizeof path))) return e;
  if ((n = readlinkat(dir->host, path, (char *)buf, ARG(4))) < 0) return werr(errno);
  st32(res, (u32)n);
  return 0;
}

static int clock_id(u32 id, clockid_t *c) {
  switch (id) {
  case 0: *c = CLOCK_REALTIME; return 1;
  case 1: *c = CLOCK_MONOTONIC; return 1;
#ifdef CLOCK_PROCESS_CPUTIME_ID /* optional in POSIX */
  case 2: *c = CLOCK_PROCESS_CPUTIME_ID; return 1;
#endif
#ifdef CLOCK_THREAD_CPUTIME_ID
  case 3: *c = CLOCK_THREAD_CPUTIME_ID; return 1;
#endif
  default: return 0;
  }
}

static u64 ts_ns(const struct timespec *t) { return (u64)t->tv_sec * 1000000000ull + (u64)t->tv_nsec; }

static u32 w_clock_res_get(u64 *a) {
  clockid_t c;
  struct timespec t;
  u8 *p = gp(ARG(1), 8);
  if (!clock_id(ARG(0), &c)) return EINVAL_;
  if (!p) return EFAULT_;
  if (clock_getres(c, &t)) return werr(errno);
  st64(p, ts_ns(&t));
  return 0;
}

static u32 w_clock_time_get(u64 *a) { /* (id, precision, result) */
  clockid_t c;
  struct timespec t;
  u8 *p = gp(ARG(2), 8);
  if (!clock_id(ARG(0), &c)) return EINVAL_;
  if (!p) return EFAULT_;
  if (clock_gettime(c, &t)) return werr(errno);
  st64(p, ts_ns(&t));
  return 0;
}

static u32 w_random_get(u64 *a) {
  static int fd = -1;
  u8 *p = gp(ARG(0), ARG(1));
  u32 done = 0;
  if (!p) return EFAULT_;
  if (fd < 0 && (fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC)) < 0) return werr(errno);
  while (done < ARG(1)) {
    ssize_t n = read(fd, p + done, ARG(1) - done);
    if (n <= 0) return n < 0 ? werr(errno) : 29;
    done += (u32)n;
  }
  return 0;
}

/* Only clock subscriptions: sleep until the earliest one is due. */
static u32 w_poll_oneoff(u64 *a) { /* (in, out, nsubscriptions, nevents) */
  u32 n = ARG(2), i, nev = 0;
  u8 *in = gp(ARG(0), 48ull * n), *out = gp(ARG(1), 32ull * n), *res = gp(ARG(3), 4);
  u64 wait = ~0ull;
  struct timespec t;
  if (!n) return EINVAL_;
  if (!in || !out || !res) return EFAULT_;
  for (i = 0; i < n; i++) {
    const u8 *s = in + 48 * i;
    clockid_t c;
    u64 w = ld64(s + 24);
    if (s[8] != 0) return 52; /* fd subscriptions are not supported */
    if (!clock_id(ld32(s + 16), &c)) return EINVAL_;
    if (s[40] & 1) { /* absolute time */
      clock_gettime(c, &t);
      w = w > ts_ns(&t) ? w - ts_ns(&t) : 0;
    }
    if (w < wait) wait = w;
  }
  t.tv_sec = (time_t)(wait / 1000000000ull);
  t.tv_nsec = (long)(wait % 1000000000ull);
  while (nanosleep(&t, &t) && errno == EINTR) {}
  for (i = 0; i < n; i++) {
    u8 *ev = out + 32 * nev++;
    memset(ev, 0, 32);
    memcpy(ev, in + 48 * i, 8); /* userdata */
    ev[10] = 0;                 /* eventtype clock */
  }
  st32(res, nev);
  return 0;
}

static u32 w_proc_exit(u64 *a) {
  fflush(stdout);
  exit((int)ARG(0));
}

static u32 w_sched_yield(u64 *a) {
  (void)a;
  return 0;
}

static u32 w_nosys(u64 *a) {
  (void)a;
  return 52; /* ENOSYS */
}

static u32 w_missing(u64 *a) {
  char msg[300];
  (void)a;
  snprintf(msg, sizeof msg, "call to unimplemented import %s", g_host_func->name);
  trap_in(msg, (u32)(g_host_func - funcs));
}

/* name, implementation, parameter types (i = i32, I = i64); all but proc_exit return an i32 errno */
static const struct { const char *name; HostFn fn; const char *params; } wasi_fns[] = {
  {"args_get", w_args_get, "ii"},
  {"args_sizes_get", w_args_sizes_get, "ii"},
  {"environ_get", w_environ_get, "ii"},
  {"environ_sizes_get", w_environ_sizes_get, "ii"},
  {"clock_res_get", w_clock_res_get, "ii"},
  {"clock_time_get", w_clock_time_get, "iIi"},
  {"fd_close", w_fd_close, "i"},
  {"fd_datasync", w_fd_sync, "i"},
  {"fd_fdstat_get", w_fd_fdstat_get, "ii"},
  {"fd_fdstat_set_flags", w_fd_fdstat_set_flags, "ii"},
  {"fd_filestat_get", w_fd_filestat_get, "ii"},
  {"fd_filestat_set_size", w_fd_filestat_set_size, "iI"},
  {"fd_pread", w_fd_pread, "iiiIi"},
  {"fd_prestat_get", w_fd_prestat_get, "ii"},
  {"fd_prestat_dir_name", w_fd_prestat_dir_name, "iii"},
  {"fd_pwrite", w_fd_pwrite, "iiiIi"},
  {"fd_read", w_fd_read, "iiii"},
  {"fd_readdir", w_fd_readdir, "iiiIi"},
  {"fd_seek", w_fd_seek, "iIii"},
  {"fd_sync", w_fd_sync, "i"},
  {"fd_tell", w_fd_tell, "ii"},
  {"fd_write", w_fd_write, "iiii"},
  {"path_create_directory", w_path_create_directory, "iii"},
  {"path_filestat_get", w_path_filestat_get, "iiiii"},
  {"path_open", w_path_open, "iiiiiIIii"},
  {"path_readlink", w_path_readlink, "iiiiii"},
  {"path_remove_directory", w_path_remove_directory, "iii"},
  {"path_rename", w_path_rename, "iiiiii"},
  {"path_unlink_file", w_path_unlink_file, "iii"},
  {"poll_oneoff", w_poll_oneoff, "iiii"},
  {"proc_exit", w_proc_exit, "i"},
  {"random_get", w_random_get, "ii"},
  {"sched_yield", w_sched_yield, ""},
};

/* ------------------------------------------------------------------------------------ */
/* Loading and instantiation                                                              */

static u32 name(Rd *r, const u8 **p) {
  u32 n = ru32(r);
  *p = rbytes(r, n);
  return n;
}

static void limits(Rd *r, u32 *min, u32 *max, u32 dflt_max) {
  u8 flags = rd8(r);
  if (flags > 1) die("unsupported limits (shared or 64-bit)");
  *min = ru32(r);
  *max = flags ? ru32(r) : dflt_max;
}

static void add_func(u32 type) {
  Func *f;
  if (type >= ntypes) die("bad type index");
  funcs = xrealloc(funcs, (nfuncs + 1) * sizeof *funcs);
  f = &funcs[nfuncs++];
  memset(f, 0, sizeof *f);
  f->type = type;
  f->np = types[type].np;
  f->nr = types[type].nr;
}

static u32 load(const u8 *buf, size_t len) {
  Rd r = {buf, buf + len};
  u32 start = NONE, entry = NONE, i, j, n;
  u8 last = 0;
  if (len < 8 || memcmp(buf, "\0asm\1\0\0\0", 8)) die("not a WebAssembly binary module (version 1)");
  r.p += 8;
  while (r.p < r.end) {
    u8 id = rd8(&r);
    u32 size = ru32(&r);
    Rd s;
    s.p = rbytes(&r, size);
    s.end = s.p + size;
    if (id != 0) { /* sections come in order, each at most once; datacount (12) sits before code */
      u8 rank = id == 12 ? 10 : id < 10 ? id : id + 1;
      if (rank <= last) die("section %u out of order", id);
      last = rank;
    }
    switch (id) {
    case 0: break; /* custom */
    case 1:
      ntypes = ru32(&s);
      types = xcalloc(ntypes, sizeof *types);
      for (i = 0; i < ntypes; i++) {
        Type *t = &types[i];
        if (rd8(&s) != 0x60) die("bad function type");
        t->np = ru32(&s);
        t->p = rbytes(&s, t->np);
        t->nr = ru32(&s);
        t->r = rbytes(&s, t->nr);
        t->canon = i;
        for (j = 0; j < i; j++)
          if (types[j].np == t->np && types[j].nr == t->nr && !memcmp(types[j].p, t->p, t->np) &&
              !memcmp(types[j].r, t->r, t->nr)) {
            t->canon = types[j].canon;
            break;
          }
      }
      break;
    case 2:
      for (n = ru32(&s); n; n--) {
        const u8 *mod, *fld;
        u32 ml = name(&s, &mod), fl = name(&s, &fld), k;
        u8 kind = rd8(&s);
        Func *f;
        if (ml != 22 || memcmp(mod, "wasi_snapshot_preview1", 22))
          die("unsupported import %.*s.%.*s (only wasi_snapshot_preview1 is provided)", (int)ml, mod, (int)fl, fld);
        if (kind != 0) die("unsupported import %.*s (not a function)", (int)fl, fld);
        add_func(ru32(&s));
        nimports++;
        f = &funcs[nfuncs - 1];
        f->name = xcalloc(fl + 1, 1);
        memcpy(f->name, fld, fl);
        for (k = 0; k < sizeof wasi_fns / sizeof wasi_fns[0]; k++)
          if (!strcmp(wasi_fns[k].name, f->name)) {
            const Type *t = &types[f->type];
            const char *ps = wasi_fns[k].params;
            u32 nr = wasi_fns[k].fn == w_proc_exit ? 0 : 1;
            int ok = t->np == strlen(ps) && t->nr == nr && (nr == 0 || t->r[0] == 0x7F);
            for (j = 0; ok && j < t->np; j++) ok = t->p[j] == (ps[j] == 'I' ? 0x7E : 0x7F);
            if (!ok) die("import %s has the wrong signature", f->name);
            f->host = wasi_fns[k].fn;
          }
        if (!f->host) f->host = f->nr == 1 && types[f->type].r[0] == 0x7F ? w_nosys : w_missing;
        if (f->nr > 1) die("import %s returns several values", f->name);
      }
      break;
    case 3:
      for (n = ru32(&s); n; n--) add_func(ru32(&s));
      break;
    case 4:
      ntables = ru32(&s);
      tables = xcalloc(ntables, sizeof *tables);
      for (i = 0; i < ntables; i++) {
        rd8(&s); /* reference type */
        limits(&s, &tables[i].n, &tables[i].max, 0xFFFFFFFFu);
        if (tables[i].n > (1u << 26)) die("table too large");
        tables[i].e = xcalloc(tables[i].n, sizeof(u32));
        for (j = 0; j < tables[i].n; j++) tables[i].e[j] = NULLREF;
      }
      break;
    case 5: {
      u32 min, max;
      n = ru32(&s);
      if (n > 1) die("multiple memories are not supported");
      if (n == 0) break;
      limits(&s, &min, &max, MAX_PAGES);
      if (min > MAX_PAGES || max > MAX_PAGES || min > max) die("bad memory limits");
      g_msize = g_mcap = (u64)min * PAGE;
      g_mmax = (u64)max * PAGE;
      g_mem = xcalloc((size_t)g_msize, 1);
      break;
    }
    case 6:
      n = ru32(&s);
      globals = xcalloc(n, sizeof *globals);
      for (i = 0; i < n; i++) {
        rd8(&s); /* value type */
        rd8(&s); /* mutability */
        globals[i] = const_expr(&s);
        nglobals = i + 1;
      }
      break;
    case 7:
      for (n = ru32(&s); n; n--) {
        const u8 *nm;
        u32 nl = name(&s, &nm), idx;
        u8 kind = rd8(&s);
        idx = ru32(&s);
        if (kind == 0 && nl == 6 && !memcmp(nm, "_start", 6)) entry = idx;
      }
      break;
    case 8: start = ru32(&s); break;
    case 9:
      for (n = ru32(&s); n; n--) {
        u32 flags = ru32(&s), ti = 0, cnt, k;
        u64 off = 0;
        int active = !(flags & 1);
        if (flags > 7) die("bad element segment");
        if ((flags & 2) && active) ti = ru32(&s);
        if (active) off = (u32)const_expr(&s);
        if (flags & 3) rd8(&s); /* element kind or reference type */
        cnt = ru32(&s);
        if (active && (ti >= ntables || off + cnt > tables[ti].n)) trap_in("out of bounds table access (element segment)", 0);
        for (k = 0; k < cnt; k++) {
          u32 fi = (flags & 4) ? (u32)const_expr(&s) : ru32(&s);
          if (fi >= nfuncs && fi != NULLREF) die("bad function index in element segment");
          if (active) tables[ti].e[off + k] = fi;
        }
      }
      break;
    case 10:
      n = ru32(&s);
      if (n != nfuncs - nimports) die("function and code section counts differ");
      for (i = 0; i < n; i++) {
        u32 size = ru32(&s);
        Rd body;
        body.p = rbytes(&s, size);
        body.end = body.p + size;
        compile(nimports + i, &body);
      }
      break;
    case 11:
      ndatas = ru32(&s);
      if (has_datacount && ndatas != ndatacount) die("data count mismatch");
      datas = xcalloc(ndatas, sizeof *datas);
      for (i = 0; i < ndatas; i++) {
        u32 flags = ru32(&s), size;
        u64 off = 0;
        if (flags > 2) die("bad data segment");
        if (flags == 2 && ru32(&s) != 0) die("multiple memories are not supported");
        if (flags != 1) off = (u32)const_expr(&s);
        size = ru32(&s);
        datas[i].p = rbytes(&s, size);
        datas[i].n = size;
        if (flags != 1) {
          if (off + size > g_msize) trap_in("out of bounds memory access (data segment)", 0);
          memcpy(g_mem + off, datas[i].p, size);
          datas[i].n = 0; /* active segments are dropped after instantiation */
        }
      }
      break;
    case 12:
      ndatacount = ru32(&s);
      has_datacount = 1;
      break;
    default: die("unknown section %u", id);
    }
    if (id != 0 && id != 10 && s.p != s.end) die("section %u has trailing bytes", id);
  }
  if (nfuncs > nimports && ncode == 0) die("code section missing");
  if (has_datacount && ndatas != ndatacount) die("data section missing");
  if (start != NONE && start >= nfuncs) die("bad start function");
  if (start != NONE) invoke(start);
  if (entry == NONE || entry >= nfuncs) die("module has no _start function");
  if (funcs[entry].np || funcs[entry].nr) die("_start must take and return nothing");
  return entry;
}

/* ------------------------------------------------------------------------------------ */

extern char **environ;

static void usage(void) {
  fputs("usage: wasm [--dir HOST[::GUEST]]... [--env NAME=VAL]... [--inherit-env] MODULE.wasm [ARGS...]\n", stderr);
  exit(1);
}

int main(int argc, char **argv) {
  char **envv = xcalloc((size_t)argc + 1, sizeof *envv);
  const char **dirs = xcalloc((size_t)argc + 1, sizeof *dirs);
  int envc = 0, ndirs = 0, inherit = 0, i = 1, k;
  u32 one = 1, entry;
  FILE *fh;
  u8 *buf;
  long len;

  if (*(u8 *)&one != 1) die("this interpreter needs a little-endian host");
  for (; i < argc && argv[i][0] == '-' && argv[i][1] == '-'; i++) {
    if (!strcmp(argv[i], "--")) { i++; break; }
    if (!strcmp(argv[i], "--inherit-env")) inherit = 1;
    else if (!strcmp(argv[i], "--dir") && i + 1 < argc) dirs[ndirs++] = argv[++i];
    else if (!strcmp(argv[i], "--env") && i + 1 < argc && strchr(argv[i + 1], '=')) envv[envc++] = argv[++i];
    else usage();
  }
  if (i >= argc) usage();
  if (inherit) {
    int n = 0;
    while (environ[n]) n++;
    envv = xrealloc(envv, ((size_t)envc + (size_t)n + 1) * sizeof *envv);
    for (k = 0; k < n; k++) envv[envc++] = environ[k];
  }
  g_envc = envc;
  g_envv = envv;
  g_argc = argc - i;
  g_argv = argv + i;

  /* stdio and preopened directories */
  for (k = 0; k < 3; k++) newfd(k, NULL);
  for (k = -2; k < ndirs; k++) {
    const char *spec = k == -2 ? "/" : k == -1 ? "." : dirs[k];
    const char *sep = strstr(spec, "::"), *guest = sep ? sep + 2 : spec;
    char host[4096];
    size_t hl = sep ? (size_t)(sep - spec) : strlen(spec);
    int h;
    if (hl >= sizeof host) die("--dir path too long");
    memcpy(host, spec, hl);
    host[hl] = 0;
    if ((h = open(host, O_RDONLY | O_DIRECTORY | O_CLOEXEC)) < 0) die("cannot open directory %s: %s", host, strerror(errno));
    newfd(h, guest);
  }

  if (!(fh = fopen(argv[i], "rb"))) die("cannot open %s: %s", argv[i], strerror(errno));
  if (fseek(fh, 0, SEEK_END) || (len = ftell(fh)) < 0 || fseek(fh, 0, SEEK_SET)) die("cannot read %s", argv[i]);
  buf = xcalloc((size_t)len + 1, 1);
  if (fread(buf, 1, (size_t)len, fh) != (size_t)len) die("cannot read %s", argv[i]);
  fclose(fh);

  vstack = malloc((size_t)STACK_SLOTS * sizeof *vstack);
  frames = malloc((size_t)MAX_FRAMES * sizeof *frames);
  if (!vstack || !frames) die("out of memory");
  entry = load(buf, (size_t)len);
  invoke(entry);
  fflush(stdout);
  return 0;
}
