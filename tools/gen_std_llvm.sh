#!/bin/sh
# Regenerates std/llvm/c.charmi, std.llvm's raw LLVM-C bindings, with
# `charmc bindgen` (phase 8a, decisions D-471) from std/llvm/llvm_c.h and
# the headers of the pinned LLVM (third_party/deps.toml [llvm]: 24 main).
#
#   tools/gen_std_llvm.sh [OUT.charmi]     (default std/llvm/c.charmi)
#
# Bound: the declarations of the llvm-c headers llvm_c.h includes, except
# BitReader.h, which is included for heavy.charmi's lazy parse (D-2920) and not bound (plus
# Types.h, which they share) and the X86 and AArch64 initializers that
# Target.h declares through llvm/Config/*.def.  Blocked: every other
# target's initializers, the deprecated functions (marked
# LLVM_ATTRIBUTE_C_DEPRECATED or documented "Deprecated"), the non-owning
# LLVMParseIRInContext2 (LLVM 22 only; std.llvm binds the consuming
# LLVMParseIRInContext, which 21 has too), and the heavy calls, which
# std/llvm/heavy.charmi declares by hand with their `@stack_hint`.
# Everything is `pub(package)`: only std/llvm/* sees it.
set -eu
cd "$(dirname "$0")/.."
out=${1:-std/llvm/c.charmi}
inc=$(uv run python tools/llvm_config.py --include)
deprecated='LLVMGetGlobalContext|LLVMGetMDKindID|LLVMModuleCreateWithName|LLVMInt(1|8|16|32|64|128)?Type|LLVMHalfType|LLVMBFloatType|LLVMFloatType|LLVMDoubleType|LLVMX86FP80Type|LLVMFP128Type|LLVMPPCFP128Type|LLVMStructType|LLVMVoidType|LLVMLabelType|LLVMX86AMXType|LLVMConstString|LLVMConstStruct|LLVMGetElementAsConstant|LLVMConstNUWNeg|LLVMMDString|LLVMMDNode|LLVMAppendBasicBlock|LLVMInsertBasicBlock|LLVMCreateBuilder|LLVMBuildNUWNeg|LLVMIntPtrType|LLVMIntPtrTypeForAS|LLVMGetTypeByName|LLVMSetModuleInlineAsm|LLVMGetValueName|LLVMSetValueName|LLVMConstInlineAsm|LLVMHasUnnamedAddr|LLVMSetUnnamedAddr|LLVMIntrinsicCopyOverloadedName|LLVMMDStringInContext|LLVMMDNodeInContext|LLVMBuildGlobalStringPtr|LLVMBuildIntCast|LLVMCreateFunctionPassManager|LLVMStartMultithreaded|LLVMStopMultithreaded|LLVMWriteBitcodeToFileHandle'
heavy='LLVMParseIRInContext2?|LLVMVerifyModule|LLVMRunPasses|LLVMTargetMachineEmitToMemoryBuffer|LLVMPrintModuleToString|LLVMWriteBitcodeToMemoryBuffer|LLVMDisposeModule|LLVMContextDispose|LLVMCreateTargetMachine|LLVMCreateTargetMachineWithOptions|LLVMGetHostCPUFeatures|LLVMParseCommandLineOptions|LLVMGetBitcodeModuleInContext2|LLVMRunFunctionPassManager'
"$(uv run python tests/compiler.py)" bindgen std/llvm/llvm_c.h -o "$out" --clang-arg "-I$inc" \
    --target x86_64-unknown-linux-gnu \
    --allow '.*/llvm-c/(Core|IRReader|Target|TargetMachine|Analysis|BitWriter|Support|Error|ErrorHandling|Types)\.h' \
    --allow '.*/llvm-c/Transforms/PassBuilder\.h' \
    --allow '.*/llvm/Config/(Targets|AsmPrinters|AsmParsers)\.def' \
    --block 'LLVMInitialize(?!X86|AArch64)\w+(TargetInfo|Target|TargetMC|AsmPrinter|AsmParser)' \
    --block "$deprecated" --block "$heavy"
