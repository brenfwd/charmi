/* The stack each LLVM-C call std.llvm makes uses (phase 8a item 6,
 * decisions D-476): every call runs on a 256 MiB thread stack painted with
 * a pattern below the caller's frame; afterwards the deepest overwritten
 * byte gives the call's peak.  Input: an IR file (the largest corpus
 * module, by tests/unit/test_std_llvm.py) and a triple; each line printed
 * is `NAME BYTES`.
 *
 *   cc -O1 stack_paint.c $(llvm-config --cflags) -o stack_paint <link words>
 *   stack_paint IN.ll TRIPLE
 */
#include <llvm-c/Analysis.h>
#include <llvm-c/BitWriter.h>
#include <llvm-c/Core.h>
#include <llvm-c/Error.h>
#include <llvm-c/IRReader.h>
#include <llvm-c/Support.h>
#include <llvm-c/Target.h>
#include <llvm-c/TargetMachine.h>
#include <llvm-c/Transforms/PassBuilder.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

#define STACK (256u << 20)
#define PAT 0x5a

static unsigned char *lo;
static const char *in_path;
static const char *triple;

/* Paints [lo, sp - 512) and returns sp. */
static __attribute__((noinline)) uintptr_t paint(void) {
    volatile unsigned char here = 0;
    uintptr_t sp = (uintptr_t)&here;
    memset(lo, PAT, (size_t)(sp - 512 - (uintptr_t)lo));
    return sp;
}

static void report(const char *name, uintptr_t sp) {
    unsigned char *p = lo;
    while (p < (unsigned char *)sp && *p == PAT) p++;
    printf("%s %lu\n", name, (unsigned long)(sp - (uintptr_t)p));
}

#define MEASURE(name, stmt) do { uintptr_t sp_ = paint(); stmt; report(name, sp_); } while (0)

static void diag(LLVMDiagnosticInfoRef di, void *ctx) {
    char *d = LLVMGetDiagInfoDescription(di);
    (void)LLVMGetDiagInfoSeverity(di);
    LLVMDisposeMessage(d);
    (void)ctx;
}

