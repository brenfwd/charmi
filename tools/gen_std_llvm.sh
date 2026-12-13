#!/bin/sh
# Regenerates std/llvm/c.charmi, std.llvm's raw LLVM-C bindings, with `charmc bindgen` from
# std/llvm/llvm_c.h and the headers of the pinned LLVM (third_party/deps.toml [llvm], a commit of
# llvm-project main; tools/llvm_config.py --include finds them).
#
#   tools/gen_std_llvm.sh [OUT.charmi]     (default std/llvm/c.charmi)
#
# The bindings are generated and patched in a temporary file beside OUT, which is renamed over
# OUT only when every step succeeded: a failure leaves OUT as it was.
#
# Bound: the declarations of the llvm-c headers llvm_c.h includes (with Types.h, which they
# share), except BitReader.h, which llvm_c.h includes for heavy.charmi's lazy parse; and the X86
# and AArch64 initializers Target.h declares through llvm/Config/*.def.  Blocked: every other
# target's initializers; the deprecated functions (marked LLVM_ATTRIBUTE_C_DEPRECATED or
# documented "Deprecated"); and the heavy calls, which std/llvm/heavy.charmi declares by hand
# with their `@stack_hint`.  Two heavy names are blocked and not declared: the non-owning
# LLVMParseIRInContext2 (std.llvm uses the consuming LLVMParseIRInContext) and
# LLVMCreateTargetMachineWithOptions (std.llvm uses LLVMCreateTargetMachine).
# `noescape` below lists the pointer parameters LLVM only reads during the call (it copies what
# they point to): the generated declaration marks them `@noescape` (spec 4.4), so a safe wrapper
# that passes a slice's pointer there keeps nothing.  One entry per function:
# `Function:Param,Param`, separated by spaces.
# Everything is `pub(package)`: only std/llvm/* sees it.
set -eu
cd "$(dirname "$0")/.."
out=${1:-std/llvm/c.charmi}
tmp="$out.tmp.$$"
trap 'rm -f "$tmp"' EXIT
inc=$(uv run python tools/llvm_config.py --include)
deprecated='LLVMGetGlobalContext|LLVMGetMDKindID|LLVMModuleCreateWithName|LLVMInt(1|8|16|32|64|128)?Type|LLVMHalfType|LLVMBFloatType|LLVMFloatType|LLVMDoubleType|LLVMX86FP80Type|LLVMFP128Type|LLVMPPCFP128Type|LLVMStructType|LLVMVoidType|LLVMLabelType|LLVMX86AMXType|LLVMConstString|LLVMConstStruct|LLVMGetElementAsConstant|LLVMConstNUWNeg|LLVMMDString|LLVMMDNode|LLVMAppendBasicBlock|LLVMInsertBasicBlock|LLVMCreateBuilder|LLVMBuildNUWNeg|LLVMIntPtrType|LLVMIntPtrTypeForAS|LLVMGetTypeByName|LLVMSetModuleInlineAsm|LLVMGetValueName|LLVMSetValueName|LLVMConstInlineAsm|LLVMHasUnnamedAddr|LLVMSetUnnamedAddr|LLVMIntrinsicCopyOverloadedName|LLVMMDStringInContext|LLVMMDNodeInContext|LLVMBuildGlobalStringPtr|LLVMBuildIntCast|LLVMCreateFunctionPassManager|LLVMStartMultithreaded|LLVMStopMultithreaded|LLVMWriteBitcodeToFileHandle'
heavy='LLVMParseIRInContext2?|LLVMVerifyModule|LLVMRunPasses|LLVMTargetMachineEmitToMemoryBuffer|LLVMPrintModuleToString|LLVMWriteBitcodeToMemoryBuffer|LLVMDisposeModule|LLVMContextDispose|LLVMCreateTargetMachine|LLVMCreateTargetMachineWithOptions|LLVMGetHostCPUFeatures|LLVMParseCommandLineOptions|LLVMGetBitcodeModuleInContext2|LLVMRunFunctionPassManager'
"$(uv run python tests/compiler.py)" bindgen std/llvm/llvm_c.h -o "$tmp" --clang-arg "-I$inc" \
    --target x86_64-unknown-linux-gnu \
    --allow '.*/llvm-c/(Core|IRReader|Target|TargetMachine|Analysis|BitWriter|Support|Error|ErrorHandling|Types)\.h' \
    --allow '.*/llvm-c/Transforms/PassBuilder\.h' \
    --allow '.*/llvm/Config/(Targets|AsmPrinters|AsmParsers)\.def' \
    --block 'LLVMInitialize(?!X86|AArch64)\w+(TargetInfo|Target|TargetMC|AsmPrinter|AsmParser)' \
    --block "$deprecated" --block "$heavy"
noescape='LLVMCreateMemoryBufferWithMemoryRangeCopy:InputData,BufferName'
uv run python - "$tmp" "$noescape" <<'PY'
import re, sys
path, table = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
for entry in table.split():
    fn, params = entry.split(":")
    m = re.search(r"\n(\s*)fn %s\((.*?)\n\1\)" % re.escape(fn), text, re.S)
    if m is None:
        sys.exit("gen_std_llvm: no declaration of " + fn)
    body = m.group(2)
    for p in params.split(","):
        body, n = re.subn(r"(\s)%s:" % re.escape(p), r"\1@noescape %s:" % p, body, count=1)
        if n != 1:
            sys.exit("gen_std_llvm: %s has no parameter %s" % (fn, p))
    text = text[:m.start(2)] + body + text[m.end(2):]
open(path, "w", encoding="utf-8").write(text)
PY
mv "$tmp" "$out"
