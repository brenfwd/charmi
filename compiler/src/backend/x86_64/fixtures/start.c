// The C side of the start-up test (`start_test.charmi`): linked as a static position-independent
// executable whose entry is the LIR trampoline `charmi_entry` (`start.lir`).  `start_prepare`
// runs before the C library's `_start`, with no relocation applied: it reads the kernel's
// auxiliary vector, applies the executable's RELATIVE relocations as the start-up module does,
// and keeps what it saw.  `main` then compares each LIR probe with the processor's, the kernel's
// and the linker's own answers, and exits with 0, or with the bit of each check that failed.
// No header is included: the test needs none of the C library but `_start` and `main`.

typedef unsigned long u64;
typedef unsigned int u32;

#define HIDDEN __attribute__((visibility("hidden")))

HIDDEN void charmi_cpuid(u32 leaf, u32 subleaf, u32 *out);
HIDDEN u64 charmi_xgetbv(u32 index);
HIDDEN unsigned char *charmi_ehdr_start(void);
HIDDEN u64 *charmi_dynamic(void);
HIDDEN u64 *charmi_cpu_features(void);
HIDDEN u64 *charmi_stack_low(void);
extern HIDDEN u64 _DYNAMIC[];

enum { AT_NULL = 0, AT_PHDR = 3 };
enum { DT_NULL = 0, DT_RELA = 7, DT_RELASZ = 8, DT_RELR = 36, DT_RELRSZ = 35 };
enum { R_X86_64_RELATIVE = 8, ELF_PHOFF = 32, RELA_WORDS = 3 };

static u64 entry_sp;
static u64 entry_argc;
static u64 auxv_phdr;
static int prepared;

// RELA: offset, info, addend, each relative to the load address.
static void apply_rela(u64 base, u64 *rela, u64 size) {
  for (u64 k = 0; k < size / (RELA_WORDS * 8); k++) {
    u64 *r = rela + k * RELA_WORDS;
    if ((r[1] & 0xffffffff) == R_X86_64_RELATIVE) *(u64 *)(base + r[0]) = base + r[2];
  }
}

// RELR: an address word, then bitmaps of the words after it.
static void apply_relr(u64 base, u64 *relr, u64 size) {
  u64 *where = 0;
  for (u64 k = 0; k < size / 8; k++) {
    u64 entry = relr[k];
    if ((entry & 1) == 0) {
      where = (u64 *)(base + entry);
      *where++ += base;
      continue;
    }
    for (u64 bit = 0; (entry >>= 1) != 0; bit++)
      if (entry & 1) where[bit] += base;
    where += 63;
  }
}

void start_prepare(u64 *sp) {
  entry_sp = (u64)sp;
  entry_argc = sp[0];
  u64 *envp = sp + 2 + sp[0];
  while (*envp) envp++;
  for (u64 *aux = envp + 1; aux[0] != AT_NULL; aux += 2)
    if (aux[0] == AT_PHDR) auxv_phdr = aux[1];
  u64 base = (u64)charmi_ehdr_start();
  u64 rela = 0, rela_size = 0, relr = 0, relr_size = 0;
  for (u64 *d = charmi_dynamic(); d[0] != DT_NULL; d += 2) {
    if (d[0] == DT_RELA) rela = d[1];
    if (d[0] == DT_RELASZ) rela_size = d[1];
    if (d[0] == DT_RELR) relr = d[1];
    if (d[0] == DT_RELRSZ) relr_size = d[1];
  }
  if (rela) apply_rela(base, (u64 *)(base + rela), rela_size);
  if (relr) apply_relr(base, (u64 *)(base + relr), relr_size);
  prepared = 1;
}

static void cpuid(u32 leaf, u32 subleaf, u32 *out) {
  __asm__ volatile("cpuid"
                   : "=a"(out[0]), "=b"(out[1]), "=c"(out[2]), "=d"(out[3])
                   : "a"(leaf), "c"(subleaf));
}

static u64 xgetbv(u32 index) {
  u32 low, high;
  __asm__ volatile("xgetbv" : "=a"(low), "=d"(high) : "c"(index));
  return ((u64)high << 32) | low;
}

// 0 when the probe gives the processor's answer for every leaf the processor has.
static int cpuid_differs(void) {
  u32 top[4], want[4], got[4];
  cpuid(0, 0, top);
  for (u32 leaf = 0; leaf <= top[0] && leaf <= 13; leaf++) {
    for (u32 subleaf = 0; subleaf < 2; subleaf++) {
      cpuid(leaf, subleaf, want);
      charmi_cpuid(leaf, subleaf, got);
      for (int k = 0; k < 4; k++)
        if (want[k] != got[k]) return 1;
    }
  }
  return 0;
}

int main(int argc, char **argv) {
  int failed = 0;
  if (!prepared || entry_argc != (u64)argc || (u64)argv != entry_sp + 8) failed |= 1;
  unsigned char *ehdr = charmi_ehdr_start();
  if (ehdr[0] != 0x7f || ehdr[1] != 'E' || ehdr[2] != 'L' || ehdr[3] != 'F') failed |= 2;
  if ((u64)ehdr + *(u64 *)(ehdr + ELF_PHOFF) != auxv_phdr) failed |= 4;
  if (charmi_dynamic() != _DYNAMIC) failed |= 8;
  if (cpuid_differs()) failed |= 16;
  u32 one[4];
  cpuid(1, 0, one);
  if ((one[2] >> 27) & 1) {
    if (charmi_xgetbv(0) != xgetbv(0)) failed |= 32;
  }
  u64 *features = charmi_cpu_features();
  if (*features != 0 || ((u64)features & 7) != 0) failed |= 64;
  *features = 5;
  if (*charmi_cpu_features() != 5) failed |= 64;
  u64 *low = charmi_stack_low();
  if (*low != 0 || ((u64)low & 7) != 0) failed |= 128;
  return failed;
}