static void *body(void *arg) {
    (void)arg;
    const char *argv[2] = {"charmc", "-no-x86-call-frame-opt"};
    MEASURE("LLVMInitializeX86Target", {
        LLVMInitializeX86TargetInfo(); LLVMInitializeX86Target(); LLVMInitializeX86TargetMC();
        LLVMInitializeX86AsmPrinter(); LLVMInitializeX86AsmParser();
        LLVMInitializeAArch64TargetInfo(); LLVMInitializeAArch64Target(); LLVMInitializeAArch64TargetMC();
        LLVMInitializeAArch64AsmPrinter(); LLVMInitializeAArch64AsmParser();
    });
    MEASURE("LLVMParseCommandLineOptions", LLVMParseCommandLineOptions(2, argv, ""));
    LLVMContextRef ctx;
    MEASURE("LLVMContextCreate", ctx = LLVMContextCreate());
    MEASURE("LLVMContextSetDiagnosticHandler", LLVMContextSetDiagnosticHandler(ctx, diag, 0));
    FILE *f = fopen(in_path, "rb");
    if (!f) { perror(in_path); exit(2); }
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    char *text = malloc((size_t)n);
    if (fread(text, 1, (size_t)n, f) != (size_t)n) { perror("read"); exit(2); }
    fclose(f);
    LLVMMemoryBufferRef buf;
    MEASURE("LLVMCreateMemoryBufferWithMemoryRangeCopy",
            buf = LLVMCreateMemoryBufferWithMemoryRangeCopy(text, (size_t)n, "<string>"));
    LLVMModuleRef m = 0;
    char *msg = 0;
    LLVMBool bad;
    MEASURE("LLVMParseIRInContext", bad = LLVMParseIRInContext(ctx, buf, &m, &msg));
    if (bad) { fprintf(stderr, "parse: %s\n", msg); exit(1); }
    MEASURE("LLVMVerifyModule", bad = LLVMVerifyModule(m, LLVMReturnStatusAction, &msg));
    LLVMDisposeMessage(msg);
    LLVMTargetRef t;
    MEASURE("LLVMGetTargetFromTriple", bad = LLVMGetTargetFromTriple(triple, &t, &msg));
    if (bad) { fprintf(stderr, "target: %s\n", msg); exit(1); }
    LLVMTargetMachineRef tm;
    MEASURE("LLVMCreateTargetMachine",
            tm = LLVMCreateTargetMachine(t, triple, "", "", LLVMCodeGenLevelDefault, LLVMRelocPIC,
                                         LLVMCodeModelSmall));
    LLVMTargetDataRef td;
    char *s;
    MEASURE("LLVMCreateTargetDataLayout", td = LLVMCreateTargetDataLayout(tm));
    MEASURE("LLVMCopyStringRepOfTargetData", s = LLVMCopyStringRepOfTargetData(td));
    MEASURE("LLVMSetDataLayout", LLVMSetDataLayout(m, s));
    MEASURE("LLVMSetTarget", LLVMSetTarget(m, triple));
    MEASURE("LLVMDisposeMessage", LLVMDisposeMessage(s));
    MEASURE("LLVMDisposeTargetData", LLVMDisposeTargetData(td));
    MEASURE("LLVMGetTargetMachineTriple", s = LLVMGetTargetMachineTriple(tm));
    LLVMDisposeMessage(s);
    MEASURE("LLVMPrintModuleToString", s = LLVMPrintModuleToString(m));
    LLVMDisposeMessage(s);
    LLVMMemoryBufferRef bc;
    MEASURE("LLVMWriteBitcodeToMemoryBuffer", bc = LLVMWriteBitcodeToMemoryBuffer(m));
    MEASURE("LLVMDisposeMemoryBuffer", LLVMDisposeMemoryBuffer(bc));
    LLVMPassBuilderOptionsRef po;
    MEASURE("LLVMCreatePassBuilderOptions", po = LLVMCreatePassBuilderOptions());
    LLVMErrorRef e;
    MEASURE("LLVMRunPasses", e = LLVMRunPasses(m, "default<O2>", tm, po));
    if (e) { s = LLVMGetErrorMessage(e); fprintf(stderr, "passes: %s\n", s); exit(1); }
    MEASURE("LLVMDisposePassBuilderOptions", LLVMDisposePassBuilderOptions(po));
    LLVMMemoryBufferRef obj;
    MEASURE("LLVMTargetMachineEmitToMemoryBuffer",
            bad = LLVMTargetMachineEmitToMemoryBuffer(tm, m, LLVMObjectFile, &msg, &obj));
    if (bad) { fprintf(stderr, "emit: %s\n", msg); exit(1); }
    LLVMDisposeMemoryBuffer(obj);
    MEASURE("LLVMGetHostCPUName", s = LLVMGetHostCPUName());
    LLVMDisposeMessage(s);
    MEASURE("LLVMGetHostCPUFeatures", s = LLVMGetHostCPUFeatures());
    LLVMDisposeMessage(s);
    MEASURE("LLVMGetDefaultTargetTriple", s = LLVMGetDefaultTargetTriple());
    LLVMDisposeMessage(s);
    LLVMBuilderRef b;
    MEASURE("LLVMCreateBuilderInContext", b = LLVMCreateBuilderInContext(ctx));
    MEASURE("LLVMDisposeBuilder", LLVMDisposeBuilder(b));
    MEASURE("LLVMDisposeTargetMachine", LLVMDisposeTargetMachine(tm));
    MEASURE("LLVMDisposeModule", LLVMDisposeModule(m));
    MEASURE("LLVMContextDispose", LLVMContextDispose(ctx));
    free(text);
    return 0;
}

int main(int argc, char **argv) {
    if (argc != 3) { fprintf(stderr, "usage: stack_paint IN.ll TRIPLE\n"); return 2; }
    in_path = argv[1];
    triple = argv[2];
    lo = mmap(0, STACK, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (lo == MAP_FAILED) { perror("mmap"); return 2; }
    pthread_attr_t a;
    pthread_attr_init(&a);
    pthread_attr_setstack(&a, lo, STACK);
    pthread_t th;
    if (pthread_create(&th, &a, body, 0) != 0) { fprintf(stderr, "pthread_create failed\n"); return 2; }
    pthread_join(th, 0);
    return 0;
}
